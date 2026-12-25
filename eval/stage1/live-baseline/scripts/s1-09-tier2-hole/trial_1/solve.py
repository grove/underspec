import ast
import json
import operator
from itertools import product
from z3 import And, Int, Not, Or, Solver, sat, unknown

DIGEST = "sha256:a48960c9c5d3da74eaa716ac86d8958cf139d49fbda03cfc5c506c780bbdc6cc"
OPS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
       ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}

model = json.load(open("model.json"))

# This solver covers the features the model uses; reject anything else loudly.
for section in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    assert not model.get(section), f"unsupported section: {section}"


def evaluate(expr, x, b):
    """Evaluate a comparison over Z3 terms or concrete ints."""
    def go(n):
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            return OPS[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        raise NotImplementedError(f"unsupported expression: {expr}")
    return go(ast.parse(expr, mode="eval").body)


def domain(decl):
    assert decl["type"] == "int", f"unsupported type: {decl}"
    return decl["values"] if "values" in decl else list(range(decl["min"], decl["max"] + 1))


X = {k: domain(v) for k, v in model["inputs"].items()}
B = {k: domain(v) for k, v in model["behavior"].items()}
DC = {c["id"]: c["expr"] for c in model.get("domain_constraints", [])}
OB = {c["id"]: c["expr"] for c in model["obligations"] + model.get("assumptions", [])}
ALL = {**DC, **OB}
behaviors = [dict(zip(B, vals)) for vals in product(*B.values())]

x = {k: Int(f"x.{k}") for k in X}
b = {k: Int(f"b.{k}") for k in B}
b2 = {k: Int(f"b_alt.{k}") for k in B}


def typed(vs, doms):
    return And([Or([v == c for c in doms[k]]) for k, v in vs.items()])


def conj(cs, xv, bv):
    return And([evaluate(e, xv, bv) for e in cs.values()])


class Incomplete(Exception):
    pass


def check(*fs):
    s = Solver()
    s.add(*fs)
    r = s.check()
    if r == unknown:
        raise Incomplete(s.reason_unknown())
    return s.model() if r == sat else None


def values(m, vs):
    return {k: m.eval(v, model_completion=True).as_long() for k, v in vs.items()}


def mus(ids, *background):
    def is_unsat(sel):
        return check(*background, conj({i: ALL[i] for i in sel}, x, b)) is None
    core = list(ids)
    assert is_unsat(core)
    for i in list(core):
        rest = [j for j in core if j != i]
        if is_unsat(rest):
            core = rest
    assert is_unsat(core)
    assert all(not is_unsat([j for j in core if j != i]) for i in core)
    return sorted(core)


def holds(cs, xv, bv):
    return all(evaluate(e, xv, bv) for e in cs.values())


def verify(w):
    """Re-check a witness using concrete Python evaluation only."""
    xv = w["input"]
    assert xv.keys() == X.keys() and all(xv[k] in X[k] for k in X)
    assert holds(DC, xv, {})
    if w["kind"] == "totality_hole":
        assert not any(holds(OB, xv, bv) for bv in behaviors)
    else:
        p, q = w["behavior"], w["behavior_alt"]
        assert p in behaviors and q in behaviors and p != q
        assert holds(OB, xv, p) and holds(OB, xv, q)
        assert w["observer_values"] == [p, q]


def run():
    kinds, witnesses, core = [], [], []

    def witness(kind, **fields):
        w = {"schema_version": "underspec.witness/v1", "witness_id": f"w{len(witnesses) + 1}",
             "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
             "expected_verdict": kind, **fields}
        verify(w)
        kinds.append(kind)
        witnesses.append(w)

    tx, tb, tb2 = typed(x, X), typed(b, B), typed(b2, B)
    D = conj(DC, x, b)
    if check(tx, D) is None:
        return "unsat", "skipped", ["inconsistent"], mus(DC, tx), []
    if check(tx, tb, D, conj(OB, x, b)) is None:
        return "unsat", "hole_found", ["inconsistent"], mus(ALL, tx, tb), []

    totality = "total"
    m = check(tx, D, *[Not(conj(OB, x, bv)) for bv in behaviors])
    if m is not None:
        totality = "hole_found"
        hole = values(m, x)
        witness("totality_hole", input=hole)
        core = mus(OB, tb, *[x[k] == v for k, v in hole.items()])

    m = check(tx, tb, tb2, D, conj(OB, x, b), conj(OB, x, b2), Or([b[k] != b2[k] for k in B]))
    if m is not None:
        p, q = values(m, b), values(m, b2)
        witness("divergence", input=values(m, x), behavior=p, behavior_alt=q,
                observer_id="default_identity", observer_values=[p, q])
    return "sat", totality, kinds, core, witnesses


try:
    consistency, totality, kinds, core, witnesses = run()
    status = "findings" if kinds else "clean"
except Incomplete as e:
    print("solver returned unknown:", e)
    consistency, totality, kinds, core, witnesses = "unsat", "skipped", [], [], []
    status = "incomplete"

coverage_ok = all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                  for c in model["clauses"] + model.get("coverage", []))
result = {
    "status": status,
    "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean" and coverage_ok,
    "mus_ids": core,
    "checked_witnesses": witnesses,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
