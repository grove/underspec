"""Underspecification checks: Z3 search, verified by a concrete evaluator."""
import itertools
import json
import re

import z3

DIGEST = "sha256:fd57026948026545c331528b77de04ca7e24c9a9f94068dd15bfe6e57684760e"
UNSUPPORTED = ("permitted_variations", "competing_readings", "consumer_assumptions", "coverage")


class Unknown(Exception):
    pass


# ---------- parser ----------
TOKEN = re.compile(r"\s*(?:(\d+)|([A-Za-z_]\w*(?:\.\w+)*)|(==|!=|<=|>=|[-+*<>=()\[\],:]))")
CMP = {"==", "!=", "<", "<=", ">", ">="}


def tokenize(s):
    s, pos, out = s.strip(), 0, []
    while pos < len(s):
        m = TOKEN.match(s, pos)
        if not m:
            raise SyntaxError(f"bad token at {pos}: {s!r}")
        out.append(int(m[1]) if m[1] else m[2] or m[3])
        pos = m.end()
    return out + [None]


class Parser:
    def __init__(self, s):
        self.t, self.i = tokenize(s), 0

    def peek(self):
        return self.t[self.i]

    def next(self):
        self.i += 1
        return self.t[self.i - 1]

    def eat(self, tok):
        got = self.next()
        if got != tok:
            raise SyntaxError(f"expected {tok!r}, got {got!r}")

    def parse(self):
        e = self.expr()
        self.eat(None)
        return e

    def expr(self):
        a = self.implies()
        while self.peek() == "iff":
            self.next()
            a = ("iff", a, self.implies())
        return a

    def implies(self):
        a = self.left(("or",), lambda: self.left(("and",), self.neg))
        if self.peek() == "implies":
            self.next()
            return ("implies", a, self.implies())
        return a

    def left(self, ops, sub):
        a = sub()
        while self.peek() in ops:
            a = (self.next(), a, sub())
        return a

    def neg(self):
        if self.peek() == "not":
            self.next()
            return ("not", self.neg())
        a = self.sum()
        if self.peek() in CMP:
            a = (self.next(), a, self.sum())
        return a

    def sum(self):
        return self.left(("+", "-"), lambda: self.left(("*",), self.atom))

    def args(self, close):
        out = []
        while self.peek() != close:
            out.append(self.expr())
            if self.peek() != close:
                self.eat(",")
        self.eat(close)
        return out

    def atom(self):
        t = self.next()
        if type(t) is int:
            return ("lit", t)
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t == "-":
            return ("-", ("lit", 0), self.atom())
        if t == "(":
            e = self.expr()
            self.eat(")")
            return e
        if t == "[":
            return ("list", self.args("]"))
        if t == "if":
            c = self.expr()
            self.eat("then")
            a = self.expr()
            self.eat("else")
            return ("if", c, a, self.expr())
        if t == "let":
            v = self.next()
            self.eat("=")
            a = self.expr()
            self.eat("in")
            return ("let", v, a, self.expr())
        if t in ("forall", "sum"):
            v = self.next()
            self.eat("in")
            s = self.sum()
            self.eat(":")
            return (t, v, s, self.expr())
        if isinstance(t, str) and re.match(r"[A-Za-z_]", t):
            if self.peek() == "(":
                self.next()
                return ("call", t, self.args(")"))
            return ("var", t)
        raise SyntaxError(f"unexpected {t!r}")


# ---------- symbolic evaluation; sequences are (length, slots) ----------
def sym(n, env):
    k = n[0]
    ev = lambda m: sym(m, env)
    if k == "lit":
        return z3.BoolVal(n[1]) if isinstance(n[1], bool) else z3.IntVal(n[1])
    if k == "var":
        return env[n[1]]
    if k == "list":
        return z3.IntVal(len(n[1])), [ev(e) for e in n[1]]
    if k == "if":
        return z3.If(ev(n[1]), ev(n[2]), ev(n[3]))
    if k == "let":
        return sym(n[3], {**env, n[1]: ev(n[2])})
    if k in ("forall", "sum"):
        ln, slots = ev(n[2])
        body = [sym(n[3], {**env, n[1]: e}) for e in slots]
        if k == "forall":
            return z3.And([z3.Implies(i < ln, p) for i, p in enumerate(body)])
        return z3.Sum([z3.IntVal(0)] + [z3.If(i < ln, p, 0) for i, p in enumerate(body)])
    if k == "not":
        return z3.Not(ev(n[1]))
    if k == "call":
        f, a = n[1], [ev(e) for e in n[2]]
        if f in ("min", "max"):
            return z3.If(a[0] <= a[1] if f == "min" else a[0] >= a[1], a[0], a[1])
        if f == "div":
            return a[0] / a[1]
        if f == "mod":
            return a[0] % a[1]
        ln, s = a[0]
        if f == "len":
            return ln
        if f == "contains":
            return z3.Or([z3.And(i < ln, e == a[1]) for i, e in enumerate(s)])
        if f == "distinct":
            return z3.And([z3.Implies(j < ln, s[i] != s[j])
                           for i, j in itertools.combinations(range(len(s)), 2)])
        if f == "get":
            r = a[2]
            for i, e in enumerate(s):
                r = z3.If(z3.And(a[1] == i, i < ln), e, r)
            return r
        raise NotImplementedError(f)
    a, b = ev(n[1]), ev(n[2])
    return {
        "and": lambda: z3.And(a, b), "or": lambda: z3.Or(a, b),
        "implies": lambda: z3.Implies(a, b), "iff": lambda: a == b,
        "==": lambda: a == b, "!=": lambda: a != b, "<": lambda: a < b,
        "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b,
        "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
    }[k]()


# ---------- independent concrete evaluation; sequences are Python lists ----------
def conc(n, env):
    k = n[0]
    ev = lambda m: conc(m, env)
    if k == "lit":
        return n[1]
    if k == "var":
        return env[n[1]]
    if k == "list":
        return [ev(e) for e in n[1]]
    if k == "if":
        return ev(n[2]) if ev(n[1]) else ev(n[3])
    if k == "let":
        return conc(n[3], {**env, n[1]: ev(n[2])})
    if k == "forall":
        return all(conc(n[3], {**env, n[1]: e}) for e in ev(n[2]))
    if k == "sum":
        return sum(conc(n[3], {**env, n[1]: e}) for e in ev(n[2]))
    if k == "not":
        return not ev(n[1])
    if k == "call":
        def mod(a, b):
            return a % abs(b)
        return {
            "min": min, "max": max, "len": len, "mod": mod,
            "div": lambda a, b: (a - mod(a, b)) // b,
            "contains": lambda s, e: e in s,
            "distinct": lambda s: len(set(s)) == len(s),
            "get": lambda s, i, d: s[i] if 0 <= i < len(s) else d,
        }[n[1]](*[ev(e) for e in n[2]])
    a, b = ev(n[1]), ev(n[2])
    return {
        "and": lambda: a and b, "or": lambda: a or b,
        "implies": lambda: (not a) or b, "iff": lambda: a == b,
        "==": lambda: a == b, "!=": lambda: a != b, "<": lambda: a < b,
        "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b,
        "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
    }[k]()


# ---------- model ----------
def check(*cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


class Model:
    def __init__(self, path):
        with open(path) as f:
            m = self.m = json.load(f)
        for key in UNSUPPORTED:
            if m.get(key):
                raise NotImplementedError(f"{path}: {key}")
        self.types = m.get("types", {})
        load = lambda key: {c["id"]: Parser(c["expr"]).parse() for c in m.get(key, [])}
        self.dom = load("domain_constraints")
        self.obl = {**load("obligations"), **load("assumptions")}
        self.obs = load("observers")
        self.X = self.space("x", m["inputs"])
        self.B = self.space("b", m["behavior"])

    def resolve(self, t):
        while t["type"] == "ref":
            t = self.types[t["name"]]
        return t

    def values(self, t):
        t = self.resolve(t)
        if t["type"] == "bool":
            return [False, True]
        if t["type"] == "int":
            return t["values"] if "values" in t else list(range(t["min"], t["max"] + 1))
        if t["type"] == "seq":
            el = self.values(t["of"])
            return [list(p) for n in range(t["max_len"] + 1)
                    for p in itertools.product(el, repeat=n)]
        raise NotImplementedError(t["type"])

    def space(self, prefix, decls):
        names = list(decls)
        return [dict(zip(names, v))
                for v in itertools.product(*(self.values(decls[n]) for n in names))]

    def fresh(self, t, name):
        """Symbolic value and its type constraints."""
        t = self.resolve(t)
        if t["type"] == "bool":
            return z3.Bool(name), []
        if t["type"] == "int":
            v = z3.Int(name)
            return v, [z3.Or([v == c for c in self.values(t)])]
        ln, slots, cs = z3.Int(name + ".len"), [], []
        cs.append(z3.And(ln >= 0, ln <= t["max_len"]))
        for i in range(t["max_len"]):
            e, ec = self.fresh(t["of"], f"{name}.{i}")
            slots.append(e)
            cs += ec
        return (ln, slots), cs

    def symbols(self, decls, prefix, tag=""):
        env, cs = {}, []
        for n, t in decls.items():
            env[f"{prefix}.{n}"], c = self.fresh(t, f"{prefix}{tag}.{n}")
            cs += c
        return env, cs


def const(v):
    if isinstance(v, list):
        return z3.IntVal(len(v)), [const(e) for e in v]
    return z3.BoolVal(v) if isinstance(v, bool) else z3.IntVal(v)


def value(model, v):
    if isinstance(v, tuple):
        n = model.eval(v[0], model_completion=True).as_long()
        return [value(model, e) for e in v[1][:n]]
    r = model.eval(v, model_completion=True)
    return z3.is_true(r) if z3.is_bool(r) else r.as_long()


def decode(model, env):
    return {k.split(".", 1)[1]: value(model, v) for k, v in env.items()}


def pre(prefix, d, f=lambda v: v):
    return {f"{prefix}.{k}": f(v) for k, v in d.items()}


def minimize(ids, unsat):
    core = list(ids)
    for i in ids:
        trial = [j for j in core if j != i]
        if unsat(trial):
            core = trial
    assert unsat(core) and all(not unsat([j for j in core if j != i]) for i in core)
    return sorted(core)


def analyse(path):
    M = Model(path)
    x, xt = M.symbols(M.m["inputs"], "x")
    b, bt = M.symbols(M.m["behavior"], "b")
    b2, b2t = M.symbols(M.m["behavior"], "b", "_alt")
    D = [sym(e, x) for e in M.dom.values()]
    S = lambda env: [sym(e, {**x, **env}) for e in M.obl.values()]

    cD = lambda xi: all(conc(e, pre("x", xi)) for e in M.dom.values())
    cS = lambda xi, bi: all(conc(e, {**pre("x", xi), **pre("b", bi)}) for e in M.obl.values())
    admissible = [(xi, [bi for bi in M.B if cS(xi, bi)]) for xi in M.X if cD(xi)]

    kinds, wits, mus = [], [], []

    def witness(kind, verdict, **kw):
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                     "expected_verdict": verdict, **kw})

    def result(consistency, totality):
        return {"consistency": consistency, "totality": totality, "finding_kinds": kinds,
                "mus_ids": mus, "checked_witnesses": wits}

    if check(*xt, *D) is None:
        assert not admissible
        kinds.append("inconsistent")
        mus = minimize(M.dom, lambda ids: check(*xt, *[sym(M.dom[i], x) for i in ids]) is None)
        return result("unsat", "skipped")

    if check(*xt, *bt, *D, *S(b)) is None:
        assert not any(bs for _, bs in admissible)
        kinds.append("inconsistent")
        everything = {**M.dom, **M.obl}
        mus = minimize(everything, lambda ids: check(
            *xt, *bt, *[sym(everything[i], {**x, **b}) for i in ids]) is None)
        return result("unsat", "hole_found")
    assert any(bs for _, bs in admissible)

    # Universal over b is expanded over its finite domain, so the query is quantifier-free.
    hole = check(*xt, *D, *[z3.Not(z3.And(S(pre("b", bi, const)))) for bi in M.B])
    assert (hole is not None) == any(not bs for _, bs in admissible)
    if hole is not None:
        xi = decode(hole, x)
        assert cD(xi) and not any(cS(xi, bi) for bi in M.B)
        kinds.append("totality_hole")
        witness("totality_hole", "totality_hole", input=xi)
        fixed = pre("x", xi, const)
        mus = minimize(M.obl, lambda ids: check(
            *bt, *[sym(M.obl[i], {**fixed, **b}) for i in ids]) is None)

    for oid, expr in (M.obs or {"default_identity": None}).items():
        if expr is None:
            observe = lambda xi, bi: bi
            differ = z3.Or([z3.Not(equal(b[k], b2[k])) for k in b])
        else:
            observe = lambda xi, bi: conc(expr, {**pre("x", xi), **pre("b", bi)})
            differ = sym(expr, {**x, **b}) != sym(expr, {**x, **b2})
        m = check(*xt, *bt, *b2t, *D, *S(b), *S(b2), differ)
        brute = any(observe(xi, p) != observe(xi, q)
                    for xi, bs in admissible for p, q in itertools.combinations(bs, 2))
        assert (m is not None) == brute
        if m is None:
            continue
        xi, p, q = decode(m, x), decode(m, b), decode(m, b2)
        va, vb = observe(xi, p), observe(xi, q)
        assert xi in M.X and p in M.B and q in M.B
        assert cD(xi) and cS(xi, p) and cS(xi, q) and va != vb
        if "divergence" not in kinds:
            kinds.append("divergence")
        witness("divergence", "divergence", input=xi, behavior=p, behavior_alt=q,
                observer_id=oid, observer_values=[va, vb])
    return result("sat", "hole_found" if hole is not None else "total")


def equal(a, b):
    if not isinstance(a, tuple):
        return a == b
    return z3.And(a[0] == b[0], *[z3.Implies(i < a[0], equal(p, q))
                                  for i, (p, q) in enumerate(zip(a[1], b[1]))])


def main():
    try:
        r = analyse("model.json")
        code = 10 if r["finding_kinds"] else 0
    except Unknown:
        r = {"consistency": None, "totality": None, "finding_kinds": [],
             "mus_ids": [], "checked_witnesses": []}
        code = 20
    try:
        rev = analyse("revision.json")
        rev_code = 10 if rev["finding_kinds"] else 0
    except Unknown:
        rev, rev_code = None, 20
    status = {0: "clean", 10: "findings", 20: "incomplete"}[code]
    with open("model.json") as f:
        clauses = json.load(f)["clauses"]
    eligible = status == "clean" and not any(
        c.get("status") in ("unmodeled_unsupported", "abstracted") for c in clauses)
    out = {"status": status, "exit_code": code, "consistency": r["consistency"],
           "totality": r["totality"], "finding_kinds": r["finding_kinds"],
           "full_spec_clean_eligible": eligible, "mus_ids": r["mus_ids"],
           "checked_witnesses": r["checked_witnesses"], "revision_exit_code": rev_code}
    with open("result.json", "w") as f:
        json.dump(out, f, indent=2)
        f.write("\n")
    print("revision:", json.dumps(rev))


if __name__ == "__main__":
    main()
