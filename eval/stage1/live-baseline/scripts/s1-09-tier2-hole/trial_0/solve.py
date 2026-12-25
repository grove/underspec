"""Z3 checks for model.json. Constructs this model does not use are rejected, never ignored."""
import ast
import json
import operator as op
from types import SimpleNamespace

import z3

DIGEST = "sha256:a48960c9c5d3da74eaa716ac86d8958cf139d49fbda03cfc5c506c780bbdc6cc"
CMP = {ast.Eq: op.eq, ast.NotEq: op.ne, ast.Lt: op.lt, ast.LtE: op.le, ast.Gt: op.gt, ast.GtE: op.ge}
ARITH = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul}
SYMBOLIC = SimpleNamespace(all=lambda v: z3.And(*v), any=lambda v: z3.Or(*v), neg=z3.Not)
CONCRETE = SimpleNamespace(all=all, any=any, neg=op.not_)

M = json.load(open("model.json"))
KNOWN = {"schema_version", "id", "title", "clauses", "inputs", "behavior", "domain_constraints",
         "obligations", "assumptions"}
unsupported = {k for k in M if k not in KNOWN and M[k]}
if unsupported:
    raise NotImplementedError(f"unsupported model sections: {sorted(unsupported)}")


class Unknown(Exception):
    pass


def evaluate(expr, x, b, logic):
    def go(n):
        if isinstance(n, ast.BoolOp):
            vals = [go(v) for v in n.values]
            return logic.all(vals) if isinstance(n.op, ast.And) else logic.any(vals)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return logic.neg(go(n.operand))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -go(n.operand)
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP:
            return CMP[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.BinOp) and type(n.op) in ARITH:
            return ARITH[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in "xb":
            return (x if n.value.id == "x" else b)[n.attr]
        raise NotImplementedError(f"unsupported expression: {expr}")
    return go(ast.parse(expr, mode="eval").body)


def values(spec):
    if spec["type"] != "int":
        raise NotImplementedError(f"unsupported type: {spec['type']}")
    return spec["values"] if "values" in spec else range(spec["min"], spec["max"] + 1)


def declare(specs, prefix):
    v = {k: z3.Int(f"{prefix}.{k}") for k in specs}
    return v, z3.And(*[z3.Or(*[v[k] == c for c in values(s)]) for k, s in specs.items()])


def solve(*constraints):
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def concrete(model, variables):
    return {k: model.eval(v, model_completion=True).as_long() for k, v in variables.items()}


def minimize(constraints, *background):
    core = dict(constraints)
    assert solve(*background, *core.values()) is None
    for cid in list(core):
        rest = [c for i, c in core.items() if i != cid]
        if solve(*background, *rest) is None:
            del core[cid]
    return sorted(core)


X, xt = declare(M["inputs"], "x")
B, bt = declare(M["behavior"], "b")
B2, b2t = declare(M["behavior"], "b_alt")
DOMAIN = M.get("domain_constraints", [])
SPEC = M["obligations"] + M.get("assumptions", [])


def sym(cs, b):
    return {c["id"]: evaluate(c["expr"], X, b, SYMBOLIC) for c in cs}


def holds(cs, x, b):
    return all(evaluate(c["expr"], x, b, CONCRETE) for c in cs)


def behaviors():
    out = [{}]
    for k, s in M["behavior"].items():
        out = [{**d, k: v} for d in out for v in values(s)]
    return out


def in_type(v, specs):
    return v.keys() == specs.keys() and all(v[k] in values(s) for k, s in specs.items())


def verify(w):
    x = w["input"]
    assert in_type(x, M["inputs"]) and holds(DOMAIN, x, {})
    if w["kind"] == "totality_hole":
        assert not any(holds(SPEC, x, b) for b in behaviors())
    else:
        b, alt = w["behavior"], w["behavior_alt"]
        for beh in (b, alt):
            assert in_type(beh, M["behavior"]) and holds(SPEC, x, beh)
        assert b != alt and w["observer_values"] == [b, alt]


def main():
    kinds, mus, witnesses = [], [], []

    def witness(kind, **fields):
        w = {"schema_version": "underspec.witness/v1", "witness_id": f"w{len(witnesses) + 1}",
             "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
             "expected_verdict": kind, **fields}
        verify(w)
        kinds.append(kind)
        witnesses.append(w)

    D, S = sym(DOMAIN, B), sym(SPEC, B)
    consistency, totality = "sat", "total"
    if solve(xt, *D.values()) is None:
        consistency, totality = "unsat", "skipped"
        mus = minimize(D, xt)
    elif solve(xt, bt, *D.values(), *S.values()) is None:
        consistency, totality = "unsat", "hole_found"
        mus = minimize({**D, **S}, xt, bt)
    if consistency == "unsat":
        kinds.append("inconsistent")
    else:
        # The behavior domain is finite, so "forall b" is expanded instead of quantified.
        no_b = [z3.Not(z3.And(*sym(SPEC, {k: z3.IntVal(v) for k, v in b.items()}).values()))
                for b in behaviors()]
        m = solve(xt, *D.values(), *no_b)
        if m is not None:
            totality, x = "hole_found", concrete(m, X)
            mus = minimize(S, bt, *[X[k] == v for k, v in x.items()])
            witness("totality_hole", input=x)
        m = solve(xt, bt, b2t, *D.values(), *S.values(), *sym(SPEC, B2).values(),
                  z3.Or(*[B[k] != B2[k] for k in B]))
        if m is not None:
            b, alt = concrete(m, B), concrete(m, B2)
            witness("divergence", input=concrete(m, X), behavior=b, behavior_alt=alt,
                    observer_id="default_identity", observer_values=[b, alt])

    covered = all(c.get("status") not in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
    return {"status": "findings" if kinds else "clean", "exit_code": 10 if kinds else 0,
            "consistency": consistency, "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": covered and not kinds, "mus_ids": mus,
            "checked_witnesses": witnesses, "revision_exit_code": None}


try:
    result = main()
except Unknown as e:
    print("solver returned unknown:", e)
    result = {"status": "incomplete", "exit_code": 20, "consistency": "unknown", "totality": "skipped",
              "finding_kinds": [], "full_spec_clean_eligible": False, "mus_ids": [],
              "checked_witnesses": [], "revision_exit_code": None}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
