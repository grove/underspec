"""Verify model.json with Z3; every result is cross-checked by a concrete evaluator."""
import itertools
import json
import re

import z3

DIGEST = "sha256:320068efcb443d1031df7ee71836c0214d8c286e93524a87dfa04d32b6155a6f"
M = json.load(open("model.json"))

# Fail loudly instead of silently ignoring features this script does not implement.
SUPPORTED = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
             "domain_constraints", "obligations", "assumptions"}
extra = {k for k, v in M.items() if v and k not in SUPPORTED}
assert not extra, f"unsupported model sections: {extra}"


# --- Expression parser (precedence: iff < implies < or < and < not < comparison)
TOKEN = re.compile(r'\s*("[^"]*"|==|!=|[()]|[A-Za-z_][\w.]*)')


def parse(src):
    toks, pos = [], 0
    src = src.strip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        assert m, f"cannot tokenize: {src[pos:]!r}"
        toks.append(m.group(1))
        pos = m.end()
    i = 0

    def peek():
        return toks[i] if i < len(toks) else None

    def take():
        nonlocal i
        i += 1
        return toks[i - 1]

    def left(op, sub):
        def rule():
            node = sub()
            while peek() == op:
                take()
                node = (op, node, sub())
            return node
        return rule

    def negation():
        if peek() == "not":
            take()
            return ("not", negation())
        node = atom()
        if peek() in ("==", "!="):
            op = take()
            node = (op, node, atom())
        return node

    def atom():
        t = take()
        if t == "(":
            node = iff()
            assert take() == ")"
            return node
        if t.startswith('"'):
            return ("lit", t[1:-1])
        if t in ("true", "false"):
            return ("lit", t == "true")
        assert t[:2] in ("x.", "b."), f"unsupported token {t}"
        return ("var", t)

    conj = left("and", negation)
    disj = left("or", conj)

    def implication():
        node = disj()
        if peek() == "implies":
            take()
            return ("implies", node, implication())
        return node

    iff = left("iff", implication)
    tree = iff()
    assert i == len(toks), f"trailing tokens in {src!r}"
    return tree


# --- Concrete semantics
def ev(n, env):
    op = n[0]
    if op == "lit":
        return n[1]
    if op == "var":
        return env[n[1]]
    a = [ev(c, env) for c in n[1:]]
    return {"not": lambda: not a[0], "and": lambda: a[0] and a[1],
            "or": lambda: a[0] or a[1], "implies": lambda: not a[0] or a[1],
            "iff": lambda: a[0] == a[1], "==": lambda: a[0] == a[1],
            "!=": lambda: a[0] != a[1]}[op]()


# --- Z3 semantics (enums are encoded as strings restricted to their values)
def const(v):
    return z3.BoolVal(v) if isinstance(v, bool) else z3.StringVal(v)


def tr(n, env):
    op = n[0]
    if op == "lit":
        return const(n[1])
    if op == "var":
        return env[n[1]]
    a = [tr(c, env) for c in n[1:]]
    return {"not": lambda: z3.Not(a[0]), "and": lambda: z3.And(*a),
            "or": lambda: z3.Or(*a), "implies": lambda: z3.Implies(*a),
            "iff": lambda: a[0] == a[1], "==": lambda: a[0] == a[1],
            "!=": lambda: a[0] != a[1]}[op]()


def values(t):
    if t["type"] == "bool":
        return [False, True]
    assert t["type"] == "enum", f"unsupported type {t}"
    return t["values"]


def symbols(decls, prefix, suffix=""):
    env, bounds = {}, []
    for name, t in decls.items():
        key = f"{prefix}.{name}"
        if t["type"] == "bool":
            env[key] = z3.Bool(key + suffix)
        else:
            env[key] = z3.String(key + suffix)
            bounds.append(z3.Or([env[key] == const(v) for v in values(t)]))
    return env, bounds


def points(decls):
    return [dict(zip(decls, vs)) for vs in itertools.product(*map(values, decls.values()))]


def pre(d, p):
    return {f"{p}.{k}": v for k, v in d.items()}


X, B = M["inputs"], M["behavior"]
DOM = {c["id"]: parse(c["expr"]) for c in M.get("domain_constraints", [])}
OBL = {c["id"]: parse(c["expr"])
       for c in M["obligations"] + M.get("assumptions", [])}
xs, xb = symbols(X, "x")
b1, bb1 = symbols(B, "b")
b2, bb2 = symbols(B, "b", "_alt")


class Unknown(Exception):
    pass


def solve(*fs):
    s = z3.Solver()
    s.set("timeout", 30000)
    s.add(*fs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def extract(m, env, decls, p):
    out = {}
    for name, t in decls.items():
        v = m.eval(env[f"{p}.{name}"], model_completion=True)
        out[name] = z3.is_true(v) if t["type"] == "bool" else v.as_string()
    return out


def allof(cs, env):
    return [tr(c, env) for c in cs.values()]


def mus(cs, fixed, env):
    core = dict(cs)
    assert solve(*fixed, *allof(core, env)) is None
    for cid in sorted(cs):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(*fixed, *allof(trial, env)) is None:
            core = trial
    for cid in core:
        assert solve(*fixed, *allof({k: v for k, v in core.items() if k != cid}, env)) is not None
    return sorted(core)


def ok_d(x):
    return all(ev(c, pre(x, "x")) for c in DOM.values())


def ok_s(x, b):
    return all(ev(c, {**pre(x, "x"), **pre(b, "b")}) for c in OBL.values())


def witness(ws, kind, **fields):
    ws.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(ws) + 1}",
               "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
               "expected_verdict": kind, **fields})


def verify(w):
    x = w["input"]
    assert x in points(X) and ok_d(x)
    if w["kind"] == "totality_hole":
        assert not any(ok_s(x, b) for b in points(B))
    else:
        a, b = w["behavior"], w["behavior_alt"]
        assert a in points(B) and b in points(B) and a != b
        assert ok_s(x, a) and ok_s(x, b) and w["observer_values"] == [a, b]


def run():
    kinds, core, ws = [], [], []
    env1, env2 = {**xs, **b1}, {**xs, **b2}
    D = xb + allof(DOM, xs)
    S1, S2 = bb1 + allof(OBL, env1), bb2 + allof(OBL, env2)
    if solve(*D) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        core = mus(DOM, xb, xs)
    elif solve(*D, *S1) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        core = mus({**DOM, **OBL}, xb + bb1, env1)
    else:
        consistency = "sat"
        # Finite domain: expand "forall b" into a conjunction over all behaviors.
        no_b = [z3.Not(z3.And([z3.BoolVal(True)] + allof(
            OBL, {**xs, **{k: const(v) for k, v in pre(b, "b").items()}}))) for b in points(B)]
        m = solve(*D, *no_b)
        totality = "total" if m is None else "hole_found"
        if m is not None:
            x = extract(m, xs, X, "x")
            kinds.append("totality_hole")
            witness(ws, "totality_hole", input=x)
            core = mus(OBL, bb1 + [xs[k] == const(v) for k, v in pre(x, "x").items()], env1)
        m = solve(*D, *S1, *S2, z3.Or([b1[k] != b2[k] for k in b1]))
        if m is not None:
            a, b = extract(m, b1, B, "b"), extract(m, b2, B, "b")
            kinds.append("divergence")
            witness(ws, "divergence", input=extract(m, xs, X, "x"), behavior=a,
                    behavior_alt=b, observer_id="default_identity", observer_values=[a, b])

    for w in ws:
        verify(w)
    # Brute-force cross-check of all verdicts, including negative ones.
    dom = [x for x in points(X) if ok_d(x)]
    counts = [sum(ok_s(x, b) for b in points(B)) for x in dom]
    assert (consistency == "sat") == any(counts)
    if consistency == "sat":
        assert (totality == "hole_found") == (0 in counts)
        assert ("divergence" in kinds) == any(c > 1 for c in counts)

    status = "findings" if kinds else "clean"
    lossy = any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
    return {"status": status, "exit_code": 10 if kinds else 0, "consistency": consistency,
            "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": status == "clean" and not lossy,
            "mus_ids": core, "checked_witnesses": ws, "revision_exit_code": None}


try:
    result = run()
except Unknown as e:
    raise SystemExit(f"incomplete (exit code 20): solver returned unknown: {e}")
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
