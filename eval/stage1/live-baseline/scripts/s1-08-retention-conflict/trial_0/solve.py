"""Check model.json with Z3 (finite bool/enum models; unsupported constructs raise)."""
import ast
import itertools
import json

import z3

DIGEST = "sha256:70c0413130f6990cae814d1cc066355c32f97c4dd1783c93c7fcf8968b3a46be"


class Unknown(Exception):
    pass


M = json.load(open("model.json"))
for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(f"model section not supported: {key}")


def domain(t):
    if t["type"] == "bool":
        return [False, True]
    if t["type"] == "enum":
        return t["values"]
    raise NotImplementedError(f"type {t['type']}")


def make_vars(prefix, decls):
    return {n: z3.Bool(f"{prefix}.{n}") if t["type"] == "bool" else z3.String(f"{prefix}.{n}")
            for n, t in decls.items()}


def bounds(vs, decls):
    return [z3.Or([vs[n] == lit(v) for v in domain(t)]) for n, t in decls.items()]


def lit(v):
    return z3.BoolVal(v) if isinstance(v, bool) else z3.StringVal(v)


def evaluate(src, x, b, ops):
    """Evaluate an expression with either Z3 or plain Python operators."""
    def go(n):
        if isinstance(n, ast.BoolOp):
            return ops["and" if isinstance(n.op, ast.And) else "or"]([go(v) for v in n.values])
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return ops["not"](go(n.operand))
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.Eq, ast.NotEq)):
            l, r = go(n.left), go(n.comparators[0])
            return l == r if isinstance(n.ops[0], ast.Eq) else l != r
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in "xb":
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.Constant) and isinstance(n.value, (bool, str)):
            return ops["lit"](n.value)
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(src, mode="eval").body)


Z3_OPS = {"and": z3.And, "or": z3.Or, "not": z3.Not, "lit": lit}
PY_OPS = {"and": all, "or": any, "not": lambda v: not v, "lit": lambda v: v}

X, B, B2 = make_vars("x", M["inputs"]), make_vars("b", M["behavior"]), make_vars("b_alt", M["behavior"])
TYPES = bounds(X, M["inputs"]) + bounds(B, M["behavior"])
D = {c["id"]: c["expr"] for c in M.get("domain_constraints", [])}
S = {c["id"]: c["expr"] for c in M["obligations"] + M.get("assumptions", [])}
ALL = {**D, **S}
assert len(ALL) == len(D) + len(S), "duplicate constraint ids"


def enc(ids, b=B):
    return [evaluate(ALL[i], X, b, Z3_OPS) for i in ids]


def solve(cs):
    s = z3.Solver()
    s.add(cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def value(m, vs):
    out = {}
    for n, v in vs.items():
        e = m.eval(v, model_completion=True)
        out[n] = z3.is_true(e) if z3.is_bool(e) else e.as_string()
    return out


def assignments(decls):
    return [dict(zip(decls, vs)) for vs in itertools.product(*(domain(t) for t in decls.values()))]


def holds(ids, x, b):
    return all(evaluate(ALL[i], x, b, PY_OPS) for i in ids)


def brute_sat(ids, xs):
    return any(holds(ids, x, b) for x in xs for b in assignments(M["behavior"]))


def mus(ids, base, xs):
    core = sorted(ids)
    for i in list(core):
        rest = [j for j in core if j != i]
        if solve(base + enc(rest)) is None:
            core = rest
    # Independent check: the core is UNSAT and every single deletion is SAT.
    assert not brute_sat(core, xs)
    assert all(brute_sat([j for j in core if j != i], xs) for i in core)
    return core


def witness(n, kind, **fields):
    return {"schema_version": "underspec.witness/v1", "witness_id": f"w{n}", "kind": kind,
            "expected_verdict": kind, "model_ast_digest": DIGEST, "reading_pin": {}, **fields}


def check(res):
    kinds, wits = res["finding_kinds"], res["checked_witnesses"]
    xs, bs = assignments(M["inputs"]), assignments(M["behavior"])
    if solve(TYPES + enc(D)) is None:
        res.update(consistency="unsat", totality="skipped", mus_ids=mus(D, TYPES, xs))
        kinds.append("inconsistent")
        return
    if solve(TYPES + enc(ALL)) is None:
        res.update(consistency="unsat", totality="hole_found", mus_ids=mus(ALL, TYPES, xs))
        kinds.append("inconsistent")
        return
    res.update(consistency="sat", totality="total")

    for x in xs:
        fixed = TYPES + [X[n] == lit(v) for n, v in x.items()]
        if solve(fixed + enc(D)) is not None and solve(fixed + enc(S)) is None:
            assert holds(D, x, {}) and not any(holds(S, x, b) for b in bs)
            res.update(totality="hole_found", mus_ids=mus(S, fixed, [x]))
            kinds.append("totality_hole")
            wits.append(witness(len(wits) + 1, "totality_hole", input=x))
            break

    m = solve(TYPES + bounds(B2, M["behavior"]) + enc(ALL) + enc(S, B2)
              + [z3.Or([B[n] != B2[n] for n in B])])
    if m is not None:
        x, b, b2 = value(m, X), value(m, B), value(m, B2)
        assert holds(ALL, x, b) and holds(ALL, x, b2) and b != b2
        kinds.append("divergence")
        wits.append(witness(len(wits) + 1, "divergence", input=x, behavior=b, behavior_alt=b2,
                            observer_id="default_identity", observer_values=[b, b2]))


result = {"status": "incomplete", "exit_code": 20, "consistency": "unsat", "totality": "skipped",
          "finding_kinds": [], "full_spec_clean_eligible": False, "mus_ids": [],
          "checked_witnesses": [], "revision_exit_code": None}
try:
    check(result)
    found = bool(result["finding_kinds"])
    result["status"], result["exit_code"] = ("findings", 10) if found else ("clean", 0)
except Unknown as e:
    print("solver returned unknown:", e)

abstracted = any(c.get("status") in ("unmodeled_unsupported", "abstracted")
                 for c in M["clauses"] + M.get("coverage", []))
result["full_spec_clean_eligible"] = result["status"] == "clean" and not abstracted

with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
