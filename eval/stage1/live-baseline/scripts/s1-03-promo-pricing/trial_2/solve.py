"""Verify model.json with Z3; every witness is re-checked by a separate Python evaluator."""
import itertools
import json
import re
import z3

DIGEST = "sha256:a1f621754565599d121360783313155300e0709fea99176c994d72bab9567a70"
M = json.load(open("model.json"))
for key in ("observers", "permitted_variations", "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(f"model section not supported: {key}")

# ---------- parser (scalar fragment; anything else raises) ----------
TOK = re.compile(r"\s*(?:(\d+)|([A-Za-z_][\w.]*)|(==|!=|<=|>=|[-+*<>=(),]))")
FUNCS = {"div", "mod", "min", "max"}
KEYWORDS = {"and", "or", "not", "implies", "iff", "if", "then", "else", "let", "in",
            "forall", "sum", "contains", "distinct", "len", "get"}


def tokenize(s):
    out, i, s = [], 0, s.rstrip()
    while i < len(s):
        m = TOK.match(s, i)
        if not m:
            raise SyntaxError(s[i:])
        out.append(m.group(m.lastindex))
        i = m.end()
    return out


class Parser:
    LEVELS = [{"iff"}, {"implies"}, {"or"}, {"and"}]

    def __init__(self, s):
        self.t, self.i = tokenize(s), 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def next(self, want=None):
        tok = self.peek()
        if tok is None or (want and tok != want):
            raise SyntaxError(f"expected {want}, got {tok}")
        self.i += 1
        return tok

    def parse(self):
        e = self.expr()
        if self.peek() is not None:
            raise SyntaxError(f"trailing {self.peek()}")
        return e

    def expr(self, lvl=0):
        if lvl == len(self.LEVELS):
            return self.negation()
        left = self.expr(lvl + 1)
        while self.peek() in self.LEVELS[lvl]:
            op = self.next()
            left = (op, left, self.expr(lvl if op == "implies" else lvl + 1))
        return left

    def negation(self):
        if self.peek() == "not":
            self.next()
            return ("not", self.negation())
        left = self.arith()
        if self.peek() in {"==", "!=", "<=", ">=", "<", ">"}:
            return (self.next(), left, self.arith())
        return left

    def arith(self):
        left = self.term()
        while self.peek() in {"+", "-"}:
            left = (self.next(), left, self.term())
        return left

    def term(self):
        left = self.atom()
        while self.peek() == "*":
            left = (self.next(), left, self.atom())
        return left

    def atom(self):
        t = self.next()
        if t.isdigit():
            return ("lit", int(t))
        if t in {"true", "false"}:
            return ("lit", t == "true")
        if t == "-":
            return ("-", ("lit", 0), self.atom())
        if t == "(":
            e = self.expr()
            self.next(")")
            return e
        if t == "if":
            c = self.expr()
            self.next("then")
            a = self.expr()
            self.next("else")
            return ("if", c, a, self.expr())
        if t == "let":
            v = self.next()
            self.next("=")
            e = self.expr()
            self.next("in")
            return ("let", v, e, self.expr())
        if t in FUNCS:
            self.next("(")
            a = self.expr()
            self.next(",")
            b = self.expr()
            self.next(")")
            return (t, a, b)
        if t in KEYWORDS or not re.match(r"[A-Za-z_]", t):
            raise SyntaxError(f"unsupported token {t}")
        return ("var", t)


# ---------- two interpretations of the AST ----------
ARITH = {
    "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b, ">": lambda a, b: a > b,
}
PY = {**ARITH,
      "and": lambda a, b: a and b, "or": lambda a, b: a or b,
      "implies": lambda a, b: (not a) or b, "iff": lambda a, b: a == b,
      "not": lambda a: not a, "if": lambda c, a, b: a if c else b,
      "min": min, "max": max,
      "mod": lambda a, b: a % abs(b), "div": lambda a, b: (a - a % abs(b)) // b}
# Z3 integer div/mod are already Euclidean.
Z3 = {**ARITH,
      "and": z3.And, "or": z3.Or, "implies": z3.Implies, "iff": lambda a, b: a == b,
      "not": z3.Not, "if": z3.If,
      "min": lambda a, b: z3.If(a <= b, a, b), "max": lambda a, b: z3.If(a >= b, a, b),
      "mod": lambda a, b: a % b, "div": lambda a, b: a / b}


def ev(e, env, ops):
    if e[0] == "lit":
        if ops is PY:
            return e[1]
        return z3.BoolVal(e[1]) if isinstance(e[1], bool) else z3.IntVal(e[1])
    if e[0] == "var":
        return env[e[1]]
    if e[0] == "let":
        return ev(e[3], {**env, e[1]: ev(e[2], env, ops)}, ops)
    return ops[e[0]](*(ev(a, env, ops) for a in e[1:]))


# ---------- variables ----------
def values(d):
    if d["type"] == "bool":
        return [False, True]
    if d["type"] == "int":
        return d["values"] if "values" in d else list(range(d["min"], d["max"] + 1))
    raise NotImplementedError(d["type"])


def mk(prefix, decls, suffix=""):
    return {f"{prefix}.{n}": (z3.Bool if d["type"] == "bool" else z3.Int)(f"{prefix}.{n}{suffix}")
            for n, d in decls.items()}


def bounds(prefix, decls, vs):
    return [z3.Or([vs[f"{prefix}.{n}"] == v for v in values(d)])
            for n, d in decls.items() if d["type"] != "bool"]


def assigns(prefix, decls):
    for vals in itertools.product(*(values(d) for d in decls.values())):
        yield {f"{prefix}.{n}": v for n, v in zip(decls, vals)}


def lits(env):
    return {k: z3.BoolVal(v) if isinstance(v, bool) else z3.IntVal(v) for k, v in env.items()}


def concrete(model, vs):
    out = {}
    for k, v in vs.items():
        r = model.eval(v, model_completion=True)
        out[k] = z3.is_true(r) if z3.is_bool(v) else r.as_long()
    return out


def bare(env):
    return {k.split(".", 1)[1]: v for k, v in env.items()}


class Unknown(Exception):
    pass


def solve(cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def shrink(named, background, env):
    """Deletion-based MUS over named constraints."""
    core = dict(named)
    for k in list(core):
        trial = {i: e for i, e in core.items() if i != k}
        if solve(background + [ev(e, env, Z3) for e in trial.values()]) is None:
            core = trial
    return sorted(core)


# ---------- checks ----------
def section(name):
    return {c["id"]: Parser(c["expr"]).parse() for c in M.get(name, [])}


D = section("domain_constraints")
BASE = {**section("obligations"), **section("assumptions")}
GROUPS = {g["id"]: {r["id"]: Parser(r["expr"]).parse() for r in g["readings"]}
          for g in M.get("competing_readings", [])}
PINS = [dict(zip(GROUPS, combo)) for combo in itertools.product(*GROUPS.values())]

X, B, B2 = mk("x", M["inputs"]), mk("b", M["behavior"]), mk("b", M["behavior"], "_alt")
BX = bounds("x", M["inputs"], X)
BB, BB2 = bounds("b", M["behavior"], B), bounds("b", M["behavior"], B2)
DX = BX + [ev(e, X, Z3) for e in D.values()]


def pinned(pin):
    return {**BASE, **{f"{g}:{r}": GROUPS[g][r] for g, r in pin.items()}}


def holds(cs, x, b=None):
    return all(ev(e, {**x, **(b or {})}, PY) for e in cs.values())


def in_types(prefix, decls, env):
    return all(env[f"{prefix}.{n}"] in values(d) for n, d in decls.items())


def run():
    kinds, wits, mus = [], [], []

    def add(kind, verdict, pin, x, **extra):
        if kind_name[kind] not in kinds:
            kinds.append(kind_name[kind])
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": pin, "kind": kind,
                     "expected_verdict": verdict, "input": bare(x), **extra})

    kind_name = {"totality_hole": "totality_hole", "divergence": "divergence",
                 "reading_split": "reading_conflict"}
    consistency, totality = "sat", "total"

    if solve(DX) is None:
        return "unsat", "skipped", ["inconsistent"], [], shrink(D, BX, X)

    for pin in PINS:
        S = pinned(pin)
        zs = [ev(e, {**X, **B}, Z3) for e in S.values()]
        if solve(DX + BB + zs) is None:
            return ("unsat", "hole_found", ["inconsistent"], [],
                    shrink({**D, **S}, BX + BB, {**X, **B}))

    for pin in PINS:
        S = pinned(pin)
        # forall b is expanded over the finite behavior domain.
        none = [z3.Not(z3.And([ev(e, {**X, **lits(b)}, Z3) for e in S.values()]))
                for b in assigns("b", M["behavior"])]
        m = solve(DX + none)
        if m is not None:
            x = concrete(m, X)
            assert in_types("x", M["inputs"], x) and holds(D, x)
            assert not any(holds(S, x, b) for b in assigns("b", M["behavior"]))
            if totality == "total":
                mus = shrink(S, BB, {**lits(x), **B})
            totality = "hole_found"
            add("totality_hole", "totality_hole", pin, x)

        m = solve(DX + BB + BB2 + [ev(e, {**X, **v}, Z3) for e in S.values() for v in (B, B2)]
                  + [z3.Or([B[k] != B2[k] for k in B])])
        if m is not None:
            x, b, b2 = concrete(m, X), concrete(m, B), concrete(m, B2)
            assert in_types("x", M["inputs"], x) and holds(D, x) and b != b2
            assert all(in_types("b", M["behavior"], v) and holds(S, x, v) for v in (b, b2))
            add("divergence", "divergence", pin, x, behavior=bare(b), behavior_alt=bare(b2),
                observer_id="default_identity", observer_values=[bare(b), bare(b2)])

    base = [ev(e, {**X, **B}, Z3) for e in BASE.values()]
    for gid, rs in GROUPS.items():
        for ra, rb in itertools.combinations(rs, 2):
            for acc, rej in ((ra, rb), (rb, ra)):
                m = solve(DX + BB + base + [ev(rs[acc], {**X, **B}, Z3),
                                            z3.Not(ev(rs[rej], {**X, **B}, Z3))])
                if m is None:
                    continue
                x, b = concrete(m, X), concrete(m, B)
                assert in_types("x", M["inputs"], x) and in_types("b", M["behavior"], b)
                assert holds(D, x) and holds(BASE, x, b)
                assert ev(rs[acc], {**x, **b}, PY) and not ev(rs[rej], {**x, **b}, PY)
                add("reading_split", "reading_split", {}, x, behavior=bare(b),
                    competing_group_id=gid, reading_a=ra, reading_b=rb,
                    accepted_by=acc, rejected_by=rej)
                break

    # Exhaustive Python cross-check of the Z3 verdicts, including the negative ones.
    xs = [x for x in assigns("x", M["inputs"]) if holds(D, x)]
    bs = list(assigns("b", M["behavior"]))
    counts = [sum(holds(pinned(p), x, b) for b in bs) for p in PINS for x in xs]
    assert (0 in counts) == (totality == "hole_found")
    assert any(c > 1 for c in counts) == ("divergence" in kinds)
    split = any(holds(BASE, x, b) and len({bool(ev(r, {**x, **b}, PY)) for r in rs.values()}) > 1
                for rs in GROUPS.values() for x in xs for b in bs)
    assert split == ("reading_conflict" in kinds)
    return consistency, totality, kinds, wits, mus


try:
    consistency, totality, kinds, wits, mus = run()
    status = "findings" if kinds else "clean"
except Unknown:
    consistency, totality, kinds, wits, mus = "sat", "skipped", [], [], []
    status = "incomplete"

coverage = M.get("coverage", [])
entries = coverage if isinstance(coverage, list) else [
    v if isinstance(v, dict) else {"status": v} for v in coverage.values()]
unmodeled = any(c.get("status") in {"unmodeled_unsupported", "abstracted"}
                for c in entries + M["clauses"] if isinstance(c, dict))
result = {
    "status": status,
    "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
    "consistency": consistency,
    "totality": totality,
    "finding_kinds": sorted(kinds),
    "full_spec_clean_eligible": status == "clean" and not GROUPS and not unmodeled,
    "mus_ids": mus,
    "checked_witnesses": wits,
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
