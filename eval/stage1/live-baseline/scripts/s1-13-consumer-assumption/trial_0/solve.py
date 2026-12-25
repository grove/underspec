"""Z3 verification of model.json (int variables, arithmetic/comparison expressions)."""
import ast
import itertools
import json
import operator

from z3 import And, Int, Not, Or, Solver, sat, substitute, IntVal, unknown

DIGEST = "sha256:ce86962d4b1027a38595eb1549096d507b9912a511b027b3dc169dc3537abcb5"
OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.LtE: operator.le,
    ast.Lt: operator.lt, ast.GtE: operator.ge, ast.Gt: operator.gt,
}


class Unknown(Exception):
    pass


def evaluate(expr, x, b):
    """Evaluate over Z3 terms or concrete ints, depending on the environments."""
    def go(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            return OPS[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in OPS:
            return OPS[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        raise NotImplementedError(f"unsupported expression: {expr}")
    return go(ast.parse(expr, mode="eval").body)


def solve(*constraints):
    s = Solver()
    s.add(*constraints)
    r = s.check()
    if r == unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == sat else None


def minimize(named, background):
    """Deletion-based MUS of `named` ({id: constraint}) relative to `background`."""
    core = dict(named)
    assert solve(*background, *core.values()) is None
    for k in list(core):
        rest = [c for i, c in core.items() if i != k]
        if solve(*background, *rest) is None:
            del core[k]
    return sorted(core)


model = json.load(open("model.json"))
for key in ("observers", "permitted_variations", "competing_readings"):
    if model.get(key):
        raise NotImplementedError(key)


def domain(spec):
    if spec["type"] != "int":
        raise NotImplementedError(spec["type"])
    return spec["values"] if "values" in spec else list(range(spec["min"], spec["max"] + 1))


xdom = {k: domain(v) for k, v in model["inputs"].items()}
bdom = {k: domain(v) for k, v in model["behavior"].items()}
dcs = model.get("domain_constraints", [])
obs = model.get("obligations", []) + model.get("assumptions", [])
cas = model.get("consumer_assumptions", [])

X = {k: Int(f"x.{k}") for k in xdom}
B = {k: Int(f"b.{k}") for k in bdom}
B2 = {k: Int(f"b_alt.{k}") for k in bdom}


def typed(vs, dom):
    return [Or([vs[k] == v for v in dom[k]]) for k in dom]


def points(dom):
    return [dict(zip(dom, vals)) for vals in itertools.product(*dom.values())]


def concrete(m, vs):
    return {k: m.eval(v, model_completion=True).as_long() for k, v in vs.items()}


Dn = {c["id"]: evaluate(c["expr"], X, B) for c in dcs}
Sn = {c["id"]: evaluate(c["expr"], X, B) for c in obs}
Tx, Tb = typed(X, xdom), typed(B, bdom)
D = Tx + list(Dn.values())
S = Tb + list(Sn.values())
S2 = typed(B2, bdom) + [evaluate(c["expr"], X, B2) for c in obs]


def D_ok(x):
    return all(x[k] in xdom[k] for k in xdom) and all(evaluate(c["expr"], x, {}) for c in dcs)


def S_ok(x, b):
    return all(b[k] in bdom[k] for k in bdom) and all(evaluate(c["expr"], x, b) for c in obs)


def check_witness(w):
    x = w["input"]
    assert D_ok(x)
    if w["kind"] == "totality_hole":
        assert not any(S_ok(x, b) for b in points(bdom))
        return
    assert S_ok(x, w["behavior"])
    if w["kind"] == "divergence":
        assert S_ok(x, w["behavior_alt"]) and w["behavior"] != w["behavior_alt"]
        assert w["observer_values"] == [w["behavior"], w["behavior_alt"]]
    else:
        ca = next(c for c in cas if c["id"] == w["assumption_id"])
        assert not evaluate(ca["expr"], x, w["behavior"])


kinds, mus, witnesses = [], [], []
consistency, totality, incomplete = "sat", "skipped", False


def emit(kind, verdict, **fields):
    w = {"schema_version": "underspec.witness/v1", "witness_id": f"w{len(witnesses) + 1}",
         "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
         "expected_verdict": verdict, **fields}
    check_witness(w)
    witnesses.append(w)
    if kind == "consumer_assumption_violation":
        kind = "consumer_assumption_violated"
    if kind not in kinds:
        kinds.append(kind)


try:
    if solve(*D) is None:
        consistency = "unsat"
        kinds.append("inconsistent")
        mus = minimize(Dn, Tx)
    elif solve(*D, *S) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = minimize({**Dn, **Sn}, Tx + Tb)
    else:
        # Finite expansion of "forall b: not S(x, b)".
        no_b = [Not(substitute(And(S), *[(B[k], IntVal(b[k])) for k in B]))
                for b in points(bdom)]
        m = solve(*D, *no_b)
        totality = "total" if m is None else "hole_found"
        if m is not None:
            x = concrete(m, X)
            emit("totality_hole", "totality_hole", input=x)
            mus = minimize(Sn, Tb + [X[k] == x[k] for k in X])

        m = solve(*D, *S, *S2, Or([B[k] != B2[k] for k in B]))
        if m is not None:
            b, b2 = concrete(m, B), concrete(m, B2)
            emit("divergence", "divergence", input=concrete(m, X), behavior=b,
                 behavior_alt=b2, observer_id="default_identity", observer_values=[b, b2])

        for ca in cas:
            m = solve(*D, *S, Not(evaluate(ca["expr"], X, B)))
            if m is not None:
                emit("consumer_assumption_violation", "assumption_violated",
                     input=concrete(m, X), behavior=concrete(m, B), assumption_id=ca["id"])

    # Independent brute-force cross-check of every verdict.
    xs = [x for x in points(xdom) if D_ok(x)]
    sols = [(x, [b for b in points(bdom) if S_ok(x, b)]) for x in xs]
    assert (consistency == "sat") == any(bs for _, bs in sols)
    if consistency == "sat":
        assert (totality == "hole_found") == any(not bs for _, bs in sols)
        assert ("divergence" in kinds) == any(len(bs) > 1 for _, bs in sols)
        violated = {c["id"] for c in cas for x, bs in sols for b in bs
                    if not evaluate(c["expr"], x, b)}
        assert violated == {w["assumption_id"] for w in witnesses if "assumption_id" in w}
except Unknown:
    incomplete = True

status = "incomplete" if incomplete else "findings" if kinds else "clean"
uncovered = any(c.get("status") in ("unmodeled_unsupported", "abstracted")
                for c in model.get("clauses", []) + model.get("coverage", []))
result = {
    "status": status,
    "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean" and not uncovered,
    "mus_ids": mus,
    "checked_witnesses": witnesses,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
