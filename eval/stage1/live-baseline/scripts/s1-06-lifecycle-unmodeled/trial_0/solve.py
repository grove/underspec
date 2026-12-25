"""Verify model.json with Z3. Handles bool variables and boolean/equality
expressions; any other model construct raises instead of being ignored."""
import ast
import itertools
import json
import operator

import z3

DIGEST = "sha256:2990eac541909ab8a0ef8911be514368da3562a1205ba7ca39d7db1de266120e"
KNOWN_KEYS = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
              "domain_constraints", "obligations", "assumptions", "coverage"}

with open("model.json") as f:
    model = json.load(f)
extra = {k for k, v in model.items() if k not in KNOWN_KEYS and v}
if extra:
    raise NotImplementedError(f"unsupported model sections: {extra}")
for v in [*model["inputs"].values(), *model["behavior"].values()]:
    if v["type"] != "bool":
        raise NotImplementedError(f"unsupported type: {v}")


def evaluate(expr, x, b, sym):
    """Evaluate an expression over Z3 terms (sym) or concrete Python bools."""
    def go(n):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.Name) and n.id in ("true", "false"):
            return z3.BoolVal(n.id == "true") if sym else n.id == "true"
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            op = {ast.Eq: operator.eq, ast.NotEq: operator.ne}[type(n.ops[0])]
            return op(go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.BoolOp):
            vals = [go(v) for v in n.values]
            if isinstance(n.op, ast.And):
                return z3.And(vals) if sym else all(vals)
            return z3.Or(vals) if sym else any(vals)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return z3.Not(go(n.operand)) if sym else not go(n.operand)
        raise NotImplementedError(f"unsupported expression: {expr}")
    return go(ast.parse(expr, mode="eval").body)


domain = model.get("domain_constraints", [])
rules = model["obligations"] + model.get("assumptions", [])


def conj(cs, x, b):
    return z3.And([evaluate(c["expr"], x, b, True) for c in cs])


def holds(cs, x, b):
    return all(evaluate(c["expr"], x, b, False) for c in cs)


def assignments(decls):
    return [dict(zip(decls, vals))
            for vals in itertools.product([False, True], repeat=len(decls))]


class Unknown(Exception):
    pass


def solve(*fs):
    s = z3.Solver()
    s.add(*fs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def concrete(m, vs):
    return {k: z3.is_true(m.eval(v, model_completion=True)) for k, v in vs.items()}


def mus(cs, *fixed):
    core = list(cs)
    for c in cs:
        trial = [d for d in core if d is not c]
        if solve(conj(trial, X, B), *fixed) is None:
            core = trial
    return sorted(c["id"] for c in core)


X = {k: z3.Bool(f"x.{k}") for k in model["inputs"]}
B = {k: z3.Bool(f"b.{k}") for k in model["behavior"]}
B2 = {k: z3.Bool(f"b_alt.{k}") for k in model["behavior"]}
ALL_X, ALL_B = assignments(X), assignments(B)

consistency, totality = "sat", "skipped"
kinds, core, witnesses = [], [], []


def witness(kind, **fields):
    witnesses.append({"schema_version": "underspec.witness/v1",
                      "witness_id": f"w{len(witnesses) + 1}",
                      "model_ast_digest": DIGEST, "reading_pin": {},
                      "kind": kind, "expected_verdict": kind, **fields})
    kinds.append(kind)


unknown = False
try:
    D, S = conj(domain, X, B), conj(rules, X, B)
    if solve(D) is None:
        consistency, core = "unsat", mus(domain)
        kinds.append("inconsistent")
    elif solve(D, S) is None:
        consistency, totality, core = "unsat", "hole_found", mus(domain + rules)
        kinds.append("inconsistent")
    else:
        # Expand the finite behavior domain, so the query is quantifier-free.
        no_b = [z3.Not(conj(rules, X, {k: z3.BoolVal(v) for k, v in b.items()}))
                for b in ALL_B]
        m = solve(D, *no_b)
        totality = "total" if m is None else "hole_found"
        if m is not None:
            x = concrete(m, X)
            core = mus(rules, *[X[k] == v for k, v in x.items()])
            witness("totality_hole", input=x)

        m = solve(D, S, conj(rules, X, B2), z3.Or([B[k] != B2[k] for k in B]))
        if m is not None:
            b, b2 = concrete(m, B), concrete(m, B2)
            witness("divergence", input=concrete(m, X), behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])
except Unknown:
    unknown = True


def check(cond, msg):
    if not cond:
        raise RuntimeError(f"verification failed: {msg}")


# Replay witnesses concretely, independent of Z3.
for w in witnesses:
    x = w["input"]
    check(holds(domain, x, {}), "witness input not admissible")
    if w["kind"] == "totality_hole":
        check(not any(holds(rules, x, b) for b in ALL_B), "not a hole")
    else:
        check(holds(rules, x, w["behavior"]) and holds(rules, x, w["behavior_alt"])
              and w["behavior"] != w["behavior_alt"], "not a divergence")

# Cross-check the verdicts, including negative ones, by exhaustive enumeration.
if not unknown:
    counts = [sum(holds(rules, x, b) for b in ALL_B)
              for x in ALL_X if holds(domain, x, {})]
    check((consistency == "sat") == any(counts), "consistency")
    if consistency == "sat":
        check((totality == "total") == all(counts), "totality")
        check(("divergence" in kinds) == any(c > 1 for c in counts), "divergence")

status, code = (("incomplete", 20) if unknown else
                ("findings", 10) if kinds else ("clean", 0))
eligible = status == "clean" and not any(
    c["status"] in ("unmodeled_unsupported", "abstracted")
    for c in model.get("coverage", []))

result = {"status": status, "exit_code": code, "consistency": consistency,
          "totality": totality, "finding_kinds": kinds,
          "full_spec_clean_eligible": eligible, "mus_ids": core,
          "checked_witnesses": witnesses, "revision_exit_code": None}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
