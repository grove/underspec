"""Check model.json with Z3; write result.json. Fails loudly on unsupported model features."""
import itertools
import json
import re

import z3

DIGEST = "sha256:881b13011358f348e49b34c6c4f557511dd89d35c2fdd94bdbe892d403ccc6d9"
model = json.load(open("model.json"))
for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    if model.get(key):
        raise NotImplementedError(f"model section {key!r} is not supported")

# --- Expression parsing: loosest to tightest iff, implies, or, and, not, ==/!= ---
TOKEN = re.compile(r'\s*("[^"]*"|==|!=|[()]|[A-Za-z_][\w.]*)')


def tokenize(text):
    text, pos, out = text.strip(), 0, []
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise SyntaxError(f"bad token at {text[pos:]!r}")
        out.append(m.group(1))
        pos = m.end()
    return out


def parse(text):
    toks = tokenize(text)

    def peek():
        return toks[0] if toks else None

    def left(op, sub):
        def rule():
            node = sub()
            while peek() == op:
                toks.pop(0)
                node = (op, node, sub())
            return node
        return rule

    def atom():
        t = toks.pop(0)
        if t == "(":
            node = iff()
            if toks.pop(0) != ")":
                raise SyntaxError("expected )")
            return node
        if t[0] == '"':
            return ("lit", t[1:-1])
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t[:2] in ("x.", "b."):
            return ("var", t)
        raise SyntaxError(f"unsupported token {t!r}")

    def comparison():
        node = atom()
        if peek() in ("==", "!="):
            node = (toks.pop(0), node, atom())
        return node

    def negation():
        if peek() == "not":
            toks.pop(0)
            return ("not", negation())
        return comparison()

    disj = left("or", left("and", negation))

    def implication():
        node = disj()
        if peek() == "implies":
            toks.pop(0)
            return ("implies", node, implication())
        return node

    iff = left("iff", implication)
    tree = iff()
    if toks:
        raise SyntaxError(f"trailing tokens {toks}")
    return tree


# --- Two interpretations: Z3 terms, and plain Python for independent checking ---
Z3_OPS = {"and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies,
          "iff": lambda a, c: a == c, "==": lambda a, c: a == c, "!=": lambda a, c: a != c}
PY_OPS = {"and": lambda a, c: a and c, "or": lambda a, c: a or c, "not": lambda a: not a,
          "implies": lambda a, c: not a or c, "iff": lambda a, c: a == c,
          "==": lambda a, c: a == c, "!=": lambda a, c: a != c}


def z3_lit(v):
    return z3.BoolVal(v) if isinstance(v, bool) else z3.StringVal(v)


def interpret(node, env, ops, lit):
    if node[0] == "lit":
        return lit(node[1])
    if node[0] == "var":
        return env[node[1]]
    return ops[node[0]](*(interpret(n, env, ops, lit) for n in node[1:]))


def values(d):
    if d["type"] == "bool":
        return [False, True]
    if d["type"] == "enum":
        return d["values"]
    raise NotImplementedError(d["type"])


def declare(decls, prefix, suffix=""):
    env = {}
    for n, d in decls.items():
        name = f"{prefix}.{n}"
        env[name] = (z3.Bool if d["type"] == "bool" else z3.String)(name + suffix)
    return env


def typed(decls, env, prefix):
    return [z3.Or([env[f"{prefix}.{n}"] == z3_lit(v) for v in values(d)]) for n, d in decls.items()]


def assignments(decls):
    return [dict(zip(decls, vs)) for vs in itertools.product(*(values(d) for d in decls.values()))]


def prefixed(prefix, vals, conv=lambda v: v):
    return {f"{prefix}.{n}": conv(v) for n, v in vals.items()}


X, B = model["inputs"], model["behavior"]
dom = {c["id"]: parse(c["expr"]) for c in model.get("domain_constraints", [])}
obl = {c["id"]: parse(c["expr"]) for c in model.get("obligations", []) + model.get("assumptions", [])}
xs, b1, b2 = declare(X, "x"), declare(B, "b"), declare(B, "b", "_alt")
tx, tb, tb2 = typed(X, xs, "x"), typed(B, b1, "b"), typed(B, b2, "b")


def enc(trees, env):
    return [interpret(t, env, Z3_OPS, z3_lit) for t in trees.values()]


def holds(trees, x, b=None):
    env = {**prefixed("x", x), **prefixed("b", b or {})}
    return all(interpret(t, env, PY_OPS, lambda v: v) for t in trees.values())


class Unknown(Exception):
    pass


def solve(*constraints):
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def extract(m, decls, env, prefix):
    out = {}
    for n, d in decls.items():
        v = m.eval(env[f"{prefix}.{n}"], model_completion=True)
        out[n] = z3.is_true(v) if d["type"] == "bool" else v.as_string()
    return out


def minimize(trees, fixed):
    env, core = {**xs, **b1}, dict(trees)
    for cid in list(trees):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(*fixed, *enc(trial, env)) is None:
            core = trial
    return sorted(core)


def witness(kind, wid, **fields):
    return {"schema_version": "underspec.witness/v1", "witness_id": wid, "kind": kind,
            "expected_verdict": kind, "model_ast_digest": DIGEST, "reading_pin": {}, **fields}


def analyse():
    D, S = enc(dom, xs), enc(obl, {**xs, **b1})
    if solve(*tx, *D) is None:
        return "unsat", "skipped", ["inconsistent"], minimize(dom, tx), []
    if solve(*tx, *tb, *D, *S) is None:
        return "unsat", "hole_found", ["inconsistent"], minimize({**dom, **obl}, tx + tb), []

    kinds, mus, wits, totality = [], [], [], "total"
    # The forall over b is expanded over its finite domain.
    no_b = [z3.Not(z3.And(enc(obl, {**xs, **prefixed("b", b, z3_lit)}))) for b in assignments(B)]
    m = solve(*tx, *D, *no_b)
    if m is not None:
        totality = "hole_found"
        kinds.append("totality_hole")
        x = extract(m, X, xs, "x")
        mus = minimize(obl, tb + [xs[k] == v for k, v in prefixed("x", x, z3_lit).items()])
        wits.append(witness("totality_hole", f"w{len(wits) + 1}", input=x))

    m = solve(*tx, *tb, *tb2, *D, *S, *enc(obl, {**xs, **b2}), z3.Or([b1[k] != b2[k] for k in b1]))
    if m is not None:
        kinds.append("divergence")
        b, alt = extract(m, B, b1, "b"), extract(m, B, b2, "b")
        wits.append(witness("divergence", f"w{len(wits) + 1}", input=extract(m, X, xs, "x"),
                            behavior=b, behavior_alt=alt, observer_id="default_identity",
                            observer_values=[b, alt]))
    return "sat", totality, kinds, mus, wits


def verify(consistency, totality, kinds, mus, wits):
    """Recheck verdicts by brute force and each witness by concrete evaluation, without Z3."""
    admissible = [x for x in assignments(X) if holds(dom, x)]
    counts = [sum(holds(obl, x, b) for b in assignments(B)) for x in admissible]
    assert (consistency == "sat") == any(counts)
    if consistency == "sat":
        assert (totality == "hole_found") == (0 in counts)
        assert ("divergence" in kinds) == any(c > 1 for c in counts)
    for w in wits:
        x = w["input"]
        assert x in admissible
        if w["kind"] == "divergence":
            b, alt = w["behavior"], w["behavior_alt"]
            assert b in assignments(B) and alt in assignments(B)
            assert holds(obl, x, b) and holds(obl, x, alt) and b != alt
            assert w["observer_values"] == [b, alt]
        else:
            assert not any(holds(obl, x, b) for b in assignments(B))
            core = {k: obl[k] for k in mus}
            assert not any(holds(core, x, b) for b in assignments(B))
            for k in mus:
                rest = {j: t for j, t in core.items() if j != k}
                assert any(holds(rest, x, b) for b in assignments(B))
    print(f"verified: {len(admissible)} inputs, {counts.count(0)} holes, "
          f"{sum(c > 1 for c in counts)} divergent")


try:
    consistency, totality, kinds, mus, wits = analyse()
    verify(consistency, totality, kinds, mus, wits)
    status = "findings" if kinds else "clean"
except Unknown as e:
    print("solver returned unknown:", e)
    status, consistency, totality, kinds, mus, wits = "incomplete", "unknown", "skipped", [], [], []

coverage = model.get("coverage", [])
covered = coverage if isinstance(coverage, list) else list(coverage.values())
bad = {"unmodeled_unsupported", "abstracted"}
gaps = any((c.get("status") if isinstance(c, dict) else c) in bad for c in covered + model["clauses"])

result = {
    "status": status,
    "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean" and not gaps,
    "mus_ids": mus,
    "checked_witnesses": wits,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
