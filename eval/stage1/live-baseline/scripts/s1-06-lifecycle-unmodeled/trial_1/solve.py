"""Z3 checks for model.json. Supports bool variables and and/or/not/==/!= only;
any other model feature is rejected rather than silently ignored."""
import ast
import itertools
import json
import z3

DIGEST = "sha256:2990eac541909ab8a0ef8911be514368da3562a1205ba7ca39d7db1de266120e"
M = json.load(open("model.json"))

for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(key)
for v in (*M["inputs"].values(), *M["behavior"].values()):
    if v["type"] != "bool":
        raise NotImplementedError(v["type"])


class Unknown(Exception):
    pass


def ev(expr, env, sym):
    """Evaluate over Z3 terms (sym=True) or concrete Python bools (sym=False)."""
    def go(n):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return env[n.value.id][n.attr]
        if isinstance(n, ast.Constant) and isinstance(n.value, bool):
            return z3.BoolVal(n.value) if sym else n.value
        if isinstance(n, ast.BoolOp):
            vs = [go(v) for v in n.values]
            conj = isinstance(n.op, ast.And)
            return (z3.And if conj else z3.Or)(vs) if sym else (all if conj else any)(vs)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return z3.Not(go(n.operand)) if sym else not go(n.operand)
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            a, b = go(n.left), go(n.comparators[0])
            if isinstance(n.ops[0], ast.Eq):
                return a == b
            if isinstance(n.ops[0], ast.NotEq):
                return a != b
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(expr, mode="eval").body)


def solve(*fs):
    s = z3.Solver()
    s.add(*fs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def mus(named, *fixed):
    core = dict(named)
    for cid in list(core):
        rest = [f for k, f in core.items() if k != cid]
        if solve(*fixed, *rest) is None:
            del core[cid]
    return sorted(core)


X = {n: z3.Bool("x." + n) for n in M["inputs"]}
B = {n: z3.Bool("b." + n) for n in M["behavior"]}
B2 = {n: z3.Bool("b_alt." + n) for n in M["behavior"]}
dom = M.get("domain_constraints", [])
obl = M["obligations"] + M.get("assumptions", [])


def enc(cs, b):
    return {c["id"]: ev(c["expr"], {"x": X, "b": b}, True) for c in cs}


def vals(m, vs):
    return {n: z3.is_true(m.eval(v, model_completion=True)) for n, v in vs.items()}


def holds(cs, x, b):
    return all(ev(c["expr"], {"x": x, "b": b}, False) for c in cs)


def assignments(vs):
    return [dict(zip(vs, t)) for t in itertools.product([False, True], repeat=len(vs))]


D, S, S2 = enc(dom, B), enc(obl, B), enc(obl, B2)
d = list(D.values())
kinds, wits, mus_ids = [], [], []


def witness(kind, **kw):
    wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                 "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                 "expected_verdict": kind, **kw})


incomplete = False
consistency, totality = "unsat", "skipped"
try:
    if solve(*d) is None:
        kinds.append("inconsistent")
        mus_ids = mus(D)
    elif solve(*d, *S.values()) is None:
        totality = "hole_found"
        kinds.append("inconsistent")
        mus_ids = mus({**D, **S})
    else:
        consistency = "sat"
        m = solve(*d, z3.ForAll(list(B.values()), z3.Not(z3.And(*S.values()))))
        totality = "total" if m is None else "hole_found"
        if m is not None:
            x = vals(m, X)
            kinds.append("totality_hole")
            witness("totality_hole", input=x)
            mus_ids = mus(S, *(X[n] == v for n, v in x.items()))
        m = solve(*d, *S.values(), *S2.values(), z3.Or([B[n] != B2[n] for n in B]))
        if m is not None:
            b, b2 = vals(m, B), vals(m, B2)
            kinds.append("divergence")
            witness("divergence", input=vals(m, X), behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])
except Unknown:
    incomplete = True

# Concrete replay of witnesses, independent of Z3.
for w in wits:
    x = w["input"]
    assert holds(dom, x, {})
    if w["kind"] == "totality_hole":
        assert not any(holds(obl, x, b) for b in assignments(B))
    else:
        assert holds(obl, x, w["behavior"]) and holds(obl, x, w["behavior_alt"])
        assert w["behavior"] != w["behavior_alt"]

# Exhaustive cross-check of the verdicts, including the "no finding" ones.
if not incomplete:
    counts = [sum(holds(obl, x, b) for b in assignments(B))
              for x in assignments(X) if holds(dom, x, {})]
    assert (consistency == "sat") == any(counts)
    if consistency == "sat":
        assert (totality == "total") == all(counts)
        assert ("divergence" in kinds) == any(c > 1 for c in counts)

status, code = (("incomplete", 20) if incomplete else
                ("findings", 10) if kinds else ("clean", 0))
gaps = any(c["status"] in ("unmodeled_unsupported", "abstracted") for c in M.get("coverage", []))
json.dump({
    "status": status, "exit_code": code, "consistency": consistency, "totality": totality,
    "finding_kinds": kinds, "full_spec_clean_eligible": status == "clean" and not gaps,
    "mus_ids": mus_ids, "checked_witnesses": wits, "revision_exit_code": None,
}, open("result.json", "w"), indent=2)
