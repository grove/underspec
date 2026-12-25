"""Z3 checks for model.json. Supports the constructs this model uses (bool
variables, ==/!=, and/or/not); anything else raises instead of being ignored."""
import ast
import json
import z3

DIGEST = "sha256:2990eac541909ab8a0ef8911be514368da3562a1205ba7ca39d7db1de266120e"
KNOWN = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
         "domain_constraints", "obligations", "assumptions", "coverage"}

with open("model.json") as f:
    M = json.load(f)
unsupported = {k for k in M if k not in KNOWN and M[k]}
if unsupported:
    raise NotImplementedError(f"unsupported model sections: {sorted(unsupported)}")


def declare(section, prefix):
    for name, spec in M[section].items():
        if spec["type"] != "bool":
            raise NotImplementedError(f"type {spec['type']}")
    return {n: z3.Bool(f"{prefix}.{n}") for n in M[section]}


X, B, B2 = declare("inputs", "x"), declare("behavior", "b"), declare("behavior", "b_alt")


def compile_expr(text, b):
    def go(n):
        if isinstance(n, ast.BoolOp):
            return (z3.And if isinstance(n.op, ast.And) else z3.Or)([go(v) for v in n.values])
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return z3.Not(go(n.operand))
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            l, r = go(n.left), go(n.comparators[0])
            if isinstance(n.ops[0], ast.Eq):
                return l == r
            if isinstance(n.ops[0], ast.NotEq):
                return l != r
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": X, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.Name) and n.id in ("true", "false"):
            return z3.BoolVal(n.id == "true")
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(text, mode="eval").body)


class Unknown(Exception):
    pass


def check(*cs):
    """Return a model, or None if UNSAT."""
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def named(items, b):
    return {c["id"]: compile_expr(c["expr"], b) for c in items}


def values(m, env):
    return {n: z3.is_true(m.eval(v, model_completion=True)) for n, v in env.items()}


def fix(env, vals):
    return [env[n] == z3.BoolVal(v) for n, v in vals.items()]


def mus(cons, background=()):
    core = dict(cons)
    for cid in sorted(cons):
        rest = {k: v for k, v in core.items() if k != cid}
        if check(*background, *rest.values()) is None:
            core = rest
    assert check(*background, *core.values()) is None
    return sorted(core)


D = named(M.get("domain_constraints", []), B)
RULES = M["obligations"] + M.get("assumptions", [])
S, S2 = named(RULES, B), named(RULES, B2)


def solve():
    kinds, core, wits = [], [], []

    def witness(kind, **kw):
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                     "expected_verdict": kind, **kw})

    if check(*D.values()) is None:
        return "unsat", "skipped", ["inconsistent"], mus(D), wits
    if check(*D.values(), *S.values()) is None:
        return "unsat", "hole_found", ["inconsistent"], mus({**D, **S}), wits

    totality = "total"
    m = check(*D.values(), z3.ForAll(list(B.values()), z3.Not(z3.And(list(S.values())))))
    if m is not None:
        x = values(m, X)
        assert check(*fix(X, x), *D.values()) is not None
        core = mus(S, fix(X, x))
        totality = "hole_found"
        kinds.append("totality_hole")
        witness("totality_hole", input=x)

    m = check(*D.values(), *S.values(), *S2.values(), z3.Or([B[n] != B2[n] for n in B]))
    if m is not None:
        x, b, b2 = values(m, X), values(m, B), values(m, B2)
        assert b != b2
        for v in (b, b2):
            assert check(*fix(X, x), *fix(B, v), *D.values(), *S.values()) is not None
        kinds.append("divergence")
        witness("divergence", input=x, behavior=b, behavior_alt=b2,
                observer_id="default_identity", observer_values=[b, b2])
    return "sat", totality, kinds, core, wits


try:
    consistency, totality, kinds, core, wits = solve()
    status = "findings" if kinds else "clean"
except Unknown:
    # Undecided: null verdicts rather than claiming a result that was not proved.
    consistency, totality, kinds, core, wits = None, None, [], [], []
    status = "incomplete"
gaps = [c for c in M.get("coverage", []) if c["status"] in ("unmodeled_unsupported", "abstracted")]
result = {
    "status": status,
    "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean" and not gaps,
    "mus_ids": core,
    "checked_witnesses": wits,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
