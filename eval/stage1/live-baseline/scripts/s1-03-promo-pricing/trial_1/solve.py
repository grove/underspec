"""Verify model.json with Z3; every result is cross-checked by a concrete evaluator.

S(x, b) for consistency/totality/divergence is evaluated under each reading pin
(base obligations plus one reading per competing group). Reading splits use base
obligations only.
"""
import itertools
import json
import re
import sys

import z3

DIGEST = "sha256:a1f621754565599d121360783313155300e0709fea99176c994d72bab9567a70"
M = json.load(open("model.json"))

SUPPORTED = {"schema_version", "id", "title", "clauses", "inputs", "behavior", "domain_constraints",
             "obligations", "assumptions", "competing_readings"}
if set(M) - SUPPORTED:
    sys.exit(f"unsupported model sections: {set(M) - SUPPORTED}")


# ---------- parser ----------
TOKEN = re.compile(r"\s*(?:(\d+)|([A-Za-z_][\w.]*)|(==|!=|<=|>=|[-+*<>=(),]))")
KEYWORDS = {"and", "or", "not", "implies", "iff", "if", "then", "else", "let", "in", "forall", "sum"}


def parse(src):
    toks, pos, src = [], 0, src.rstrip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise SyntaxError(f"bad token at {pos}: {src}")
        toks.append(int(m[1]) if m[1] else m[2] or m[3])
        pos = m.end()
    toks.append(None)
    i = 0

    def peek():
        return toks[i]

    def take(want=None):
        nonlocal i
        t = toks[i]
        if want is not None and t != want:
            raise SyntaxError(f"expected {want}, got {t}: {src}")
        i += 1
        return t

    def expr():
        if peek() == "let":
            take()
            name = take()
            take("=")
            val = expr()
            take("in")
            return ("let", name, val, expr())
        if peek() == "if":
            take()
            c = expr()
            take("then")
            t = expr()
            take("else")
            return ("if", c, t, expr())
        return level(0)

    levels = [("iff",), ("implies",), ("or",), ("and",), None,
              ("==", "!=", "<", "<=", ">", ">="), ("+", "-"), ("*",)]

    def level(n):
        if n == len(levels):
            return atom()
        if levels[n] is None:
            if peek() == "not":
                take()
                return ("not", level(n))
            return level(n + 1)
        left = level(n + 1)
        while peek() in levels[n]:
            op = take()
            left = (op, left, level(n if op == "implies" else n + 1))
        return left

    def atom():
        t = peek()
        if t in ("let", "if"):
            return expr()
        take()
        if t == "(":
            e = expr()
            take(")")
            return e
        if t == "-":
            return ("-", ("lit", 0), atom())
        if isinstance(t, int):
            return ("lit", t)
        if t in ("true", "false"):
            return ("lit", t == "true")
        if not isinstance(t, str) or not re.match(r"[A-Za-z_]", t) or t in KEYWORDS:
            raise SyntaxError(f"unexpected {t}: {src}")
        if peek() == "(":
            if t not in ("min", "max", "div", "mod"):
                raise SyntaxError(f"unsupported function {t}")
            take()
            a = expr()
            take(",")
            b = expr()
            take(")")
            return (t, a, b)
        return ("var", t)

    e = expr()
    take(None)
    if i != len(toks):
        raise SyntaxError(f"trailing tokens: {src}")
    return e


# ---------- evaluators ----------
def ediv(a, b):
    return a // b if b > 0 else -(a // -b)


ARITH = {
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b,
}
PY = {**ARITH, "and": lambda a, b: a and b, "or": lambda a, b: a or b, "not": lambda a: not a,
      "implies": lambda a, b: not a or b, "iff": lambda a, b: a == b,
      "if": lambda c, t, e: t if c else e, "min": min, "max": max,
      "div": ediv, "mod": lambda a, b: a - b * ediv(a, b), "lit": lambda v: v}
ZZ = {**ARITH, "and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies,
      "iff": lambda a, b: a == b, "if": z3.If,
      "min": lambda a, b: z3.If(a <= b, a, b), "max": lambda a, b: z3.If(a >= b, a, b),
      "div": lambda a, b: a / b, "mod": lambda a, b: a % b,
      "lit": lambda v: z3.BoolVal(v) if isinstance(v, bool) else z3.IntVal(v)}


def ev(e, env, ops):
    if e[0] == "lit":
        return ops["lit"](e[1])
    if e[0] == "var":
        return env[e[1]]
    if e[0] == "let":
        return ev(e[3], {**env, e[1]: ev(e[2], env, ops)}, ops)
    return ops[e[0]](*(ev(a, env, ops) for a in e[1:]))


# ---------- variables ----------
def domain(d):
    if d["type"] == "bool":
        return [False, True]
    if d["type"] == "int":
        return d["values"] if "values" in d else list(range(d["min"], d["max"] + 1))
    raise NotImplementedError(d["type"])


def declare(section, suffix=""):
    vs = {k: (z3.Bool if d["type"] == "bool" else z3.Int)(k + suffix) for k, d in section.items()}
    types = [z3.Or([vs[k] == v for v in domain(d)]) for k, d in section.items()]
    return vs, z3.And(types)


def points(section):
    return [dict(zip(section, c)) for c in itertools.product(*(domain(d) for d in section.values()))]


def env(x, b):
    return {**{f"x.{k}": v for k, v in x.items()}, **{f"b.{k}": v for k, v in b.items()}}


def lits(vals):
    return {k: ZZ["lit"](v) for k, v in vals.items()}


def concrete(model, vs):
    out = {}
    for k, v in vs.items():
        r = model.eval(v, model_completion=True)
        out[k] = z3.is_true(r) if z3.is_bool(r) else r.as_long()
    return out


X, X_T = declare(M["inputs"])
B, B_T = declare(M["behavior"])
B2, B2_T = declare(M["behavior"], "_alt")
XS, BS = points(M["inputs"]), points(M["behavior"])

DOM = {c["id"]: parse(c["expr"]) for c in M.get("domain_constraints", [])}
BASE = {c["id"]: parse(c["expr"]) for c in M.get("obligations", []) + M.get("assumptions", [])}
GROUPS = {g["id"]: {r["id"]: parse(r["expr"]) for r in g["readings"]}
          for g in M.get("competing_readings", [])}


def zc(e, x, b):
    return ev(e, env(x, b), ZZ)


def zall(cs, x, b):
    return z3.And([zc(e, x, b) for e in cs.values()])


def pall(cs, x, b):
    return all(ev(e, env(x, b), PY) for e in cs.values())


class Unknown(Exception):
    pass


def solve(*fs):
    s = z3.Solver()
    s.add(*fs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def mus(cs, *background, x=X, b=B):
    core = dict(cs)
    for cid in list(cs):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(*background, zall(trial, x, b)) is None:
            core = trial
    return sorted(core)


def run():
    kinds, wits, mus_ids = [], [], []

    def add_kind(k):
        if k not in kinds:
            kinds.append(k)

    def witness(kind, verdict, pin, **fields):
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "kind": kind, "expected_verdict": verdict,
                     "reading_pin": pin, **fields})

    dx = z3.And(X_T, zall(DOM, X, B))
    xs = [x for x in XS if pall(DOM, x, {})]
    consistency, totality = "sat", "total"

    if solve(dx) is None:
        assert not xs
        return "unsat", "skipped", ["inconsistent"], [], mus(DOM, X_T)
    assert xs

    for combo in itertools.product(*(list(rs) for rs in GROUPS.values())):
        pin = dict(zip(GROUPS, combo))
        S = {**BASE, **{f"{g}.{r}": GROUPS[g][r] for g, r in pin.items()}}
        ok = {i: [b for b in BS if pall(S, x, b)] for i, x in enumerate(xs)}

        if solve(dx, B_T, zall(S, X, B)) is None:
            assert not any(ok.values())
            consistency, totality = "unsat", "hole_found"
            add_kind("inconsistent")
            mus_ids = mus({**DOM, **S}, X_T, B_T)
            continue
        assert any(ok.values())

        # b is finite, so "forall b: not S" is expanded instead of quantified.
        m = solve(dx, *(z3.Not(zall(S, X, lits(b))) for b in BS))
        assert (m is not None) == any(not v for v in ok.values())
        if m is not None:
            x = concrete(m, X)
            assert not any(pall(S, x, b) for b in BS)
            totality = "hole_found"
            add_kind("totality_hole")
            witness("totality_hole", "totality_hole", pin, input=x)
            mus_ids = mus_ids or mus(S, B_T, x=lits(x))

        m = solve(dx, B_T, B2_T, zall(S, X, B), zall(S, X, B2), z3.Or([B[k] != B2[k] for k in B]))
        assert (m is not None) == any(len(v) > 1 for v in ok.values())
        if m is not None:
            x, b, b2 = concrete(m, X), concrete(m, B), concrete(m, B2)
            assert pall(S, x, b) and pall(S, x, b2) and b != b2
            add_kind("divergence")
            witness("divergence", "divergence", pin, input=x, behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])
        print(f"pin {pin}: hole={any(not v for v in ok.values())} divergence={m is not None}")

    for gid, rs in GROUPS.items():
        for ra, rb in itertools.combinations(rs, 2):
            m = solve(dx, B_T, zall(BASE, X, B), zc(rs[ra], X, B) != zc(rs[rb], X, B))
            brute = any(pall(BASE, x, b) and pall({0: rs[ra]}, x, b) != pall({0: rs[rb]}, x, b)
                        for x in xs for b in BS)
            assert (m is not None) == brute
            if m is None:
                continue
            x, b = concrete(m, X), concrete(m, B)
            va, vb = pall({0: rs[ra]}, x, b), pall({0: rs[rb]}, x, b)
            assert x in xs and b in BS and pall(BASE, x, b) and va != vb
            add_kind("reading_conflict")
            witness("reading_split", "reading_split", {}, input=x, behavior=b, competing_group_id=gid,
                    reading_a=ra, reading_b=rb, accepted_by=ra if va else rb, rejected_by=rb if va else ra)

    if consistency == "unsat":
        wits = []
    return consistency, totality, kinds, wits, mus_ids


try:
    consistency, totality, kinds, wits, mus_ids = run()
except Unknown as e:
    print("solver returned unknown:", e)
    consistency, totality, kinds, wits, mus_ids = "unsat", "skipped", [], [], []
    status, code = "incomplete", 20
else:
    status, code = ("findings", 10) if kinds else ("clean", 0)

bad_clause = any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
result = {"status": status, "exit_code": code, "consistency": consistency, "totality": totality,
          "finding_kinds": kinds,
          "full_spec_clean_eligible": status == "clean" and not bad_clause and not GROUPS,
          "mus_ids": mus_ids, "checked_witnesses": wits, "revision_exit_code": None}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
