"""Check model.json with Z3. Supports int inputs/behavior and arithmetic/comparison expressions."""
import json
from itertools import product
from types import SimpleNamespace as NS
from z3 import And, Int, Not, Or, Solver, sat, unknown, unsat

DIGEST = "sha256:56070641363368b3959518e9e4bccf81d845ca5d489e2f6f660ffb8dc69c8a3f"
M = json.load(open("model.json"))
for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(key)
DOM = M.get("domain_constraints", [])
OBL = M["obligations"] + M.get("assumptions", [])


class Unknown(Exception):
    pass


def values(spec):
    assert spec["type"] == "int", spec
    return spec.get("values") or list(range(spec["min"], spec["max"] + 1))


def div(a, n):
    if isinstance(a, int) and isinstance(n, int):
        return (a - a % abs(n)) // n
    return a / n  # Z3 Int division is Euclidean


def mod(a, n):
    return a % abs(n) if isinstance(a, int) and isinstance(n, int) else a % n


def ev(c, x, b):
    return eval(c["expr"], {"__builtins__": {}}, {"x": NS(**x), "b": NS(**b), "div": div, "mod": mod})


def check(*cs):
    s = Solver()
    s.add(*cs)
    r = s.check()
    if r == unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == sat else None


def mus(items, bg):
    """Deletion-based minimisation; items maps id -> formula."""
    core = dict(items)
    assert check(*bg, *core.values()) is None
    for i in list(core):
        rest = [f for k, f in core.items() if k != i]
        if check(*bg, *rest) is None:
            del core[i]
    return sorted(core)


def mk(section, prefix):
    return {n: Int(prefix + n) for n in M[section]}


def bounds(section, vs):
    return [Or([vs[n] == v for v in values(s)]) for n, s in M[section].items()]


def concrete(m, vs):
    return {n: m.eval(v, model_completion=True).as_long() for n, v in vs.items()}


def admissible(x, b=None):
    ok = all(x[n] in values(s) for n, s in M["inputs"].items()) and all(ev(c, x, {}) for c in DOM)
    if b is not None:
        ok = ok and all(b[n] in values(s) for n, s in M["behavior"].items()) and all(ev(c, x, b) for c in OBL)
    return ok


def all_b():
    names = list(M["behavior"])
    for t in product(*(values(M["behavior"][n]) for n in names)):
        yield dict(zip(names, t))


X, B, B2 = mk("inputs", "x."), mk("behavior", "b."), mk("behavior", "b2.")
XT, BT, BT2 = bounds("inputs", X), bounds("behavior", B), bounds("behavior", B2)
D = {c["id"]: ev(c, X, {}) for c in DOM}
S = {c["id"]: ev(c, X, B) for c in OBL}
S2 = [ev(c, X, B2) for c in OBL]

eligible = (all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                for c in M["clauses"] + M.get("coverage", {}).get("clauses", [])
                if isinstance(c, dict)))
kinds, core, wits = [], [], []
consistency, totality, incomplete = "sat", "total", False


def witness(kind, **kw):
    wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                 "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                 "expected_verdict": kind, **kw})


try:
    if check(*XT, *D.values()) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        core = mus(D, XT)
    elif check(*XT, *BT, *D.values(), *S.values()) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        core = mus({**D, **S}, XT + BT)
    else:
        # Expand forall b over its finite domain: quantifier-free and exact.
        m = check(*XT, *D.values(), *[Not(And([ev(c, X, b) for c in OBL])) for b in all_b()])
        if m is not None:
            x = concrete(m, X)
            assert admissible(x) and not any(admissible(x, b) for b in all_b())
            totality = "hole_found"
            kinds.append("totality_hole")
            witness("totality_hole", input=x)
            core = mus(S, BT + [X[n] == v for n, v in x.items()])
        m = check(*XT, *BT, *BT2, *D.values(), *S.values(), *S2, Or([B[n] != B2[n] for n in B]))
        if m is not None:
            x, b, b2 = concrete(m, X), concrete(m, B), concrete(m, B2)
            assert admissible(x, b) and admissible(x, b2) and b != b2
            kinds.append("divergence")
            witness("divergence", input=x, behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])
except Unknown:
    incomplete = True

status, code = ("incomplete", 20) if incomplete else ("findings", 10) if kinds else ("clean", 0)
result = {"status": status, "exit_code": code, "consistency": consistency, "totality": totality,
          "finding_kinds": kinds, "full_spec_clean_eligible": eligible and status == "clean",
          "mus_ids": core, "checked_witnesses": wits, "revision_exit_code": None}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
