"""Verify model.json (scalar int fragment) with Z3; unsupported constructs raise."""
import ast
import itertools
import json
import operator as op

import z3

DIGEST = "sha256:56070641363368b3959518e9e4bccf81d845ca5d489e2f6f660ffb8dc69c8a3f"
M = json.load(open("model.json"))
SUPPORTED = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
             "domain_constraints", "obligations", "assumptions", "coverage"}
assert not {k for k in M if k not in SUPPORTED and M[k]}, "unsupported model section"


def ediv(a, b):
    return (a - a % abs(b)) // b


CMP = {ast.Eq: op.eq, ast.NotEq: op.ne, ast.Lt: op.lt, ast.LtE: op.le,
       ast.Gt: op.gt, ast.GtE: op.ge}
ARITH = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul}
CONCRETE = {"div": ediv, "mod": lambda a, b: a % abs(b), "min": min, "max": max,
            "and": lambda v: all(v), "or": lambda v: any(v), "not": op.not_}
SYMBOLIC = {"div": lambda a, b: a / b, "mod": lambda a, b: a % b,
            "min": lambda a, b: z3.If(a <= b, a, b),
            "max": lambda a, b: z3.If(a >= b, a, b),
            "and": lambda v: z3.And(*v), "or": lambda v: z3.Or(*v), "not": z3.Not}


def ev(n, env, F):
    """Evaluate an expression AST, concretely or symbolically depending on F."""
    if isinstance(n, ast.Expression):
        return ev(n.body, env, F)
    if isinstance(n, ast.Constant) and type(n.value) is int:
        return z3.IntVal(n.value) if F is SYMBOLIC else n.value
    if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
        return env[n.value.id][n.attr]
    if isinstance(n, ast.BoolOp):
        return F["and" if isinstance(n.op, ast.And) else "or"]([ev(v, env, F) for v in n.values])
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
        return F["not"](ev(n.operand, env, F))
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
        return -ev(n.operand, env, F)
    if isinstance(n, ast.BinOp) and type(n.op) in ARITH:
        return ARITH[type(n.op)](ev(n.left, env, F), ev(n.right, env, F))
    if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP:
        return CMP[type(n.ops[0])](ev(n.left, env, F), ev(n.comparators[0], env, F))
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) \
            and n.func.id in ("div", "mod", "min", "max") and len(n.args) == 2:
        return F[n.func.id](*(ev(a, env, F) for a in n.args))
    raise NotImplementedError(ast.dump(n))


def values(t):
    assert t["type"] == "int", "unsupported type"
    return list(t["values"]) if "values" in t else list(range(t["min"], t["max"] + 1))


def space(ts):
    return [dict(zip(ts, v)) for v in itertools.product(*map(values, ts.values()))]


def symbols(prefix, ts):
    vs = {k: z3.Int(f"{prefix}.{k}") for k in ts}
    return vs, [z3.Or([v == c for c in values(ts[k])]) for k, v in vs.items()]


def load(section):
    return {c["id"]: ast.parse(c["expr"], mode="eval") for c in M.get(section) or []}


DOM = load("domain_constraints")
OBL = {**load("obligations"), **load("assumptions")}


class Unknown(Exception):
    pass


def check(*cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def sym(cs, x, b=None):
    return [ev(e, {"x": x, "b": b}, SYMBOLIC) for e in cs.values()]


def holds(cs, x, b=None):
    return all(ev(e, {"x": x, "b": b}, CONCRETE) for e in cs.values())


def conc(m, vs):
    return {k: m.eval(v, model_completion=True).as_long() for k, v in vs.items()}


def lits(vals):
    return {k: z3.IntVal(v) for k, v in vals.items()}


def mus(cs, x, b, fixed):
    core = dict(cs)
    for cid in list(core):
        rest = {k: v for k, v in core.items() if k != cid}
        if check(*fixed, *sym(rest, x, b)) is None:
            core = rest
    return sorted(core)


X, tx = symbols("x", M["inputs"])
B, tb = symbols("b", M["behavior"])
B2, tb2 = symbols("b_alt", M["behavior"])
XS, BS = space(M["inputs"]), space(M["behavior"])
kinds, wits, core = [], [], []


def witness(kind, x, **extra):
    kinds.append(kind)
    wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                 "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                 "expected_verdict": kind, "input": x, **extra})


consistency, totality, unknown = "sat", "skipped", False
try:
    dom = tx + sym(DOM, X)
    if check(*dom) is None:
        consistency, core = "unsat", mus(DOM, X, None, tx)
        kinds.append("inconsistent")
    elif check(*dom, *tb, *sym(OBL, X, B)) is None:
        consistency, totality = "unsat", "hole_found"
        core = mus({**DOM, **OBL}, X, B, tx + tb)
        kinds.append("inconsistent")
    else:
        # The behavior space is finite, so expand "forall b" explicitly.
        m = check(*dom, *(z3.Not(z3.And(*sym(OBL, X, lits(b)))) for b in BS))
        totality = "total"
        if m is not None:
            x = conc(m, X)
            totality, core = "hole_found", mus(OBL, lits(x), B, tb)
            witness("totality_hole", x)
        m = check(*dom, *tb, *tb2, *sym(OBL, X, B), *sym(OBL, X, B2),
                  z3.Or([B[k] != B2[k] for k in B]))
        if m is not None:
            b, b2 = conc(m, B), conc(m, B2)
            witness("divergence", conc(m, X), behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])
except Unknown:
    unknown = True

for w in wits:
    x = w["input"]
    assert x in XS and holds(DOM, x)
    if w["kind"] == "totality_hole":
        assert not any(holds(OBL, x, b) for b in BS)
    else:
        b, b2 = w["behavior"], w["behavior_alt"]
        assert b in BS and b2 in BS and b != b2 and holds(OBL, x, b) and holds(OBL, x, b2)

if not unknown:
    # Independent exhaustive cross-check of the Z3 verdicts.
    counts = [sum(holds(OBL, x, b) for b in BS) for x in XS if holds(DOM, x)]
    assert (consistency == "sat") == any(counts)
    if consistency == "sat":
        assert (totality == "total") == all(counts)
        assert ("divergence" in kinds) == any(c > 1 for c in counts)
    print(f"cross-check: {len(counts)} inputs, behaviors per input {min(counts, default=0)}"
          f"..{max(counts, default=0)}")

bad = {"unmodeled_unsupported", "abstracted"}
cov = M.get("coverage") or {}
cov_items = M["clauses"] + (cov.get("clauses") or [] if isinstance(cov, dict) else cov)
status = "incomplete" if unknown else "findings" if kinds else "clean"
result = {
    "status": status,
    "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean"
    and not any(c.get("status") in bad for c in cov_items),
    "mus_ids": core,
    "checked_witnesses": wits,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
