"""Verify model.json with Z3; witnesses are re-checked by a concrete evaluator."""
import ast
import itertools
import json
import operator

import z3

DIGEST = "sha256:ca5cfe6bf0cbf85518e832a7f623bda0793733da6319b1f3d177646829cb6d10"
M = json.load(open("model.json"))

# This script supports exactly the features this frozen model uses; fail loudly otherwise.
KNOWN = {"schema_version", "id", "title", "clauses", "inputs", "behavior", "obligations",
         "domain_constraints", "assumptions"}
extra = {k for k, v in M.items() if k not in KNOWN and v}
if extra:
    raise NotImplementedError(f"unsupported model sections: {extra}")

CMP = {ast.GtE: operator.ge, ast.LtE: operator.le, ast.Gt: operator.gt,
       ast.Lt: operator.lt, ast.Eq: operator.eq, ast.NotEq: operator.ne}
ARITH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}


def py_mod(a, b):
    return a % abs(b)


def py_div(a, b):
    return (a - py_mod(a, b)) // b


# Z3 integer div/mod are Euclidean (0 <= r < |b|) by SMT-LIB definition.
CONCRETE = {"div": py_div, "mod": py_mod}
SYMBOLIC = {"div": lambda a, b: z3.IntVal(a) / b if isinstance(a, int) else a / b,
            "mod": lambda a, b: z3.IntVal(a) % b if isinstance(a, int) else a % b}


def evaluate(expr, x, b, funcs):
    def go(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -go(n.operand)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.BinOp) and type(n.op) in ARITH:
            return ARITH[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            return CMP[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and len(n.args) == 2:
            return funcs[n.func.id](*map(go, n.args))
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(expr, mode="eval").body)


def domain(spec):
    if spec["type"] != "int":
        raise NotImplementedError(spec["type"])
    return spec["values"] if "values" in spec else list(range(spec["min"], spec["max"] + 1))


def symbols(section, tag):
    return {n: z3.Int(f"{tag}.{n}") for n in M[section]}


def bounds(section, vs):
    return z3.And([z3.Or([vs[n] == v for v in domain(s)]) for n, s in M[section].items()])


def points(section):
    names = list(M[section])
    return [dict(zip(names, t)) for t in itertools.product(*(domain(M[section][n]) for n in names))]


class Unknown(Exception):
    pass


def solve(*cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def concrete(m, vs):
    return {n: m.eval(v, model_completion=True).as_long() for n, v in vs.items()}


def minimize(base, named):
    core = dict(named)
    for cid in list(core):
        rest = {k: v for k, v in core.items() if k != cid}
        if solve(*base, *rest.values()) is None:
            core = rest
    return sorted(core)


DC = M.get("domain_constraints", [])
OB = M["obligations"] + M.get("assumptions", [])
X, B, B2 = symbols("inputs", "x"), symbols("behavior", "b"), symbols("behavior", "b_alt")
BX, BB, BB2 = bounds("inputs", X), bounds("behavior", B), bounds("behavior", B2)


def constraints(cs, x, b):
    return {c["id"]: evaluate(c["expr"], x, b, SYMBOLIC) for c in cs}


def holds(cs, x, b):
    return all(evaluate(c["expr"], x, b, CONCRETE) for c in cs)


def in_domain(section, val):
    return val.keys() == M[section].keys() and all(val[n] in domain(s) for n, s in M[section].items())


def verify(w):
    x = w["input"]
    assert in_domain("inputs", x) and holds(DC, x, {})
    if w["kind"] == "totality_hole":
        assert not any(holds(OB, x, b) for b in points("behavior"))
    else:
        a, b = w["behavior"], w["behavior_alt"]
        assert all(in_domain("behavior", v) and holds(OB, x, v) for v in (a, b))
        assert a != b and w["observer_values"] == [a, b]


kinds, witnesses, mus = [], [], []
consistency, totality = "sat", "total"


def emit(kind, **fields):
    w = {"schema_version": "underspec.witness/v1", "witness_id": f"w{len(witnesses) + 1}",
         "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
         "expected_verdict": kind, **fields}
    verify(w)
    kinds.append(kind)
    witnesses.append(w)


def run():
    global consistency, totality, mus
    D, S, S2 = constraints(DC, X, B), constraints(OB, X, B), constraints(OB, X, B2)
    if solve(BX, *D.values()) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        mus = minimize([BX], D)
        return
    if solve(BX, BB, *D.values(), *S.values()) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = minimize([BX, BB], {**D, **S})
        return

    # Expand the universal over b's finite domain, keeping the query quantifier-free.
    no_b = [z3.Not(z3.And(list(constraints(OB, X, {n: z3.IntVal(v) for n, v in b.items()}).values())))
            for b in points("behavior")]
    m = solve(BX, *D.values(), *no_b)
    if m is not None:
        totality = "hole_found"
        x = concrete(m, X)
        emit("totality_hole", input=x)
        mus = minimize([BB] + [X[n] == v for n, v in x.items()], S)

    m = solve(BX, BB, BB2, *D.values(), *S.values(), *S2.values(),
              z3.Or([B[n] != B2[n] for n in B]))
    if m is not None:
        a, b = concrete(m, B), concrete(m, B2)
        emit("divergence", input=concrete(m, X), behavior=a, behavior_alt=b,
             observer_id="default_identity", observer_values=[a, b])


try:
    run()
    status = "findings" if kinds else "clean"
except Unknown:
    status = "incomplete"

# Exhaustive cross-check of the Z3 verdicts over the finite state space.
if status != "incomplete":
    counts = [sum(holds(OB, x, b) for b in points("behavior"))
              for x in points("inputs") if holds(DC, x, {})]
    assert (consistency == "sat") == any(counts)
    if consistency == "sat":
        assert (totality == "total") == all(counts)
        assert ("divergence" in kinds) == any(c > 1 for c in counts)

opaque = any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
result = {
    "status": status,
    "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean" and not opaque,
    "mus_ids": mus,
    "checked_witnesses": witnesses,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
