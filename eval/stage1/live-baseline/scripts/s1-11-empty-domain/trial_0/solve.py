"""Verify model.json with Z3. Supports bounded-int/bool variables and
comparison/arithmetic/boolean expressions; anything else raises an error."""
import ast
import itertools
import json
import operator as op
from z3 import And, Bool, BoolVal, Int, IntVal, Not, Or, Solver, sat, substitute, unknown

DIGEST = "sha256:6c76746151ce11a88378926b55a3ac91292bc1d4e744b12304366cd089e93e06"
OPS = {ast.Lt: op.lt, ast.LtE: op.le, ast.Gt: op.gt, ast.GtE: op.ge, ast.Eq: op.eq,
       ast.NotEq: op.ne, ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul}


class Unknown(Exception):
    pass


def solve(*fs):
    s = Solver()
    s.add(*fs)
    r = s.check()
    if r == unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == sat else None


def translate(src, env):
    def go(n):
        if isinstance(n, ast.BoolOp):
            return (And if isinstance(n.op, ast.And) else Or)(*map(go, n.values))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return Not(go(n.operand))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -go(n.operand)
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in OPS:
            return OPS[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            return OPS[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return env[f"{n.value.id}.{n.attr}"]
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return IntVal(n.value)
        raise NotImplementedError(f"unsupported expression: {src}")
    return go(ast.parse(src, mode="eval").body)


def values(d):
    if d["type"] == "bool":
        return [False, True]
    if d["type"] == "int":
        return d["values"] if "values" in d else list(range(d["min"], d["max"] + 1))
    raise NotImplementedError(f"unsupported type: {d['type']}")


def lit(v):
    return BoolVal(v) if isinstance(v, bool) else IntVal(v)


def declare(decls, prefix):
    return {k: (Bool if d["type"] == "bool" else Int)(f"{prefix}.{k}") for k, d in decls.items()}


def typed(decls, vs):
    return And(*[Or(*[vs[k] == lit(v) for v in values(d)]) for k, d in decls.items()])


def bind(vs, vals):
    return And(*[vs[k] == lit(vals[k]) for k in vs])


def concrete(m, vs):
    out = {}
    for k, v in vs.items():
        e = m.eval(v, model_completion=True)
        out[k] = e.as_long() if e.sort().name() == "Int" else str(e) == "True"
    return out


def mus(named, base):
    core = dict(named)
    assert solve(base, *core.values()) is None
    for cid in list(named):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(base, *trial.values()) is None:
            core = trial
    assert solve(base, *core.values()) is None
    for cid in core:
        assert solve(base, *[v for k, v in core.items() if k != cid]) is not None
    return sorted(core)


def verify(model):
    for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
        if model.get(key):
            raise NotImplementedError(f"unsupported model feature: {key}")
    xd, bd = model["inputs"], model["behavior"]
    x, b, b2 = declare(xd, "x"), declare(bd, "b"), declare(bd, "b_alt")
    env = {**{f"x.{k}": v for k, v in x.items()}, **{f"b.{k}": v for k, v in b.items()}}
    tx, tb, tb2 = typed(xd, x), typed(bd, b), typed(bd, b2)
    dom = {c["id"]: translate(c["expr"], env) for c in model.get("domain_constraints", [])}
    obl = {c["id"]: translate(c["expr"], env)
           for c in model.get("obligations", []) + model.get("assumptions", [])}
    D, S = And(tx, *dom.values()), And(*obl.values())
    S2 = substitute(S, *[(b[k], b2[k]) for k in b])
    kinds, core, wits = [], [], []

    def witness(kind, **fields):
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                     "expected_verdict": kind, **fields})

    if solve(D) is None:
        cons, tot = "unsat", "skipped"
        kinds.append("inconsistent")
        core = mus(dom, tx)
    elif solve(D, tb, S) is None:
        cons, tot = "unsat", "hole_found"
        kinds.append("inconsistent")
        core = mus({**dom, **obl}, And(tx, tb))
    else:
        cons, tot = "sat", "total"
        # b ranges over a finite domain, so expand the universal quantifier.
        rows = itertools.product(*[values(d) for d in bd.values()])
        no_b = [Not(substitute(S, *[(v, lit(c)) for v, c in zip(b.values(), row)])) for row in rows]
        m = solve(D, *no_b)
        if m is not None:
            xv = concrete(m, x)
            assert solve(D, bind(x, xv)) is not None
            tot = "hole_found"
            kinds.append("totality_hole")
            core = mus(obl, And(bind(x, xv), tb))
            witness("totality_hole", input=xv)
        m = solve(D, tb, tb2, S, S2, Or(*[b[k] != b2[k] for k in b]))
        if m is not None:
            xv, bv, cv = concrete(m, x), concrete(m, b), concrete(m, b2)
            assert bv != cv
            for beh in (bv, cv):
                assert solve(D, tb, S, bind(x, xv), bind(b, beh)) is not None
            kinds.append("divergence")
            witness("divergence", input=xv, behavior=bv, behavior_alt=cv,
                    observer_id="default_identity", observer_values=[bv, cv])

    coverage_ok = all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                      for c in model.get("clauses", []) + model.get("coverage", []))
    return {"status": "findings" if kinds else "clean", "exit_code": 10 if kinds else 0,
            "consistency": cons, "totality": tot, "finding_kinds": kinds,
            "full_spec_clean_eligible": coverage_ok and not kinds, "mus_ids": core,
            "checked_witnesses": wits, "revision_exit_code": None}


if __name__ == "__main__":
    with open("model.json") as f:
        model = json.load(f)
    try:
        result = verify(model)
    except Unknown as e:
        print("solver returned unknown:", e)
        result = {"status": "incomplete", "exit_code": 20, "consistency": "unsat",
                  "totality": "skipped", "finding_kinds": [], "full_spec_clean_eligible": False,
                  "mus_ids": [], "checked_witnesses": [], "revision_exit_code": None}
        # The schema has no "unknown" value; status/exit_code carry the real verdict.
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
