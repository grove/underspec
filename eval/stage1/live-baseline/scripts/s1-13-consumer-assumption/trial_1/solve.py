"""Check model.json with Z3 (scalar int/bool fragment) and write result.json."""
import ast
import itertools
import json
import operator
from types import SimpleNamespace

import z3

DIGEST = "sha256:ce86962d4b1027a38595eb1549096d507b9912a511b027b3dc169dc3537abcb5"
OPS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
    ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
}

with open("model.json") as f:
    M = json.load(f)
for key in ("observers", "permitted_variations", "competing_readings"):
    if M.get(key):
        raise NotImplementedError(f"model section {key!r} is not supported")


class Unknown(Exception):
    pass


def to_z3(src, env):
    def go(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (bool, int)):
            return z3.BoolVal(n.value) if isinstance(n.value, bool) else z3.IntVal(n.value)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return env[n.value.id][n.attr]
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            return OPS[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.Compare) and all(type(o) in OPS for o in n.ops):
            xs = [go(e) for e in [n.left, *n.comparators]]
            return z3.And([OPS[type(o)](a, b) for o, a, b in zip(n.ops, xs, xs[1:])])
        if isinstance(n, ast.BoolOp):
            return (z3.And if isinstance(n.op, ast.And) else z3.Or)([go(v) for v in n.values])
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return z3.Not(go(n.operand))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -go(n.operand)
        raise NotImplementedError(f"unsupported expression: {src}")
    return go(ast.parse(src, mode="eval").body)


def concrete(src, x, b=None):
    """Evaluate in plain Python, independently of the Z3 translation."""
    return bool(eval(src, {"__builtins__": {}},
                     {"x": SimpleNamespace(**x), "b": SimpleNamespace(**(b or {}))}))


def values(t):
    if t["type"] == "bool":
        return [False, True]
    if t["type"] == "int":
        return t["values"] if "values" in t else list(range(t["min"], t["max"] + 1))
    raise NotImplementedError(f"unsupported type: {t}")


def declare(decls, prefix):
    return {n: (z3.Bool if t["type"] == "bool" else z3.Int)(f"{prefix}.{n}")
            for n, t in decls.items()}


def typed(decls, vs):
    return [z3.Or([vs[n] == v for v in values(t)]) for n, t in decls.items()]


def points(decls):
    return [dict(zip(decls, c)) for c in itertools.product(*map(values, decls.values()))]


def solve(cs):
    s = z3.Solver()
    s.add(cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def extract(model, vs):
    out = {}
    for n, v in vs.items():
        e = model.eval(v, model_completion=True)
        out[n] = z3.is_true(e) if z3.is_bool(e) else e.as_long()
    return out


def mus(background, named):
    core = dict(named)
    assert solve(background + list(core.values())) is None
    for cid in list(core):
        rest = [c for k, c in core.items() if k != cid]
        if solve(background + rest) is None:
            del core[cid]
    return sorted(core)


INP, BEH = M["inputs"], M["behavior"]
DOM = M.get("domain_constraints", [])
OBL = M.get("obligations", []) + M.get("assumptions", [])
CAS = M.get("consumer_assumptions", [])

X, B, B2 = declare(INP, "x"), declare(BEH, "b"), declare(BEH, "b_alt")
TX, TB, TB2 = typed(INP, X), typed(BEH, B), typed(BEH, B2)
env, env2 = {"x": X, "b": B}, {"x": X, "b": B2}
dom = {c["id"]: to_z3(c["expr"], env) for c in DOM}
obl = {c["id"]: to_z3(c["expr"], env) for c in OBL}
D = TX + list(dom.values())
S = TB + list(obl.values())
S2 = TB2 + [to_z3(c["expr"], env2) for c in OBL]


def in_D(x):
    return x in points(INP) and all(concrete(c["expr"], x) for c in DOM)


def in_S(x, b):
    return b in points(BEH) and all(concrete(c["expr"], x, b) for c in OBL)


def verify(w):
    x, b = w["input"], w.get("behavior")
    if not in_D(x):
        return False
    if w["kind"] == "totality_hole":
        return not any(in_S(x, p) for p in points(BEH))
    if w["kind"] == "divergence":
        alt = w["behavior_alt"]
        return in_S(x, b) and in_S(x, alt) and b != alt and w["observer_values"] == [b, alt]
    ca = next(c for c in CAS if c["id"] == w["assumption_id"])
    return in_S(x, b) and not concrete(ca["expr"], x, b)


def run(res):
    kinds, wits = res["finding_kinds"], res["checked_witnesses"]

    def witness(kind, verdict, **fields):
        w = {"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
             "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
             "expected_verdict": verdict, **fields}
        assert verify(w), w
        wits.append(w)
        if kind_name[kind] not in kinds:
            kinds.append(kind_name[kind])

    kind_name = {"totality_hole": "totality_hole", "divergence": "divergence",
                 "consumer_assumption_violation": "consumer_assumption_violated"}

    if solve(D) is None:
        res.update(consistency="unsat", totality="skipped", mus_ids=mus(TX, dom))
        kinds.append("inconsistent")
        return
    if solve(D + S) is None:
        res.update(consistency="unsat", totality="hole_found",
                   mus_ids=mus(TX + TB, {**dom, **obl}))
        kinds.append("inconsistent")
        return
    res["consistency"] = "sat"

    # Behaviors are finite, so expand "forall b: not S(x, b)" explicitly.
    s_expr = z3.And(list(obl.values()))
    none_ok = [z3.Not(z3.substitute(s_expr, *[
        (B[n], z3.BoolVal(v) if isinstance(v, bool) else z3.IntVal(v)) for n, v in p.items()]))
        for p in points(BEH)]
    m = solve(D + none_ok)
    res["totality"] = "total" if m is None else "hole_found"
    if m is not None:
        x = extract(m, X)
        witness("totality_hole", "totality_hole", input=x)
        res["mus_ids"] = mus(TB + [X[n] == v for n, v in x.items()], obl)

    m = solve(D + S + S2 + [z3.Or([B[n] != B2[n] for n in BEH])])
    if m is not None:
        b, alt = extract(m, B), extract(m, B2)
        witness("divergence", "divergence", input=extract(m, X), behavior=b, behavior_alt=alt,
                observer_id="default_identity", observer_values=[b, alt])

    for ca in CAS:
        m = solve(D + S + [z3.Not(to_z3(ca["expr"], env))])
        if m is not None:
            witness("consumer_assumption_violation", "assumption_violated",
                    input=extract(m, X), behavior=extract(m, B), assumption_id=ca["id"])


def cross_check(res):
    """Compare Z3 verdicts with exhaustive enumeration."""
    table = [(x, [b for b in points(BEH) if in_S(x, b)]) for x in points(INP) if in_D(x)]
    sat = any(bs for _, bs in table)
    assert (res["consistency"] == "sat") == sat
    if sat:
        expected = set()
        if any(not bs for _, bs in table):
            expected.add("totality_hole")
        if any(len(bs) > 1 for _, bs in table):
            expected.add("divergence")
        if any(not concrete(c["expr"], x, b) for c in CAS for x, bs in table for b in bs):
            expected.add("consumer_assumption_violated")
        assert set(res["finding_kinds"]) == expected


res = {"status": "clean", "exit_code": 0, "consistency": "unsat", "totality": "skipped",
       "finding_kinds": [], "full_spec_clean_eligible": False, "mus_ids": [],
       "checked_witnesses": [], "revision_exit_code": None}
try:
    run(res)
    cross_check(res)
    if res["finding_kinds"]:
        res.update(status="findings", exit_code=10)
except Unknown:
    res.update(status="incomplete", exit_code=20)

clauses = M.get("clauses", []) + (M["coverage"] if isinstance(M.get("coverage"), list) else [])
res["full_spec_clean_eligible"] = res["status"] == "clean" and not any(
    c.get("status") in ("unmodeled_unsupported", "abstracted") for c in clauses)

with open("result.json", "w") as f:
    json.dump(res, f, indent=2)
    f.write("\n")
