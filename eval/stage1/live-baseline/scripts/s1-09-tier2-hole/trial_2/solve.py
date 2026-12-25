import ast
import json
import operator
from itertools import product

from z3 import And, BoolVal, ForAll, Implies, Int, Not, Or, Solver, sat, unknown

DIGEST = "sha256:a48960c9c5d3da74eaa716ac86d8958cf139d49fbda03cfc5c506c780bbdc6cc"
OPS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
       ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
       ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}


class Unknown(Exception):
    pass


def evaluate(node, env, symbolic):
    """Evaluate an expression over Z3 terms (symbolic) or Python values."""
    rec = lambda n: evaluate(n, env, symbolic)
    if isinstance(node, ast.Expression):
        return rec(node.body)
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return env[node.value.id][node.attr]
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](rec(node.left), rec(node.right))
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return OPS[type(node.ops[0])](rec(node.left), rec(node.comparators[0]))
    if isinstance(node, ast.BoolOp):
        args = [rec(v) for v in node.values]
        if isinstance(node.op, ast.And):
            return And(*args) if symbolic else all(args)
        return Or(*args) if symbolic else any(args)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return Not(rec(node.operand)) if symbolic else not rec(node.operand)
    raise NotImplementedError(ast.dump(node))


def check(*formulas):
    solver = Solver()
    solver.add(*formulas)
    result = solver.check()
    if result == unknown:
        raise Unknown(solver.reason_unknown())
    return solver.model() if result == sat else None


def variables(decls, prefix):
    return {n: Int(f"{prefix}.{n}") for n in decls}


def bounds(decls, vs):
    return And(BoolVal(True), *[
        Or(*[vs[n] == v for v in d["values"]]) if "values" in d
        else And(d["min"] <= vs[n], vs[n] <= d["max"]) for n, d in decls.items()])


def concrete(model, vs):
    return {n: model.eval(v, model_completion=True).as_long() for n, v in vs.items()}


def points(decls):
    ranges = [d["values"] if "values" in d else range(d["min"], d["max"] + 1)
              for d in decls.values()]
    return [dict(zip(decls, vals)) for vals in product(*ranges)]


def minimize(constraints, background):
    """Deletion-based MUS; background (types, fixed input) is always asserted."""
    core = dict(constraints)
    assert check(*background, *core.values()) is None
    for cid in list(core):
        if check(*background, *[f for k, f in core.items() if k != cid]) is None:
            del core[cid]
    for cid in core:
        assert check(*background, *[f for k, f in core.items() if k != cid]) is not None
    return sorted(core)


def solve(model):
    unsupported = [k for k in ("observers", "permitted_variations", "competing_readings",
                               "consumer_assumptions") if model.get(k)]
    if unsupported:
        raise NotImplementedError(f"model sections not supported: {unsupported}")
    inputs, behavior = model["inputs"], model["behavior"]
    for name, decl in {**inputs, **behavior}.items():
        if decl["type"] != "int":
            raise NotImplementedError(f"type of {name}: {decl['type']}")

    parse = lambda cs: {c["id"]: ast.parse(c["expr"], mode="eval") for c in cs}
    domain = parse(model.get("domain_constraints", []))
    spec = parse(model["obligations"] + model.get("assumptions", []))
    x, b, b2 = variables(inputs, "x"), variables(behavior, "b"), variables(behavior, "b_alt")
    sym = lambda cs, bv: {k: evaluate(t, {"x": x, "b": bv}, True) for k, t in cs.items()}
    holds = lambda cs, xv, bv: all(evaluate(t, {"x": xv, "b": bv}, False) for t in cs.values())

    tx, tb, tb2 = bounds(inputs, x), bounds(behavior, b), bounds(behavior, b2)
    dom, s, s2 = sym(domain, b), sym(spec, b), sym(spec, b2)
    D = [tx, *dom.values()]

    findings, witnesses, mus = [], [], []

    def witness(kind, **fields):
        findings.append(kind)
        witnesses.append({"schema_version": "underspec.witness/v1",
                          "witness_id": f"w{len(witnesses) + 1}",
                          "model_ast_digest": DIGEST, "reading_pin": {},
                          "kind": kind, "expected_verdict": kind, **fields})

    if check(*D) is None:
        consistency, totality = "unsat", "skipped"
        findings.append("inconsistent")
        mus = minimize(dom, [tx])
    elif check(*D, tb, *s.values()) is None:
        consistency, totality = "unsat", "hole_found"
        findings.append("inconsistent")
        mus = minimize({**dom, **s}, [tx, tb])
    else:
        consistency = "sat"
        no_behavior = ForAll(list(b.values()), Implies(tb, Not(And(BoolVal(True), *s.values()))))
        m = check(*D, no_behavior)
        holes = [p for p in points(inputs) if holds(domain, p, {})
                 and not any(holds(spec, p, q) for q in points(behavior))]
        assert (m is not None) == bool(holes), "Z3 and enumeration disagree on totality"
        if m is None:
            totality = "total"
        else:
            totality = "hole_found"
            hole = concrete(m, x)
            assert hole in holes
            mus = minimize(s, [tb, *[x[n] == v for n, v in hole.items()]])
            witness("totality_hole", input=hole)

        m = check(*D, tb, tb2, *s.values(), *s2.values(), Or(*[b[n] != b2[n] for n in b]))
        if m is not None:
            xv, bv, bv2 = concrete(m, x), concrete(m, b), concrete(m, b2)
            assert xv in points(inputs) and holds(domain, xv, {}) and bv != bv2
            assert all(q in points(behavior) and holds(spec, xv, q) for q in (bv, bv2))
            witness("divergence", input=xv, behavior=bv, behavior_alt=bv2,
                    observer_id="default_identity", observer_values=[bv, bv2])

    status = "findings" if findings else "clean"
    eligible = status == "clean" and not any(
        c.get("status") in ("unmodeled_unsupported", "abstracted")
        for c in model["clauses"] + model.get("coverage", []))
    return {"status": status, "exit_code": 10 if findings else 0,
            "consistency": consistency, "totality": totality,
            "finding_kinds": findings, "full_spec_clean_eligible": eligible,
            "mus_ids": mus, "checked_witnesses": witnesses, "revision_exit_code": None}


if __name__ == "__main__":
    with open("model.json") as f:
        spec_model = json.load(f)
    try:
        result = solve(spec_model)
    except Unknown:
        result = {"status": "incomplete", "exit_code": 20, "consistency": None,
                  "totality": None, "finding_kinds": [], "full_spec_clean_eligible": False,
                  "mus_ids": [], "checked_witnesses": [], "revision_exit_code": None}
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
