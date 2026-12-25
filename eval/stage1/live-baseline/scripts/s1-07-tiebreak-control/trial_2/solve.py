"""Z3 checks for model.json. Constructs this model does not use are rejected, never ignored."""
import ast
import itertools
import json
import operator

from z3 import And, BoolVal, Int, IntVal, Not, Or, Solver, sat, simplify, substitute, is_true, unknown

DIGEST = "sha256:0830f1da438c4cd92da512207946b86f57e3e555daf4959463902cba0427aac2"
M = json.load(open("model.json"))

for key in ("observers", "competing_readings", "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(key)


class Unknown(Exception):
    pass


def solve(*constraints):
    s = Solver()
    s.add(*constraints)
    r = s.check()
    if r == unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == sat else None


def domain(spec):
    if spec["type"] != "int":
        raise NotImplementedError(spec["type"])
    return spec["values"] if "values" in spec else list(range(spec["min"], spec["max"] + 1))


def declare(section, prefix):
    return {n: Int(f"{prefix}.{n}") for n in M[section]}


def typed(section, vs):
    return And([Or([vs[n] == v for v in domain(s)]) for n, s in M[section].items()])


CMP = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
       ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


def translate(expr, x, b):
    def go(n):
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP:
            return CMP[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return IntVal(n.value)
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(expr, mode="eval").body)


def constraints(keys, x, b):
    return {c["id"]: translate(c["expr"], x, b) for k in keys for c in M.get(k, [])}


X, B, B2 = declare("inputs", "x"), declare("behavior", "b"), declare("behavior", "b2")
TX, TB, TB2 = typed("inputs", X), typed("behavior", B), typed("behavior", B2)
D = constraints(["domain_constraints"], X, {})
SK = ["obligations", "assumptions"]
S, S2 = constraints(SK, X, B), constraints(SK, X, B2)


def conj(cs):
    return And([BoolVal(True), *cs.values()])


def values(m, vs):
    return {n: m.eval(v, model_completion=True).as_long() for n, v in vs.items()}


def fix(vs, vals):
    return [vs[n] == v for n, v in vals.items()]


def mus(base, cs):
    core = dict(cs)
    for cid in list(core):
        rest = {k: v for k, v in core.items() if k != cid}
        if solve(*base, conj(rest)) is None:
            core = rest
    return sorted(core)


def holds(f, *assignments):
    pairs = [(vs[n], IntVal(v)) for vs, vals in assignments for n, v in vals.items()]
    return is_true(simplify(substitute(f, *pairs)))


def nonpermitted():
    """b and b2 differ, and every variation leaves some differing field uncovered."""
    parts = [Or([B[n] != B2[n] for n in B])]
    for pv in M.get("permitted_variations", []):
        if pv["scope"]["kind"] != "fields" or set(pv["scope"]) != {"kind", "fields"}:
            raise NotImplementedError(pv["scope"])
        parts.append(Or([BoolVal(False)] + [B[n] != B2[n] for n in B if n not in pv["scope"]["fields"]]))
    return And(parts)


def witness(kind, **fields):
    witnesses.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(witnesses) + 1}",
                      "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                      "expected_verdict": kind, **fields})


kinds, witnesses, mus_ids = [], [], []
consistency, totality, incomplete = "sat", "skipped", False
try:
    if solve(TX, conj(D)) is None:
        consistency = "unsat"
        kinds.append("inconsistent")
        mus_ids = mus([TX], D)
    elif solve(TX, TB, conj(D), conj(S)) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus_ids = mus([TX, TB], {**D, **S})
    else:
        # Expand the finite behavior domain, so no quantifiers are needed.
        no_b = [Not(substitute(conj(S), *[(B[n], IntVal(v)) for n, v in zip(B, vals)]))
                for vals in itertools.product(*(domain(M["behavior"][n]) for n in B))]
        m = solve(TX, conj(D), *no_b)
        if m is None:
            totality = "total"
        else:
            totality = "hole_found"
            kinds.append("totality_hole")
            xv = values(m, X)
            assert holds(And(TX, conj(D)), (X, xv))
            assert solve(*fix(X, xv), TB, conj(S)) is None
            mus_ids = mus([*fix(X, xv), TB], S)
            witness("totality_hole", input=xv)

        base = [TX, TB, TB2, conj(D), conj(S), conj(S2)]
        m = solve(*base, nonpermitted())
        if m is not None:
            xv, bv, b2v = values(m, X), values(m, B), values(m, B2)
            assert holds(And(*base, nonpermitted()), (X, xv), (B, bv), (B2, b2v))
            kinds.append("divergence")
            witness("divergence", input=xv, behavior=bv, behavior_alt=b2v,
                    observer_id="default_identity", observer_values=[bv, b2v])
        raw = solve(*base, Or([B[n] != B2[n] for n in B]))
        print("raw divergence (before permitted_variations):",
              raw and (values(raw, X), values(raw, B), values(raw, B2)))
except Unknown as e:
    print("solver unknown:", e)
    incomplete = True

status, code = ("incomplete", 20) if incomplete else ("findings", 10) if kinds else ("clean", 0)
eligible = status == "clean" and not any(
    c.get("status") in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
result = {"status": status, "exit_code": code, "consistency": consistency, "totality": totality,
          "finding_kinds": kinds, "full_spec_clean_eligible": eligible, "mus_ids": mus_ids,
          "checked_witnesses": witnesses, "revision_exit_code": None}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
