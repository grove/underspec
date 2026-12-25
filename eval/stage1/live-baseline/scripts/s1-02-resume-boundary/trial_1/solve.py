"""Verify model.json / revision.json with Z3; re-check results with a concrete evaluator."""
import json
import re
from itertools import product
from z3 import (And, Bool, BoolVal, If, Implies, Int, IntVal, Not, Or, Solver, Sum,
                sat, unknown, is_true)

DIGEST = "sha256:fd57026948026545c331528b77de04ca7e24c9a9f94068dd15bfe6e57684760e"


class Unknown(Exception):
    pass


# ---------- parser ----------
TOKEN = re.compile(r"\s*(?:(\d+)|([A-Za-z_]\w*(?:\.\w+)*)|(==|!=|<=|>=|[-+*<>=()\[\],:]))")


class Parser:
    def __init__(self, text):
        self.toks, pos, text = [], 0, text.strip()
        while pos < len(text):
            m = TOKEN.match(text, pos)
            if not m:
                raise SyntaxError(f"bad token at {pos}: {text}")
            self.toks.append(m.group(m.lastindex))
            pos = m.end()
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self):
        self.i += 1
        return self.toks[self.i - 1]

    def accept(self, *ts):
        return self.next() if self.peek() in ts else None

    def expect(self, t):
        if self.peek() != t:
            raise SyntaxError(f"expected {t}, got {self.peek()}")
        self.i += 1

    def parse(self):
        e = self.expr()
        if self.peek() is not None:
            raise SyntaxError(f"trailing {self.peek()}")
        return e

    def expr(self):
        a = self.implies()
        while self.accept("iff"):
            a = ("==", a, self.implies())
        return a

    def implies(self):
        a = self.left(0)
        return ("implies", a, self.implies()) if self.accept("implies") else a

    LEVELS = [("or",), ("and",), None, ("==", "!=", "<", "<=", ">", ">="), ("+", "-"), ("*",)]

    def left(self, n):
        if n == len(self.LEVELS):
            return self.atom()
        if self.LEVELS[n] is None:
            return ("not", self.left(n)) if self.accept("not") else self.left(n + 1)
        a = self.left(n + 1)
        while op := self.accept(*self.LEVELS[n]):
            a = (op, a, self.left(n + 1))
        return a

    def args(self, end):
        out = []
        if self.accept(end):
            return out
        while True:
            out.append(self.expr())
            if self.accept(end):
                return out
            self.expect(",")

    def atom(self):
        t = self.next()
        if t == "(":
            e = self.expr()
            self.expect(")")
            return e
        if t == "[":
            return ("list", *self.args("]"))
        if t == "-":
            return ("-", ("lit", 0), self.atom())
        if t == "not":
            return ("not", self.left(2))
        if t.isdigit():
            return ("lit", int(t))
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t == "if":
            c = self.expr()
            self.expect("then")
            a = self.expr()
            self.expect("else")
            return ("if", c, a, self.expr())
        if t == "let":
            v = self.next()
            self.expect("=")
            e = self.expr()
            self.expect("in")
            return ("let", v, e, self.expr())
        if t in ("forall", "sum"):
            v = self.next()
            self.expect("in")
            s = self.expr()
            self.expect(":")
            return (t, v, s, self.expr())
        if self.accept("("):
            return (t, *self.args(")"))
        if not re.match(r"[A-Za-z_]", t):
            raise SyntaxError(f"unexpected {t}")
        return ("var", t)


# ---------- Z3 backend; a sequence is (length, [elements]) ----------
def lift(v):
    if isinstance(v, bool):
        return BoolVal(v)
    if isinstance(v, int):
        return IntVal(v)
    if isinstance(v, list):
        return (IntVal(len(v)), [lift(e) for e in v])
    raise NotImplementedError(f"value {v!r}")


def ediv(a, b):
    q = a // abs(b)
    return q if b > 0 else -q


def seq_eq(a, b):
    n = min(len(a[1]), len(b[1]))
    return And(a[0] == b[0], a[0] <= n,
               *[Implies(i < a[0], a[1][i] == b[1][i]) for i in range(n)])


def sym(e, env):
    op = e[0]
    if op == "lit":
        return lift(e[1])
    if op == "var":
        return env[e[1]]
    if op == "let":
        return sym(e[3], {**env, e[1]: sym(e[2], env)})
    if op in ("forall", "sum"):
        n, xs = sym(e[2], env)
        body = [sym(e[3], {**env, e[1]: x}) for x in xs]
        if op == "forall":
            return And(*[Implies(i < n, b) for i, b in enumerate(body)], BoolVal(True))
        return Sum([IntVal(0)] + [If(i < n, b, IntVal(0)) for i, b in enumerate(body)])
    a = [sym(c, env) for c in e[1:]]
    if op == "list":
        return (IntVal(len(a)), a)
    if op == "len":
        return a[0][0]
    if op == "contains":
        return Or(BoolVal(False), *[And(i < a[0][0], x == a[1]) for i, x in enumerate(a[0][1])])
    if op == "distinct":
        n, xs = a[0]
        return And(BoolVal(True), *[Implies(j < n, xs[i] != xs[j])
                                    for j in range(len(xs)) for i in range(j)])
    if op == "get":
        r = a[2]
        for i, x in enumerate(a[0][1]):
            r = If(And(a[1] == i, i < a[0][0]), x, r)
        return r
    if op in ("==", "!="):
        eq = seq_eq(*a) if isinstance(a[0], tuple) else a[0] == a[1]
        return eq if op == "==" else Not(eq)
    return {
        "and": lambda: And(*a), "or": lambda: Or(*a), "not": lambda: Not(a[0]),
        "implies": lambda: Implies(*a), "if": lambda: If(*a),
        "<": lambda: a[0] < a[1], "<=": lambda: a[0] <= a[1],
        ">": lambda: a[0] > a[1], ">=": lambda: a[0] >= a[1],
        "+": lambda: a[0] + a[1], "-": lambda: a[0] - a[1], "*": lambda: a[0] * a[1],
        "min": lambda: If(a[0] <= a[1], a[0], a[1]),
        "max": lambda: If(a[0] >= a[1], a[0], a[1]),
        "div": lambda: a[0] / a[1], "mod": lambda: a[0] % a[1],
    }[op]()


# ---------- independent concrete evaluator ----------
def conc(e, env):
    op = e[0]
    r = lambda k: conc(e[k], env)
    if op == "lit":
        return e[1]
    if op == "var":
        return env[e[1]]
    if op == "let":
        return conc(e[3], {**env, e[1]: r(2)})
    if op == "forall":
        return all(conc(e[3], {**env, e[1]: v}) for v in r(2))
    if op == "sum":
        return sum(conc(e[3], {**env, e[1]: v}) for v in r(2))
    if op == "if":
        return r(2) if r(1) else r(3)
    if op == "and":
        return r(1) and r(2)
    if op == "or":
        return r(1) or r(2)
    if op == "implies":
        return (not r(1)) or r(2)
    a = [conc(c, env) for c in e[1:]]
    return {
        "list": lambda: a, "not": lambda: not a[0], "len": lambda: len(a[0]),
        "contains": lambda: a[1] in a[0], "distinct": lambda: len(set(a[0])) == len(a[0]),
        "get": lambda: a[0][a[1]] if 0 <= a[1] < len(a[0]) else a[2],
        "==": lambda: a[0] == a[1], "!=": lambda: a[0] != a[1],
        "<": lambda: a[0] < a[1], "<=": lambda: a[0] <= a[1],
        ">": lambda: a[0] > a[1], ">=": lambda: a[0] >= a[1],
        "+": lambda: a[0] + a[1], "-": lambda: a[0] - a[1], "*": lambda: a[0] * a[1],
        "min": lambda: min(a), "max": lambda: max(a),
        "div": lambda: ediv(*a), "mod": lambda: a[0] - a[1] * ediv(*a),
    }[op]()


# ---------- model ----------
def solve(*cs):
    s = Solver()
    s.set("timeout", 60000)
    s.add(*cs)
    r = s.check()
    if r == unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == sat else None


class Model:
    def __init__(self, path):
        with open(path) as f:
            self.m = m = json.load(f)
        # Absent from both input files; refuse rather than silently skip them.
        for k in ("permitted_variations", "competing_readings", "consumer_assumptions"):
            if m.get(k):
                raise NotImplementedError(f"{path}: {k}")
        self.xt = {k: self.resolve(t) for k, t in m["inputs"].items()}
        self.bt = {k: self.resolve(t) for k, t in m["behavior"].items()}
        parse = lambda key: {c["id"]: Parser(c["expr"]).parse() for c in m.get(key, [])}
        self.dom = parse("domain_constraints")
        self.obl = {**parse("obligations"), **parse("assumptions")}
        self.obs = parse("observers")
        self.x, self.xwf = self.declare("x", self.xt)
        self.b, self.bwf = self.declare("b", self.bt)
        self.b2, self.b2wf = self.declare("b_alt", self.bt)

    def resolve(self, t):
        while t["type"] == "ref":
            t = self.m["types"][t["name"]]
        return {**t, "of": self.resolve(t["of"])} if t["type"] == "seq" else t

    def values(self, t):
        if t["type"] == "bool":
            return [False, True]
        if t["type"] == "int":
            return list(t["values"]) if "values" in t else list(range(t["min"], t["max"] + 1))
        if t["type"] == "seq":
            vs = self.values(t["of"])
            return [list(p) for n in range(t["max_len"] + 1) for p in product(vs, repeat=n)]
        raise NotImplementedError(t["type"])

    def declare(self, prefix, types):
        out, wf = {}, []

        def scalar(name, t):
            if t["type"] == "bool":
                return Bool(name)
            v = Int(name)
            wf.append(Or(*[v == c for c in self.values(t)]))
            return v

        for k, t in types.items():
            name = f"{prefix}.{k}"
            if t["type"] == "seq":
                n = Int(name + ".len")
                wf.append(And(n >= 0, n <= t["max_len"]))
                out[k] = (n, [scalar(f"{name}[{i}]", t["of"]) for i in range(t["max_len"])])
            else:
                out[k] = scalar(name, t)
        return out, wf

    @staticmethod
    def env(x, b=None):
        return {**{f"x.{k}": v for k, v in x.items()},
                **{f"b.{k}": v for k, v in (b or {}).items()}}

    def D(self):
        return self.xwf + [sym(e, self.env(self.x)) for e in self.dom.values()]

    def S(self, x, b):
        return [sym(e, self.env(x, b)) for e in self.obl.values()]

    def all_of(self, types):
        for vs in product(*[self.values(t) for t in types.values()]):
            yield dict(zip(types, vs))

    @staticmethod
    def extract(model, vars_):
        def val(v):
            r = model.eval(v, model_completion=True)
            return r.as_long() if r.sort().name() == "Int" else is_true(r)
        return {k: [val(e) for e in v[1][:val(v[0])]] if isinstance(v, tuple) else val(v)
                for k, v in vars_.items()}

    def inD(self, x):
        return all(conc(e, self.env(x)) for e in self.dom.values())

    def inS(self, x, b):
        return all(conc(e, self.env(x, b)) for e in self.obl.values())

    def observe(self, oid, x, b):
        return b if oid == "default_identity" else conc(self.obs[oid], self.env(x, b))


def mus(base, named):
    ids = sorted(named)
    assert solve(*base, *[named[i] for i in ids]) is None
    for i in list(ids):
        rest = [j for j in ids if j != i]
        if solve(*base, *[named[j] for j in rest]) is None:
            ids = rest
    for i in ids:
        assert solve(*base, *[named[j] for j in ids if j != i]) is not None
    return ids


def verify(M, w):
    x = w["input"]
    assert x in list(M.all_of(M.xt)) and M.inD(x)
    behaviors = list(M.all_of(M.bt))
    if w["kind"] == "totality_hole":
        assert not any(M.inS(x, b) for b in behaviors)
        return
    b, b2 = w["behavior"], w["behavior_alt"]
    assert b in behaviors and b2 in behaviors and M.inS(x, b) and M.inS(x, b2)
    vals = [M.observe(w["observer_id"], x, c) for c in (b, b2)]
    assert vals == w["observer_values"] and vals[0] != vals[1]


def check(path):
    M = Model(path)
    kinds, wits, core, diverging = [], [], [], set()
    D, S = M.D(), M.S(M.x, M.b)
    clause_ok = all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                    for c in M.m.get("clauses", []) + M.m.get("coverage", []))

    def witness(kind, **kw):
        w = {"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
             "kind": kind, "expected_verdict": kind, "model_ast_digest": DIGEST,
             "reading_pin": {}, **kw}
        verify(M, w)
        wits.append(w)

    named_dom = {i: sym(e, M.env(M.x)) for i, e in M.dom.items()}
    if solve(*D) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        core = mus(M.xwf, named_dom)
    elif solve(*D, *M.bwf, *S) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        core = mus(M.xwf + M.bwf, {**named_dom, **dict(zip(M.obl, S))})
    else:
        consistency, totality = "sat", "total"
        # The finite "forall b" is expanded over every concrete behavior.
        none = [Not(And(*M.S(M.x, {k: lift(v) for k, v in b.items()}), BoolVal(True)))
                for b in M.all_of(M.bt)]
        if (m := solve(*D, *none)) is not None:
            totality = "hole_found"
            kinds.append("totality_hole")
            hx = M.extract(m, M.x)
            witness("totality_hole", input=hx)
            fixed = M.S({k: lift(v) for k, v in hx.items()}, M.b)
            core = mus(M.bwf, dict(zip(M.obl, fixed)))
        for oid in M.obs or ["default_identity"]:
            if oid == "default_identity":
                differ = Or(*[Not(seq_eq(M.b[k], M.b2[k]) if isinstance(M.b[k], tuple)
                                  else M.b[k] == M.b2[k]) for k in M.b])
            else:
                differ = sym(("!=", ("var", "o1"), ("var", "o2")),
                             {"o1": sym(M.obs[oid], M.env(M.x, M.b)),
                              "o2": sym(M.obs[oid], M.env(M.x, M.b2))})
            m = solve(*D, *M.bwf, *M.b2wf, *S, *M.S(M.x, M.b2), differ)
            if m is not None:
                diverging.add(oid)
                if "divergence" not in kinds:
                    kinds.append("divergence")
                x, b, b2 = (M.extract(m, v) for v in (M.x, M.b, M.b2))
                witness("divergence", input=x, behavior=b, behavior_alt=b2, observer_id=oid,
                        observer_values=[M.observe(oid, x, b), M.observe(oid, x, b2)])

    # Exhaustive cross-check of the Z3 verdicts.
    adm = [(x, [b for b in M.all_of(M.bt) if M.inS(x, b)]) for x in M.all_of(M.xt) if M.inD(x)]
    assert (consistency == "sat") == any(bs for _, bs in adm)
    if consistency == "sat":
        assert (totality == "total") == all(bs for _, bs in adm)
        assert diverging == {o for o in M.obs or ["default_identity"] for x, bs in adm
                             if any(M.observe(o, x, b) != M.observe(o, x, bs[0]) for b in bs)}
    for x, bs in adm:
        print(path, x, [(b, {o: M.observe(o, x, b) for o in M.obs}) for b in bs])

    return {"status": "findings" if kinds else "clean", "exit_code": 10 if kinds else 0,
            "consistency": consistency, "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": clause_ok and not kinds,
            "mus_ids": sorted(core), "checked_witnesses": wits}


def main():
    try:
        result = check("model.json")
    except Unknown:
        result = {"status": "incomplete", "exit_code": 20, "consistency": "sat",
                  "totality": "skipped", "finding_kinds": [], "full_spec_clean_eligible": False,
                  "mus_ids": [], "checked_witnesses": []}
    try:
        result["revision_exit_code"] = check("revision.json")["exit_code"]
    except Unknown:
        result["revision_exit_code"] = 20
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
