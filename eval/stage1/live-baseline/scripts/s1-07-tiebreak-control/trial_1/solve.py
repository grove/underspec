"""Verify model.json with Z3 and write result.json."""
import ast
import itertools
import json
import operator

from z3 import And, BoolVal, Int, Not, Or, Solver, sat, unknown

with open("model.json") as f:
    M = json.load(f)

# Fail loudly on model features this script does not implement.
KNOWN = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
         "domain_constraints", "obligations", "assumptions", "permitted_variations"}
if set(M) - KNOWN:
    raise NotImplementedError(f"unsupported sections: {set(M) - KNOWN}")

CMP = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
       ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


class Unknown(Exception):
    pass


def ev(src, x, b):
    """Evaluate a comparison expression over Z3 terms or concrete ints."""
    def go(n):
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            return CMP[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(src, mode="eval").body)


def values(t):
    if t["type"] != "int":
        raise NotImplementedError(t)
    return t["values"] if "values" in t else list(range(t["min"], t["max"] + 1))


def mk(decls, prefix):
    return {k: Int(f"{prefix}.{k}") for k in decls}


def typed(decls, vs):
    return And([Or([vs[k] == v for v in values(t)]) for k, t in decls.items()])


def solve(*fs):
    s = Solver()
    s.add(*fs)
    r = s.check()
    if r == unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == sat else None


def concrete(m, vs):
    return {k: m.eval(v, model_completion=True).as_long() for k, v in vs.items()}


def mus(base, items):
    """Deletion-based minimisation of [(id, formula)], given UNSAT base + items."""
    core = list(items)
    for it in items:
        trial = [c for c in core if c is not it]
        if solve(*base, *[f for _, f in trial]) is None:
            core = trial
    return sorted(i for i, _ in core)


IN, BE = M["inputs"], M["behavior"]
DC = M.get("domain_constraints", [])
SC = M.get("obligations", []) + M.get("assumptions", [])
PV = M.get("permitted_variations", [])
if any(p["scope"]["kind"] != "fields" for p in PV):
    raise NotImplementedError("permitted_variation scope")
X, B, B2 = mk(IN, "x"), mk(BE, "b"), mk(BE, "b_alt")
TX, TB, TB2 = typed(IN, X), typed(BE, B), typed(BE, B2)


def cons(cs, x, b):
    return [(c["id"], ev(c["expr"], x, b)) for c in cs]


def fs(cs, x, b):
    return [f for _, f in cons(cs, x, b)]


def holds(cs, x, b):
    return all(ev(c["expr"], x, b) for c in cs)


def all_of(decls):
    return [dict(zip(decls, v)) for v in itertools.product(*map(values, decls.values()))]


def uncovered():
    """For each variation, the behavior fields outside its scope."""
    return [[k for k in BE if k not in p["scope"]["fields"]] for p in PV]


def witness(kind, **kw):
    return {"schema_version": "underspec.witness/v1", "witness_id": "w1",
            "model_ast_digest": "sha256:0830f1da438c4cd92da512207946b86f57e3e555daf4959463902cba0427aac2",
            "reading_pin": {}, "kind": kind, "expected_verdict": kind, **kw}


def run():
    kinds, core, wits = [], [], []
    D, S, S2 = fs(DC, X, B), fs(SC, X, B), fs(SC, X, B2)
    if solve(TX, *D) is None:
        return "unsat", "skipped", ["inconsistent"], mus([TX], cons(DC, X, B)), []
    if solve(TX, TB, *D, *S) is None:
        return "unsat", "hole_found", ["inconsistent"], mus([TX, TB], cons(DC + SC, X, B)), []

    # Totality: expand "forall b" over the finite behavior domain.
    no_b = [Not(And([BoolVal(True)] + fs(SC, X, b))) for b in all_of(BE)]
    m = solve(TX, *D, *no_b)
    totality = "total"
    if m is not None:
        totality, x = "hole_found", concrete(m, X)
        assert holds(DC, x, {}) and not any(holds(SC, x, b) for b in all_of(BE))
        kinds.append("totality_hole")
        core = mus([TB], cons(SC, x, B))
        wits.append(witness("totality_hole", input=x))

    # Divergence under the identity observer; every variation must fail to cover it.
    differs = Or([B[k] != B2[k] for k in BE])
    outside = [Or([B[k] != B2[k] for k in ks]) for ks in uncovered()]
    base = [TX, TB, TB2, *D, *S, *S2, differs]
    print("raw divergence (before permitted variations):", solve(*base))
    m = solve(*base, *outside)
    if m is not None:
        x, b, b2 = concrete(m, X), concrete(m, B), concrete(m, B2)
        assert holds(DC, x, b) and holds(SC, x, b) and holds(SC, x, b2) and b != b2
        assert all(any(b[k] != b2[k] for k in ks) for ks in uncovered())
        kinds.append("divergence")
        w = witness("divergence", input=x, behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])
        w["witness_id"] = f"w{len(wits) + 1}"
        wits.append(w)

    # Independent brute-force cross-check of both verdicts.
    xs = [x for x in all_of(IN) if holds(DC, x, {})]
    ok = {i: [b for b in all_of(BE) if holds(SC, x, b)] for i, x in enumerate(xs)}
    assert (totality == "total") == all(ok.values())
    assert ("divergence" in kinds) == any(
        b != c and all(any(b[k] != c[k] for k in ks) for ks in uncovered())
        for bs in ok.values() for b in bs for c in bs)
    return "sat", totality, kinds, core, wits


try:
    consistency, totality, kinds, core, wits = run()
except Unknown as e:
    raise SystemExit(json.dump({"status": "incomplete", "exit_code": 20, "consistency": None,
                                "totality": "skipped", "finding_kinds": [],
                                "full_spec_clean_eligible": False, "mus_ids": [],
                                "checked_witnesses": [], "revision_exit_code": None},
                               open("result.json", "w")))

status = "findings" if kinds else "clean"
lossy = any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
result = {"status": status, "exit_code": 10 if kinds else 0,
          "consistency": consistency, "totality": totality, "finding_kinds": kinds,
          "full_spec_clean_eligible": status == "clean" and not lossy,
          "mus_ids": core, "checked_witnesses": wits, "revision_exit_code": None}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
