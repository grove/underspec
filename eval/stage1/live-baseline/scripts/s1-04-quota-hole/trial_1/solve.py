"""Z3 checks for model.json. Supports bool/enum variables and propositional/equality
expressions; anything else in the model raises rather than being silently ignored."""
import itertools
import json
import re

import z3

DIGEST = "sha256:320068efcb443d1031df7ee71836c0214d8c286e93524a87dfa04d32b6155a6f"
M = json.load(open("model.json"))

SUPPORTED = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
             "domain_constraints", "obligations", "assumptions"}
extra = {k for k, v in M.items() if k not in SUPPORTED and v}
if extra:
    raise NotImplementedError(f"unsupported model sections: {extra}")


# --- parsing -----------------------------------------------------------------
TOKEN = re.compile(r'\s*("[^"]*"|==|!=|[()]|[A-Za-z_][\w.]*)')


def parse(text):
    toks, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise SyntaxError(f"bad token at {pos}: {text!r}")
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

    def atom():
        t = take()
        if t == "(":
            node = iff()
            if take() != ")":
                raise SyntaxError(text)
            return node
        if t.startswith('"'):
            return ("lit", t[1:-1])
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t.startswith(("x.", "b.")):
            return ("var", t)
        raise SyntaxError(f"unsupported {t!r} in {text!r}")

    def cmp_():
        node = atom()
        if peek() in ("==", "!="):
            op = take()
            node = (op, node, atom())
        return node

    def not_():
        if peek() == "not":
            take()
            return ("not", not_())
        return cmp_()

    or_ = left("or", left("and", not_))

    def implies():
        node = or_()
        if peek() == "implies":
            take()
            return ("implies", node, implies())
        return node

    iff = left("iff", implies)
    tree = iff()
    if i != len(toks):
        raise SyntaxError(f"trailing tokens in {text!r}")
    return tree


# --- Z3 encoding ---------------------------------------------------------------
def values(spec):
    if spec["type"] == "bool":
        return [False, True]
    if spec["type"] == "enum":
        return spec["values"]
    raise NotImplementedError(spec["type"])


DECLS = {f"x.{k}": v for k, v in M["inputs"].items()}
DECLS.update({f"b.{k}": v for k, v in M["behavior"].items()})
LABELS = sorted({v for s in DECLS.values() if s["type"] == "enum" for v in s["values"]})
CODE = {v: n for n, v in enumerate(LABELS)}


def const(v):
    if isinstance(v, bool):
        return z3.BoolVal(v)
    return z3.IntVal(CODE[v])


def make_vars(prefix, suffix=""):
    return {n: (z3.Bool if s["type"] == "bool" else z3.Int)(n + suffix)
            for n, s in DECLS.items() if n.startswith(prefix)}


def typing(vs):
    return z3.And([z3.Or([v == const(c) for c in values(DECLS[n])]) for n, v in vs.items()])


Z3_OPS = {"and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies,
          "iff": lambda a, b: a == b, "==": lambda a, b: a == b, "!=": lambda a, b: a != b}


def enc(t, env):
    if t[0] == "lit":
        return const(t[1])
    if t[0] == "var":
        return env[t[1]]
    return Z3_OPS[t[0]](*(enc(a, env) for a in t[1:]))


# --- independent concrete evaluation, used to verify witnesses -------------------
PY_OPS = {"and": lambda a, b: a and b, "or": lambda a, b: a or b, "not": lambda a: not a,
          "implies": lambda a, b: (not a) or b, "iff": lambda a, b: a == b,
          "==": lambda a, b: a == b, "!=": lambda a, b: a != b}


def ev(t, env):
    if t[0] == "lit":
        return t[1]
    if t[0] == "var":
        return env[t[1]]
    return PY_OPS[t[0]](*(ev(a, env) for a in t[1:]))


def holds(trees, x, b=None):
    env = {f"x.{k}": v for k, v in x.items()}
    env.update({f"b.{k}": v for k, v in (b or {}).items()})
    return all(ev(t, env) for t in trees.values())


def assignments(section):
    names = list(M[section])
    return [dict(zip(names, vs))
            for vs in itertools.product(*(values(M[section][n]) for n in names))]


# --- solving -----------------------------------------------------------------
class Unknown(Exception):
    pass


def solve(*constraints):
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def decode(model, vs):
    out = {}
    for n, v in vs.items():
        val = model.eval(v, model_completion=True)
        out[n[2:]] = z3.is_true(val) if z3.is_bool(v) else LABELS[val.as_long()]
    return out


def minimize(named, background):
    core = sorted(named)
    assert solve(*background, *(named[i] for i in core)) is None
    for cid in list(core):
        rest = [i for i in core if i != cid]
        if solve(*background, *(named[i] for i in rest)) is None:
            core = rest
    for cid in core:
        assert solve(*background, *(named[i] for i in core if i != cid)) is not None
    return core


D = {c["id"]: parse(c["expr"]) for c in M.get("domain_constraints", [])}
S = {c["id"]: parse(c["expr"]) for c in M["obligations"] + M.get("assumptions", [])}
assert len({**D, **S}) == len(M.get("domain_constraints", [])) + len(M["obligations"]) \
    + len(M.get("assumptions", [])), "duplicate constraint ids"


def witness(kind, n, **fields):
    return {"schema_version": "underspec.witness/v1", "witness_id": f"w{n}",
            "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
            "expected_verdict": kind, **fields}


def run():
    X, B, B2 = make_vars("x."), make_vars("b."), make_vars("b.", "__alt")
    d = {i: enc(t, X) for i, t in D.items()}
    s = {i: enc(t, {**X, **B}) for i, t in S.items()}
    s2 = [enc(t, {**X, **B2}) for t in S.values()]
    tx, tb, tb2 = typing(X), typing(B), typing(B2)
    kinds, wits, mus = [], [], []

    if solve(tx, *d.values()) is None:
        return "unsat", "skipped", ["inconsistent"], minimize(d, [tx]), []
    if solve(tx, tb, *d.values(), *s.values()) is None:
        return "unsat", "hole_found", ["inconsistent"], minimize({**d, **s}, [tx, tb]), []

    # forall b is expanded over the finite behavior domain, so queries are quantifier-free.
    no_b = [z3.Not(z3.And([enc(t, {**X, **{f"b.{k}": const(v) for k, v in b.items()}})
                           for t in S.values()]))
            for b in assignments("behavior")]
    m = solve(tx, *d.values(), *no_b)
    totality = "total"
    if m is not None:
        totality = "hole_found"
        x = decode(m, X)
        assert holds(D, x) and not any(holds(S, x, b) for b in assignments("behavior"))
        kinds.append("totality_hole")
        wits.append(witness("totality_hole", len(wits) + 1, input=x))
        fixed = [v == const(x[n[2:]]) for n, v in X.items()]
        mus = minimize(s, [tb, *fixed])

    m = solve(tx, tb, tb2, *d.values(), *s.values(), *s2,
              z3.Or([B[n] != B2[n] for n in B]))
    if m is not None:
        x, b, alt = decode(m, X), decode(m, B), decode(m, B2)
        assert holds(D, x) and holds(S, x, b) and holds(S, x, alt) and b != alt
        kinds.append("divergence")
        wits.append(witness("divergence", len(wits) + 1, input=x, behavior=b,
                            behavior_alt=alt, observer_id="default_identity",
                            observer_values=[b, alt]))
    return "sat", totality, kinds, mus, wits


try:
    consistency, totality, kinds, mus, wits = run()
    status, code = ("findings", 10) if kinds else ("clean", 0)
except Unknown:
    # The schema has no "unknown" verdict; status/exit_code mark these as inconclusive.
    consistency, totality, kinds, mus, wits = "sat", "skipped", [], [], []
    status, code = "incomplete", 20

unmodeled = any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
result = {
    "status": status,
    "exit_code": code,
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": kinds,
    "full_spec_clean_eligible": status == "clean" and not unmodeled,
    "mus_ids": sorted(mus),
    "checked_witnesses": wits,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
