"""Verify model.json with Z3 and write result.json."""
import ast
import itertools
import json
import operator

from z3 import And, BoolVal, Int, IntVal, Not, Or, Solver, sat, substitute, unknown

DIGEST = "sha256:0830f1da438c4cd92da512207946b86f57e3e555daf4959463902cba0427aac2"
OPS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
       ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


class Incomplete(Exception):
    pass


def translate(src, env):
    """Integer comparisons with and/or/not; any other construct is an error."""
    def go(n):
        if isinstance(n, ast.BoolOp):
            return (And if isinstance(n.op, ast.And) else Or)(*map(go, n.values))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return Not(go(n.operand))
        if isinstance(n, ast.Compare):
            terms = [go(t) for t in [n.left, *n.comparators]]
            return And(*[OPS[type(o)](a, b) for o, a, b in zip(n.ops, terms, terms[1:])])
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return env[n.value.id][n.attr]
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return IntVal(n.value)
        raise NotImplementedError(f"unsupported expression: {src}")
    return go(ast.parse(src, mode="eval").body)


def solve(*cs):
    s = Solver()
    s.add(*cs)
    r = s.check()
    if r == unknown:
        raise Incomplete(s.reason_unknown())
    return s.model() if r == sat else None


def values(spec):
    if spec["type"] != "int":
        raise NotImplementedError(f"unsupported type: {spec['type']}")
    return spec["values"] if "values" in spec else list(range(spec["min"], spec["max"] + 1))


def declare(prefix, specs):
    return {k: Int(f"{prefix}.{k}") for k in specs}


def typed(vs, specs):
    return And(BoolVal(True), *[Or(*[v == c for c in values(specs[k])]) for k, v in vs.items()])


def concrete(m, vs):
    return {k: m.eval(v, model_completion=True).as_long() for k, v in vs.items()}


def pin(vs, vals):
    return And(BoolVal(True), *[v == vals[k] for k, v in vs.items()])


def minimize(named, *background):
    ids = list(named)
    assert solve(*background, *[named[i] for i in ids]) is None
    for i in list(ids):
        rest = [j for j in ids if j != i]
        if solve(*background, *[named[j] for j in rest]) is None:
            ids = rest
    return sorted(ids)


def analyse(model):
    for key in ("observers", "competing_readings", "consumer_assumptions"):
        if model.get(key):
            raise NotImplementedError(f"unsupported section: {key}")
    X, B = model["inputs"], model["behavior"]
    x, b, b2 = declare("x", X), declare("b", B), declare("b_alt", B)
    tx, tb, tb2 = typed(x, X), typed(b, B), typed(b2, B)
    dom = {c["id"]: translate(c["expr"], {"x": x}) for c in model.get("domain_constraints", [])}
    rules = model["obligations"] + model.get("assumptions", [])
    S = {c["id"]: translate(c["expr"], {"x": x, "b": b}) for c in rules}
    S2 = {c["id"]: translate(c["expr"], {"x": x, "b": b2}) for c in rules}
    D = And(tx, *dom.values())

    if solve(D) is None:
        return "unsat", "skipped", ["inconsistent"], minimize(dom, tx), []
    if solve(D, tb, *S.values()) is None:
        return "unsat", "hole_found", ["inconsistent"], minimize({**dom, **S}, tx, tb), []

    kinds, mus, wits = [], [], []

    def witness(kind, **fields):
        kinds.append(kind)
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "kind": kind, "expected_verdict": kind, "model_ast_digest": DIGEST,
                     "reading_pin": {}, **fields})

    # Totality: expand "forall b" over the finite behavior domain, keeping x symbolic.
    body = And(BoolVal(True), *S.values())
    behaviors = itertools.product(*[values(B[k]) for k in b])
    rejected = [Not(substitute(body, *[(v, IntVal(c)) for v, c in zip(b.values(), combo)]))
                for combo in behaviors]
    hole = solve(D, *rejected)
    if hole is not None:
        xv = concrete(hole, x)
        assert solve(D, pin(x, xv)) is not None
        mus = minimize(S, tb, pin(x, xv))
        witness("totality_hole", input=xv)

    # Divergence is permitted by a variation when every differing field is in its scope.
    differs = {k: b[k] != b2[k] for k in b}
    uncovered = []
    for pv in model.get("permitted_variations", []):
        if pv["scope"]["kind"] != "fields" or set(pv) - {"id", "source_clauses", "scope", "text"}:
            raise NotImplementedError(f"unsupported permitted variation: {pv['id']}")
        fields = {f.removeprefix("b.") for f in pv["scope"]["fields"]}
        assert fields <= set(b), f"unknown field in {pv['id']}"
        uncovered.append(Or(BoolVal(False), *[d for k, d in differs.items() if k not in fields]))
    pair = [D, tb, tb2, *S.values(), *S2.values(), Or(BoolVal(False), *differs.values())]
    raw = solve(*pair)
    print("raw divergence (before permitted variations):",
          None if raw is None else (concrete(raw, x), concrete(raw, b), concrete(raw, b2)))
    div = solve(*pair, *uncovered)
    if div is not None:
        xv, bv, bv2 = concrete(div, x), concrete(div, b), concrete(div, b2)
        assert solve(*pair, *uncovered, pin(x, xv), pin(b, bv), pin(b2, bv2)) is not None
        assert bv != bv2
        witness("divergence", input=xv, behavior=bv, behavior_alt=bv2,
                observer_id="default_identity", observer_values=[bv, bv2])
    return "sat", "total" if hole is None else "hole_found", kinds, mus, wits


def main():
    with open("model.json") as f:
        model = json.load(f)
    try:
        consistency, totality, kinds, mus, wits = analyse(model)
        status = "findings" if kinds else "clean"
    except Incomplete as e:
        print("solver returned unknown:", e)
        # The schema has no "unknown" value; status/exit_code mark these as not established.
        consistency, totality, kinds, mus, wits = "unsat", "skipped", [], [], []
        status = "incomplete"
    blocked = any(c.get("status") in ("unmodeled_unsupported", "abstracted")
                  for c in model["clauses"] + model.get("coverage", []))
    result = {
        "status": status,
        "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
        "consistency": consistency,
        "totality": totality,
        "finding_kinds": kinds,
        "full_spec_clean_eligible": status == "clean" and not blocked
                                    and not model.get("competing_readings"),
        "mus_ids": mus,
        "checked_witnesses": wits,
        "revision_exit_code": None,
    }
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
