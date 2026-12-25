import itertools
import json
import re

import z3

DIGEST = "sha256:881b13011358f348e49b34c6c4f557511dd89d35c2fdd94bdbe892d403ccc6d9"
M = json.load(open("model.json"))
# Refuse model features this script does not implement rather than ignore them.
for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(key)


class Unknown(Exception):
    pass


# --- Parser for the fragment used by this model: booleans, enums, ==/!= ---
TOKEN = re.compile(r'\s*("[^"]*"|==|!=|[()]|[A-Za-z_][\w.]*)')
PRECEDENCE = [("iff",), ("implies",), ("or",), ("and",)]


def parse(src):
    src, toks, pos = src.strip(), [], 0
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise SyntaxError(f"unsupported syntax: {src[pos:]}")
        toks.append(m[1])
        pos = m.end()
    toks.append(None)
    i = 0

    def take(expected=None):
        nonlocal i
        t = toks[i]
        if t is None or (expected and t != expected):
            raise SyntaxError(f"unexpected {t} in {src}")
        i += 1
        return t

    def binary(level):
        if level == len(PRECEDENCE):
            return unary()
        left = binary(level + 1)
        while toks[i] in PRECEDENCE[level]:
            op = take()
            left = (op, left, binary(level if op == "implies" else level + 1))
        return left

    def unary():
        if toks[i] == "not":
            take()
            return ("not", unary())
        left = atom()
        if toks[i] in ("==", "!="):
            return (take(), left, atom())
        return left

    def atom():
        t = take()
        if t == "(":
            e = binary(0)
            take(")")
            return e
        if t.startswith('"'):
            return ("lit", t[1:-1])
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t.startswith(("x.", "b.")):
            return ("var", t)
        raise SyntaxError(f"unsupported token {t} in {src}")

    tree = binary(0)
    if toks[i] is not None:
        raise SyntaxError(f"trailing {toks[i]} in {src}")
    return tree


def z3_value(v):
    return z3.BoolVal(v) if isinstance(v, bool) else z3.StringVal(v)


def to_z3(t, env):
    if t[0] == "lit":
        return z3_value(t[1])
    if t[0] == "var":
        return env[t[1]]
    a = [to_z3(c, env) for c in t[1:]]
    return {"not": lambda: z3.Not(a[0]), "and": lambda: z3.And(*a),
            "or": lambda: z3.Or(*a), "implies": lambda: z3.Implies(*a),
            "iff": lambda: a[0] == a[1], "==": lambda: a[0] == a[1],
            "!=": lambda: a[0] != a[1]}[t[0]]()


def evaluate(t, env):
    if t[0] == "lit":
        return t[1]
    if t[0] == "var":
        return env[t[1]]
    a = [evaluate(c, env) for c in t[1:]]
    return {"not": lambda: not a[0], "and": lambda: a[0] and a[1],
            "or": lambda: a[0] or a[1], "implies": lambda: not a[0] or a[1],
            "iff": lambda: a[0] == a[1], "==": lambda: a[0] == a[1],
            "!=": lambda: a[0] != a[1]}[t[0]]()


def values(spec):
    if spec["type"] == "bool":
        return [False, True]
    if spec["type"] == "enum":
        return spec["values"]
    raise NotImplementedError(spec["type"])


def declare(specs, prefix, tag=""):
    return {f"{prefix}.{n}": (z3.Bool if s["type"] == "bool" else z3.String)(f"{prefix}{tag}.{n}")
            for n, s in specs.items()}


def in_domain(specs, prefix, env):
    return z3.And([z3.Or([env[f"{prefix}.{n}"] == z3_value(v) for v in values(s)])
                   for n, s in specs.items()])


def assignments(specs):
    return [dict(zip(specs, c)) for c in itertools.product(*(values(s) for s in specs.values()))]


def scoped(prefix, d):
    return {f"{prefix}.{k}": v for k, v in d.items()}


def solve(*constraints):
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def extract(model, specs, prefix, env):
    out = {}
    for n, s in specs.items():
        v = model.eval(env[f"{prefix}.{n}"], model_completion=True)
        out[n] = z3.is_true(v) if s["type"] == "bool" else v.as_string()
    return out


def minimize(ids, fixed, formulas):
    core = sorted(ids)
    for cid in list(core):
        trial = [c for c in core if c != cid]
        if solve(*fixed, *(formulas[c] for c in trial)) is None:
            core = trial
    assert solve(*fixed, *(formulas[c] for c in core)) is None
    for cid in core:
        assert solve(*fixed, *(formulas[c] for c in core if c != cid)) is not None
    return core


XS, BS = M["inputs"], M["behavior"]
D = {c["id"]: parse(c["expr"]) for c in M.get("domain_constraints", [])}
S = {c["id"]: parse(c["expr"]) for c in M["obligations"] + M.get("assumptions", [])}


def holds(trees, x, b=None):
    env = {**scoped("x", x), **scoped("b", b or {})}
    return all(evaluate(t, env) for t in trees.values())


def witness(n, kind, **fields):
    return {"schema_version": "underspec.witness/v1", "witness_id": f"w{n}",
            "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
            "expected_verdict": kind, **fields}


def verify(w):
    x = w["input"]
    assert x in assignments(XS) and holds(D, x)
    if w["kind"] == "divergence":
        b, alt = w["behavior"], w["behavior_alt"]
        assert b in assignments(BS) and alt in assignments(BS)
        assert holds(S, x, b) and holds(S, x, alt) and b != alt
        assert w["observer_values"] == [b, alt]
    else:
        assert not any(holds(S, x, b) for b in assignments(BS))


def check():
    xv, bv, av = declare(XS, "x"), declare(BS, "b"), declare(BS, "b", "_alt")
    dx = [in_domain(XS, "x", xv)]
    db, da = in_domain(BS, "b", bv), in_domain(BS, "b", av)
    d = {k: to_z3(t, xv) for k, t in D.items()}
    s = {k: to_z3(t, {**xv, **bv}) for k, t in S.items()}
    s_alt = [to_z3(t, {**xv, **av}) for t in S.values()]
    base = dx + list(d.values())

    if solve(*base) is None:
        return "unsat", "skipped", ["inconsistent"], minimize(d, dx, d), []
    if solve(*base, db, *s.values()) is None:
        return "unsat", "hole_found", ["inconsistent"], minimize({**d, **s}, dx + [db], {**d, **s}), []

    kinds, mus, wits, totality = [], [], [], "total"

    # b ranges over a finite domain, so the universal quantifier is expanded exactly.
    no_behavior = [z3.Not(z3.And([to_z3(t, {**xv, **{k: z3_value(v) for k, v in scoped("b", b).items()}})
                                  for t in S.values()])) for b in assignments(BS)]
    m = solve(*base, *no_behavior)
    if m is not None:
        totality = "hole_found"
        kinds.append("totality_hole")
        x = extract(m, XS, "x", xv)
        fixed = [db] + [xv[k] == z3_value(v) for k, v in scoped("x", x).items()]
        mus = minimize(s, fixed, s)
        wits.append(witness(len(wits) + 1, "totality_hole", input=x))

    m = solve(*base, db, da, *s.values(), *s_alt, z3.Or([bv[k] != av[k] for k in bv]))
    if m is not None:
        kinds.append("divergence")
        b, alt = extract(m, BS, "b", bv), extract(m, BS, "b", av)
        wits.append(witness(len(wits) + 1, "divergence", input=extract(m, XS, "x", xv),
                            behavior=b, behavior_alt=alt, observer_id="default_identity",
                            observer_values=[b, alt]))
    return "sat", totality, kinds, mus, wits


def cross_check(consistency, totality, kinds):
    """Confirm the Z3 verdicts by exhaustive concrete enumeration."""
    counts = [sum(holds(S, x, b) for b in assignments(BS)) for x in assignments(XS) if holds(D, x)]
    assert (consistency == "sat") == any(counts)
    if consistency == "sat":
        assert (totality == "hole_found") == (0 in counts)
        assert ("divergence" in kinds) == any(c > 1 for c in counts)
    print("admissible behaviors per input:", counts)


try:
    consistency, totality, kinds, mus, wits = check()
    for w in wits:
        verify(w)
    cross_check(consistency, totality, kinds)
    status, code = ("findings", 10) if kinds else ("clean", 0)
except Unknown as e:
    print("solver returned unknown:", e)
    # The schema has no "unknown" value; status marks these fields as inconclusive.
    consistency, totality, kinds, mus, wits = "sat", "skipped", [], [], []
    status, code = "incomplete", 20

coverage = M.get("coverage", [])
entries = coverage if isinstance(coverage, list) else list(coverage.values())
entries = [e if isinstance(e, dict) else {"status": e} for e in entries + M["clauses"]]
uncovered = any(e.get("status") in ("unmodeled_unsupported", "abstracted") for e in entries)

result = {
    "status": status,
    "exit_code": code,
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean" and not uncovered,
    "mus_ids": sorted(mus),
    "checked_witnesses": wits,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
