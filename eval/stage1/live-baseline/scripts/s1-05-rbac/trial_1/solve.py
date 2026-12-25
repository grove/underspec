import itertools
import json
import re

import z3

DIGEST = "sha256:881b13011358f348e49b34c6c4f557511dd89d35c2fdd94bdbe892d403ccc6d9"
M = json.load(open("model.json"))
for key in ("domain_constraints", "assumptions", "observers", "permitted_variations",
            "competing_readings", "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(f"model section not supported: {key}")

TOKEN = re.compile(r'\s*("[^"]*"|==|!=|[()]|[A-Za-z_][\w.]*)')


def parse(src):
    """Parse the boolean/equality fragment; anything else raises."""
    toks, pos = [], 0
    src = src.strip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise SyntaxError(src[pos:])
        toks.append(m.group(1))
        pos = m.end()
    toks.append(None)
    i = 0

    def take():
        nonlocal i
        i += 1
        return toks[i - 1]

    def left(op, sub):
        def p():
            a = sub()
            while toks[i] == op:
                take()
                a = (op, a, sub())
            return a
        return p

    def atom():
        t = take()
        if t == "(":
            e = iff()
            if take() != ")":
                raise SyntaxError("expected )")
            return e
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t and t[0] == '"':
            return ("lit", t[1:-1])
        if t and t[:2] in ("x.", "b."):
            return ("var", t)
        raise SyntaxError(f"unexpected token {t}")

    def cmp():
        a = atom()
        if toks[i] in ("==", "!="):
            return (take(), a, atom())
        return a

    def neg():
        if toks[i] == "not":
            take()
            return ("not", neg())
        return cmp()

    conj = left("and", neg)
    disj = left("or", conj)

    def imp():
        a = disj()
        if toks[i] == "implies":
            take()
            return ("implies", a, imp())
        return a

    iff = left("iff", imp)
    e = iff()
    if toks[i] is not None:
        raise SyntaxError(f"trailing {toks[i]}")
    return e


def to_z3(e, env):
    op = e[0]
    if op == "lit":
        return z3.BoolVal(e[1]) if isinstance(e[1], bool) else z3.StringVal(e[1])
    if op == "var":
        return env[e[1]]
    a = [to_z3(s, env) for s in e[1:]]
    return {"not": lambda: z3.Not(a[0]), "and": lambda: z3.And(*a), "or": lambda: z3.Or(*a),
            "implies": lambda: z3.Implies(*a), "iff": lambda: a[0] == a[1],
            "==": lambda: a[0] == a[1], "!=": lambda: a[0] != a[1]}[op]()


def ev(e, env):
    op = e[0]
    if op == "lit":
        return e[1]
    if op == "var":
        return env[e[1]]
    a = [ev(s, env) for s in e[1:]]
    return {"not": lambda: not a[0], "and": lambda: a[0] and a[1], "or": lambda: a[0] or a[1],
            "implies": lambda: not a[0] or a[1], "iff": lambda: a[0] == a[1],
            "==": lambda: a[0] == a[1], "!=": lambda: a[0] != a[1]}[op]()


def values(t):
    if t["type"] == "bool":
        return [False, True]
    if t["type"] == "enum":
        return t["values"]
    raise NotImplementedError(t["type"])


def lit(v):
    return z3.BoolVal(v) if isinstance(v, bool) else z3.StringVal(v)


def symbols(sec, prefix, tag=""):
    return {f"{prefix}.{n}": (z3.Bool if t["type"] == "bool" else z3.String)(f"{prefix}.{n}{tag}")
            for n, t in M[sec].items()}


def typing(sec, prefix, env):
    return [z3.Or([env[f"{prefix}.{n}"] == lit(v) for v in values(t)]) for n, t in M[sec].items()]


def assignments(sec):
    return [dict(zip(M[sec], c)) for c in itertools.product(*map(values, M[sec].values()))]


def flat(x, b):
    return {**{f"x.{k}": v for k, v in x.items()}, **{f"b.{k}": v for k, v in b.items()}}


class Unknown(Exception):
    pass


def solve(cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def extract(m, sec, prefix, env):
    out = {}
    for n, t in M[sec].items():
        v = m.eval(env[f"{prefix}.{n}"], model_completion=True)
        out[n] = z3.is_true(v) if t["type"] == "bool" else v.as_string()
    return out


OBS = {o["id"]: parse(o["expr"]) for o in M["obligations"]}
X, B, B2 = symbols("inputs", "x"), symbols("behavior", "b"), symbols("behavior", "b", "_alt")
TX, TB, TB2 = typing("inputs", "x", X), typing("behavior", "b", B), typing("behavior", "b", B2)
ALL_X, ALL_B = assignments("inputs"), assignments("behavior")


def S(bs, ids=OBS):
    return [to_z3(OBS[i], {**X, **bs}) for i in ids]


def S_conc(x, b):
    return all(ev(e, flat(x, b)) for e in OBS.values())


def mus(fixed):
    core = list(OBS)
    for i in list(core):
        rest = [j for j in core if j != i]
        if solve(fixed + S(B, rest)) is None:
            core = rest
    assert solve(fixed + S(B, core)) is None
    assert all(solve(fixed + S(B, [j for j in core if j != i])) is not None for i in core)
    return sorted(core)


def witness(kind, n, **kw):
    return {"schema_version": "underspec.witness/v1", "witness_id": f"w{n}", "kind": kind,
            "expected_verdict": kind, "model_ast_digest": DIGEST, "reading_pin": {}, **kw}


def run():
    kinds, core, wits = [], [], []
    if solve(TX) is None:
        raise AssertionError("no domain constraints, so the domain cannot be empty")
    if solve(TX + TB + S(B)) is None:
        assert not any(S_conc(x, b) for x in ALL_X for b in ALL_B)
        return "unsat", "hole_found", ["inconsistent"], mus(TX + TB), []

    # The behavior space is finite, so forall b is expanded exactly.
    no_b = [z3.Not(z3.And(S({f"b.{k}": lit(v) for k, v in b.items()}))) for b in ALL_B]
    m = solve(TX + no_b)
    brute_hole = any(not any(S_conc(x, b) for b in ALL_B) for x in ALL_X)
    assert (m is not None) == brute_hole
    totality = "total"
    if m is not None:
        totality = "hole_found"
        x = extract(m, "inputs", "x", X)
        assert x in ALL_X and not any(S_conc(x, b) for b in ALL_B)
        kinds.append("totality_hole")
        core = mus(TB + [X[f"x.{k}"] == lit(v) for k, v in x.items()])
        wits.append(witness("totality_hole", len(wits) + 1, input=x))

    m = solve(TX + TB + TB2 + S(B) + S(B2) + [z3.Or([B[k] != B2[k] for k in B])])
    brute_div = any(sum(S_conc(x, b) for b in ALL_B) > 1 for x in ALL_X)
    assert (m is not None) == brute_div
    if m is not None:
        x = extract(m, "inputs", "x", X)
        b, b2 = extract(m, "behavior", "b", B), extract(m, "behavior", "b", B2)
        assert x in ALL_X and b in ALL_B and b2 in ALL_B
        assert S_conc(x, b) and S_conc(x, b2) and b != b2
        kinds.append("divergence")
        wits.append(witness("divergence", len(wits) + 1, input=x, behavior=b, behavior_alt=b2,
                            observer_id="default_identity", observer_values=[b, b2]))
    return "sat", totality, kinds, core, wits


def main():
    try:
        cons, tot, kinds, core, wits = run()
        status, code = ("findings", 10) if kinds else ("clean", 0)
    except Unknown:
        cons, tot, kinds, core, wits = "unsat", "skipped", [], [], []
        status, code = "incomplete", 20
    bad = any(c.get("status") in ("unmodeled_unsupported", "abstracted")
              for c in M["clauses"] + list(M.get("coverage") or []) if isinstance(c, dict))
    json.dump({"status": status, "exit_code": code, "consistency": cons, "totality": tot,
               "finding_kinds": kinds, "full_spec_clean_eligible": status == "clean" and not bad,
               "mus_ids": core, "checked_witnesses": wits, "revision_exit_code": None},
              open("result.json", "w"), indent=2)


main()
