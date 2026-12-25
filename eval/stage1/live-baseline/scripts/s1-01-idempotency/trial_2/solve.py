"""Check model.json / revision.json with Z3; verify witnesses with a separate concrete evaluator."""
import itertools
import json
import re

import z3

DIGEST = "sha256:0b51c32c0d53cc01763da610e814db7d20d40110b29af6876096c5e91292a0ab"
UNSUPPORTED_SECTIONS = ("observers", "permitted_variations", "competing_readings", "consumer_assumptions")
TOKEN = re.compile(r'\s*(?:("[^"]*")|(\d+)|([A-Za-z_]\w*(?:\.\w+)?)|(==|!=|<=|>=|[<>()+\-*]))')
KEYWORDS = {"and", "or", "not", "implies", "iff", "true", "false"}


class Unknown(Exception):
    pass


# --- Parser: scalar fragment of the expression language; anything else raises ---
def parse(src):
    toks, pos = [], 0
    src = src.rstrip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise SyntaxError(f"bad token at {pos}: {src!r}")
        toks.append((m.lastindex, m.group(m.lastindex)))
        pos = m.end()
    i = 0

    def peek():
        return toks[i][1] if i < len(toks) else None

    def take(expected=None):
        nonlocal i
        if i >= len(toks) or (expected and toks[i][1] != expected):
            raise SyntaxError(f"expected {expected}, got {peek()} in {src!r}")
        i += 1
        return toks[i - 1]

    def left(ops, sub):
        def rule():
            node = sub()
            while peek() in ops:
                op = take()[1]
                node = (op, node, sub())
            return node
        return rule

    def atom():
        kind, t = take()
        if t == "(":
            node = iff()
            take(")")
            return node
        if t == "-":
            return ("-", ("lit", 0), atom())
        if kind == 1:
            return ("lit", t[1:-1])
        if kind == 2:
            return ("lit", int(t))
        if t in ("true", "false"):
            return ("lit", t == "true")
        if kind == 3 and t not in KEYWORDS and t[:2] in ("x.", "b."):
            return ("var", t)
        raise SyntaxError(f"unsupported construct {t!r} in {src!r}")

    add = left(("+", "-"), left(("*",), atom))

    def cmp():
        node = add()
        if peek() in ("==", "!=", "<", "<=", ">", ">="):
            op = take()[1]
            node = (op, node, add())
        return node

    def neg():
        if peek() == "not":
            take()
            return ("not", neg())
        return cmp()

    disj = left(("or",), left(("and",), neg))

    def imp():
        node = disj()
        if peek() == "implies":
            take()
            return ("implies", node, imp())
        return node

    iff = left(("iff",), imp)
    tree = iff()
    if i != len(toks):
        raise SyntaxError(f"trailing input {peek()!r} in {src!r}")
    return tree


ARITH = {
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b,
}
CONCRETE = {**ARITH, "not": lambda a: not a, "and": lambda a, b: a and b,
            "or": lambda a, b: a or b, "implies": lambda a, b: (not a) or b,
            "iff": lambda a, b: a == b}
SYMBOLIC = {**ARITH, "not": z3.Not, "and": z3.And, "or": z3.Or,
            "implies": z3.Implies, "iff": lambda a, b: a == b}


def fold(node, env, ops, lit):
    if node[0] == "lit":
        return lit(node[1])
    if node[0] == "var":
        return env[node[1]]
    return ops[node[0]](*(fold(n, env, ops, lit) for n in node[1:]))


def z3_lit(v):
    if isinstance(v, bool):
        return z3.BoolVal(v)
    return z3.IntVal(v) if isinstance(v, int) else z3.StringVal(v)


def values(t):
    if t["type"] == "bool":
        return [False, True]
    if "values" in t:
        return t["values"]
    if t["type"] == "int":
        return list(range(t["min"], t["max"] + 1))
    raise NotImplementedError(f"type {t}")


def declare(prefix, decls, suffix=""):
    sort = {"bool": z3.Bool, "int": z3.Int, "enum": z3.String}
    env = {f"{prefix}.{n}": sort[t["type"]](f"{prefix}.{n}{suffix}") for n, t in decls.items()}
    dom = z3.And([z3.Or([env[f"{prefix}.{n}"] == z3_lit(v) for v in values(t)])
                  for n, t in decls.items()])
    return env, dom


def assignments(prefix, decls):
    for combo in itertools.product(*(values(t) for t in decls.values())):
        yield {f"{prefix}.{n}": v for n, v in zip(decls, combo)}


def solve(*constraints):
    """Return a model, or None if unsat; never conflate unknown with unsat."""
    s = z3.Solver()
    s.set("timeout", 60000)
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def extract(m, env):
    out = {}
    for name, var in env.items():
        v = m.eval(var, model_completion=True)
        out[name] = (z3.is_true(v) if z3.is_bool(v) else
                     v.as_long() if z3.is_int(v) else v.as_string())
    return out


def strip(env):
    return {k.split(".", 1)[1]: v for k, v in env.items()}


def minimize(ids, formula, background):
    """Deletion-based MUS, with unsatisfiability and minimality re-checked."""
    def unsat(core):
        return solve(*background, *(formula[c] for c in core)) is None
    core = list(ids)
    assert unsat(core)
    for c in ids:
        trial = [k for k in core if k != c]
        if unsat(trial):
            core = trial
    assert unsat(core) and all(not unsat([k for k in core if k != c]) for c in core)
    return sorted(core)


def analyze(model):
    present = [s for s in UNSUPPORTED_SECTIONS if model.get(s)]
    if present:
        raise NotImplementedError(f"model sections not supported: {present}")

    dom_c = {c["id"]: parse(c["expr"]) for c in model.get("domain_constraints", [])}
    obl_c = {c["id"]: parse(c["expr"])
             for c in model["obligations"] + model.get("assumptions", [])}
    X, xdom = declare("x", model["inputs"])
    B, bdom = declare("b", model["behavior"])
    B2, b2dom = declare("b", model["behavior"], "_alt")

    def sym(tree, b):
        return fold(tree, {**X, **b}, SYMBOLIC, z3_lit)

    def holds(trees, env):
        return all(fold(t, env, CONCRETE, lambda v: v) for t in trees.values())

    D = [xdom, *(sym(t, {}) for t in dom_c.values())]
    formula = {k: sym(t, B) for k, t in {**dom_c, **obl_c}.items()}
    S = [formula[k] for k in obl_c]
    S2 = [sym(t, B2) for t in obl_c.values()]

    res = {"consistency": "sat", "totality": "total", "kinds": [], "mus": [], "witnesses": []}

    def witness(kind, **fields):
        res["kinds"].append(kind)
        res["witnesses"].append({
            "schema_version": "underspec.witness/v1",
            "witness_id": f"w{len(res['witnesses']) + 1}",
            "model_ast_digest": DIGEST, "reading_pin": {},
            "kind": kind, "expected_verdict": kind, **fields})

    # Exhaustive concrete enumeration, used only to cross-check the Z3 verdicts.
    table = {}
    for x in assignments("x", model["inputs"]):
        if holds(dom_c, x):
            table[json.dumps(strip(x), sort_keys=True)] = [
                strip(b) for b in assignments("b", model["behavior"]) if holds(obl_c, {**x, **b})]

    if solve(*D) is None:
        assert not table
        res.update(consistency="unsat", totality="skipped", kinds=["inconsistent"],
                   mus=minimize(dom_c, formula, [xdom]))
        return res
    if solve(*D, bdom, *S) is None:
        assert table and not any(table.values())
        res.update(consistency="unsat", totality="hole_found", kinds=["inconsistent"],
                   mus=minimize(formula, formula, [xdom, bdom]))
        return res
    assert any(table.values())

    # Totality: expand "forall b" over the finite behavior domain (quantifier-free).
    no_b = [z3.Not(z3.And([sym(t, {k: z3_lit(v) for k, v in b.items()}) for t in obl_c.values()]))
            for b in assignments("b", model["behavior"])]
    m = solve(*D, *no_b)
    assert (m is not None) == any(not bs for bs in table.values())
    if m is not None:
        x = extract(m, X)
        assert table[json.dumps(strip(x), sort_keys=True)] == []
        res["totality"] = "hole_found"
        res["mus"] = minimize(obl_c, formula, [bdom, *(X[k] == z3_lit(v) for k, v in x.items())])
        witness("totality_hole", input=strip(x))

    # Divergence under the implicit identity observer.
    m = solve(*D, bdom, b2dom, *S, *S2, z3.Or([B[k] != B2[k] for k in B]))
    assert (m is not None) == any(len(bs) > 1 for bs in table.values())
    if m is not None:
        x, b, b2 = extract(m, X), strip(extract(m, B)), strip(extract(m, B2))
        allowed = table[json.dumps(strip(x), sort_keys=True)]
        assert b in allowed and b2 in allowed and b != b2
        witness("divergence", input=strip(x), behavior=b, behavior_alt=b2,
                observer_id="default_identity", observer_values=[b, b2])
    return res


def coverage_eligible(model):
    cov = model.get("coverage") or {}
    clauses = model.get("clauses", []) + (cov.get("clauses", []) if isinstance(cov, dict) else [])
    return not any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in clauses)


def load(path):
    with open(path) as f:
        return json.load(f)


def main():
    model = load("model.json")
    try:
        r = analyze(model)
        status, code = ("findings", 10) if r["kinds"] else ("clean", 0)
    except Unknown:
        r = {"consistency": None, "totality": "skipped", "kinds": [], "mus": [], "witnesses": []}
        status, code = "incomplete", 20
    try:
        rev = analyze(load("revision.json"))
        rev_code = 10 if rev["kinds"] else 0
        print("revision:", json.dumps(rev))
    except Unknown:
        rev_code = 20

    result = {
        "status": status, "exit_code": code,
        "consistency": r["consistency"], "totality": r["totality"],
        "finding_kinds": r["kinds"],
        "full_spec_clean_eligible": status == "clean" and coverage_eligible(model),
        "mus_ids": r["mus"], "checked_witnesses": r["witnesses"],
        "revision_exit_code": rev_code,
    }
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
