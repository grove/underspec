"""Underspecification checks for model.json (finite bool/enum/int fragment)."""
import itertools
import json
import re
import z3

DIGEST = "sha256:320068efcb443d1031df7ee71836c0214d8c286e93524a87dfa04d32b6155a6f"
M = json.load(open("model.json"))
for section in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    if M.get(section):
        raise NotImplementedError(f"model section not supported: {section}")


class Unknown(Exception):
    pass


# --- Parser: precedence iff < implies (right assoc) < or < and < not < comparison
TOKEN = re.compile(r'\s*("[^"]*"|\d+|==|!=|<=|>=|[<>()]|[A-Za-z_][\w.]*)')


def parse(src):
    toks, pos = [], 0
    src = src.strip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise SyntaxError(f"bad token at {pos}: {src}")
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
            a = sub()
            while peek() == op:
                take()
                a = (op, a, sub())
            return a
        return rule

    def atom():
        t = take()
        if t == "(":
            e = iff()
            if take() != ")":
                raise SyntaxError(src)
            return e
        if t[0] == '"':
            return ("lit", t[1:-1])
        if t.isdigit():
            return ("lit", int(t))
        if t in ("true", "false"):
            return ("lit", t == "true")
        if re.fullmatch(r"[xb]\.\w+", t):
            return ("var", t)
        raise NotImplementedError(f"unsupported token {t!r}: {src}")

    def comparison():
        a = atom()
        if peek() in ("==", "!=", "<", "<=", ">", ">="):
            op = take()
            return (op, a, atom())
        return a

    def negation():
        if peek() == "not":
            take()
            return ("not", negation())
        return comparison()

    conj = left("and", negation)
    disj = left("or", conj)

    def implication():
        a = disj()
        if peek() == "implies":
            take()
            return ("implies", a, implication())
        return a

    iff = left("iff", implication)
    e = iff()
    if i != len(toks):
        raise SyntaxError(f"trailing tokens: {src}")
    return e


COMPARE = {
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
}
Z3_OPS = {**COMPARE, "and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies,
          "iff": lambda a, b: a == b}
PY_OPS = {**COMPARE, "and": lambda a, b: a and b, "or": lambda a, b: a or b,
          "not": lambda a: not a, "implies": lambda a, b: not a or b,
          "iff": lambda a, b: a == b}


def evaluate(e, env, ops, lit):
    if e[0] == "lit":
        return lit(e[1])
    if e[0] == "var":
        return env[e[1]]
    return ops[e[0]](*(evaluate(a, env, ops, lit) for a in e[1:]))


def z3_lit(v):
    if isinstance(v, bool):
        return z3.BoolVal(v)
    return z3.IntVal(v) if isinstance(v, int) else z3.StringVal(v)


def sym(e, env):
    return evaluate(e, env, Z3_OPS, z3_lit)


def concrete(e, x, b):
    env = {**{f"x.{k}": v for k, v in x.items()}, **{f"b.{k}": v for k, v in b.items()}}
    return bool(evaluate(e, env, PY_OPS, lambda v: v))


# --- Finite domains
def values(t):
    if t["type"] == "bool":
        return [False, True]
    if "values" in t:
        return t["values"]
    if t["type"] == "int":
        return list(range(t["min"], t["max"] + 1))
    raise NotImplementedError(t["type"])


def declare(prefix, decls, suffix=""):
    make = {"bool": z3.Bool, "int": z3.Int, "enum": z3.String}
    return {f"{prefix}.{k}": make[t["type"]](f"{prefix}.{k}{suffix}") for k, t in decls.items()}


def typed(prefix, decls, env):
    return [z3.Or([env[f"{prefix}.{k}"] == z3_lit(v) for v in values(t)]) for k, t in decls.items()]


def assignments(decls):
    return [dict(zip(decls, vs)) for vs in itertools.product(*(values(t) for t in decls.values()))]


X, B = M["inputs"], M["behavior"]
xs, bs, bs2 = declare("x", X), declare("b", B), declare("b", B, "_alt")
TX, TB, TB2 = typed("x", X, xs), typed("b", B, bs), typed("b", B, bs2)
DC = {c["id"]: parse(c["expr"]) for c in M.get("domain_constraints", [])}
OB = {c["id"]: parse(c["expr"]) for c in M["obligations"] + M.get("assumptions", [])}
if len(DC) + len(OB) != len(M.get("domain_constraints", []) + M["obligations"] + M.get("assumptions", [])):
    raise ValueError("duplicate constraint ids")

D = TX + [sym(e, xs) for e in DC.values()]


def S(benv):
    return [sym(e, {**xs, **benv}) for e in OB.values()]


def solve(constraints):
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def read(model, env, decls):
    out = {}
    for name, var in env.items():
        k = name.split(".", 1)[1]
        out[k] = next(v for v in values(decls[k])
                      if z3.is_true(model.eval(var == z3_lit(v), model_completion=True)))
    return out


def fix(x):
    return [xs[f"x.{k}"] == z3_lit(v) for k, v in x.items()]


def shrink(background, named):
    """Deletion-based MUS, re-checked for unsatisfiability and minimality."""
    unsat = lambda ids: solve(background + [named[i] for i in ids]) is None
    core = sorted(named)
    assert unsat(core)
    for c in list(core):
        rest = [i for i in core if i != c]
        if unsat(rest):
            core = rest
    assert unsat(core) and all(not unsat([i for i in core if i != c]) for c in core)
    return core


def in_D(x):
    return all(concrete(e, x, {}) for e in DC.values())


def in_S(x, b):
    return all(concrete(e, x, b) for e in OB.values())


def run():
    kinds, mus, wits = [], [], []

    def witness(kind, **fields):
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                     "expected_verdict": kind, **fields})

    all_x, all_b = assignments(X), assignments(B)
    named = {i: sym(e, {**xs, **bs}) for i, e in {**DC, **OB}.items()}
    consistency, totality = "sat", "total"

    if solve(D) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        mus = shrink(TX, {i: named[i] for i in DC})
        assert not any(in_D(x) for x in all_x)
    elif solve(D + TB + S(bs)) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = shrink(TX + TB, named)
        assert not any(in_D(x) and in_S(x, b) for x in all_x for b in all_b)
    else:
        # forall b is expanded over the finite behavior domain, so queries stay quantifier-free.
        no_b = [z3.Not(z3.And(S({f"b.{k}": z3_lit(v) for k, v in b.items()}))) for b in all_b]
        m = solve(D + no_b)
        holes = [x for x in all_x if in_D(x) and not any(in_S(x, b) for b in all_b)]
        assert (m is not None) == bool(holes)
        if m is not None:
            x = read(m, xs, X)
            assert x in holes
            totality = "hole_found"
            kinds.append("totality_hole")
            mus = shrink(TX + TB + fix(x), {i: named[i] for i in OB})
            witness("totality_hole", input=x)

        m = solve(D + TB + TB2 + S(bs) + S(bs2) + [z3.Or([bs[k] != bs2[k] for k in bs])])
        assert (m is not None) == any(
            in_D(x) and sum(in_S(x, b) for b in all_b) > 1 for x in all_x)
        if m is not None:
            x, b, b2 = read(m, xs, X), read(m, bs, B), read(m, bs2, B)
            assert in_D(x) and in_S(x, b) and in_S(x, b2) and b != b2
            kinds.append("divergence")
            witness("divergence", input=x, behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])

    status = "findings" if kinds else "clean"
    covered = all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                  for c in M["clauses"] + (M["coverage"] if isinstance(M.get("coverage"), list) else []))
    return {"status": status, "exit_code": 10 if kinds else 0, "consistency": consistency,
            "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": status == "clean" and covered,
            "mus_ids": mus, "checked_witnesses": wits, "revision_exit_code": None}


try:
    result = run()
except Unknown as exc:
    print("solver returned unknown:", exc)
    result = {"status": "incomplete", "exit_code": 20, "consistency": "sat", "totality": "skipped",
              "finding_kinds": [], "full_spec_clean_eligible": False, "mus_ids": [],
              "checked_witnesses": [], "revision_exit_code": None}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
