"""Check model.json and revision.json with Z3; write result.json."""
import itertools
import json
import re
from z3 import (And, BoolVal, If, Implies, Int, IntVal, Not, Or, Solver, Sum,
                sat, unknown)

DIGEST = "sha256:fd57026948026545c331528b77de04ca7e24c9a9f94068dd15bfe6e57684760e"
UNSUPPORTED = ("domain_constraints", "assumptions", "permitted_variations",
               "competing_readings", "consumer_assumptions", "coverage")


class SolverUnknown(Exception):
    pass


# ---------- parser: text -> nested tuples ----------
TOKEN = re.compile(r"\s*(?:(\d+)|([A-Za-z_][\w.]*)|(==|!=|<=|>=|[-+*<>()\[\],:]))")
LEVELS = [("iff",), ("implies",), ("or",), ("and",), None,
          ("==", "!=", "<", "<=", ">", ">="), ("+", "-"), ("*",)]


class Parser:
    def __init__(self, text):
        self.toks, pos, text = [], 0, text.rstrip()
        while pos < len(text):
            m = TOKEN.match(text, pos)
            if not m:
                raise SyntaxError(text[pos:])
            self.toks.append(m.group().strip())
            pos = m.end()
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self, want=None):
        t = self.peek()
        if t is None or (want and t != want):
            raise SyntaxError(f"expected {want}, got {t}")
        self.i += 1
        return t

    def parse(self):
        e = self.level(0)
        if self.peek() is not None:
            raise SyntaxError(f"trailing {self.peek()}")
        return e

    def level(self, n):
        if n == len(LEVELS):
            return self.atom()
        ops = LEVELS[n]
        if ops is None:
            if self.peek() == "not":
                self.next()
                return ("not", self.level(n))
            return self.level(n + 1)
        left = self.level(n + 1)
        while self.peek() in ops:
            op = self.next()
            right = self.level(n if op == "implies" else n + 1)
            left = (op, left, right)
        return left

    def items(self, end):
        out = []
        while self.peek() != end:
            out.append(self.level(0))
            if self.peek() != end:
                self.next(",")
        self.next(end)
        return out

    def atom(self):
        t = self.next()
        if t.isdigit():
            return ("lit", int(t))
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t == "(":
            e = self.level(0)
            self.next(")")
            return e
        if t == "[":
            return ("list", *self.items("]"))
        if t == "if":
            c = self.level(0)
            self.next("then")
            a = self.level(0)
            self.next("else")
            return ("if", c, a, self.level(0))
        if t in ("forall", "sum"):
            var = self.next()
            self.next("in")
            seq = self.level(LEVELS.index(("+", "-")))
            self.next(":")
            return (t, var, seq, self.level(0))
        if self.peek() == "(":
            self.next()
            return ("call", t, *self.items(")"))
        if not re.match(r"[A-Za-z_]", t):
            raise SyntaxError(t)
        return ("var", t)


# ---------- symbolic evaluator; a sequence is (length, slots) ----------
def sym(e, env):
    k = e[0]
    if k == "lit":
        return BoolVal(e[1]) if isinstance(e[1], bool) else IntVal(e[1])
    if k == "var":
        return env[e[1]]
    if k == "list":
        return IntVal(len(e) - 1), [sym(a, env) for a in e[1:]]
    if k == "not":
        return Not(sym(e[1], env))
    if k == "if":
        return If(*(sym(a, env) for a in e[1:]))
    if k in ("forall", "sum"):
        n, slots = sym(e[2], env)
        body = [(i < n, sym(e[3], {**env, e[1]: s})) for i, s in enumerate(slots)]
        if k == "forall":
            return And([Implies(g, b) for g, b in body])
        return Sum([If(g, b, 0) for g, b in body])
    if k == "call":
        f, args = e[1], [sym(a, env) for a in e[2:]]
        n, slots = args[0]
        if f == "len":
            return n
        if f == "contains":
            return Or([And(i < n, s == args[1]) for i, s in enumerate(slots)])
        if f == "distinct":
            return And([Implies(j < n, slots[i] != slots[j])
                        for i, j in itertools.combinations(range(len(slots)), 2)])
        if f == "get":
            out = args[2]
            for i, s in enumerate(slots):
                out = If(And(args[1] == i, i < n), s, out)
            return out
        raise NotImplementedError(f)
    a, b = sym(e[1], env), sym(e[2], env)
    return {"and": lambda: And(a, b), "or": lambda: Or(a, b),
            "implies": lambda: Implies(a, b), "iff": lambda: a == b,
            "==": lambda: a == b, "!=": lambda: a != b, "<": lambda: a < b,
            "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b,
            "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b}[k]()


# ---------- independent concrete evaluator ----------
def conc(e, env):
    k = e[0]
    if k == "lit":
        return e[1]
    if k == "var":
        return env[e[1]]
    if k == "list":
        return [conc(a, env) for a in e[1:]]
    if k == "not":
        return not conc(e[1], env)
    if k == "if":
        return conc(e[2] if conc(e[1], env) else e[3], env)
    if k in ("forall", "sum"):
        vals = [conc(e[3], {**env, e[1]: v}) for v in conc(e[2], env)]
        return all(vals) if k == "forall" else sum(vals)
    if k == "call":
        a = [conc(v, env) for v in e[2:]]
        return {"len": lambda: len(a[0]), "contains": lambda: a[1] in a[0],
                "distinct": lambda: len(set(a[0])) == len(a[0]),
                "get": lambda: a[0][a[1]] if 0 <= a[1] < len(a[0]) else a[2]}[e[1]]()
    a, b = conc(e[1], env), conc(e[2], env)
    return {"and": lambda: a and b, "or": lambda: a or b,
            "implies": lambda: not a or b, "iff": lambda: a == b,
            "==": lambda: a == b, "!=": lambda: a != b, "<": lambda: a < b,
            "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b,
            "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b}[k]()


# ---------- model ----------
class Model:
    def __init__(self, path):
        with open(path) as f:
            self.m = json.load(f)
        present = [k for k in UNSUPPORTED if self.m.get(k)]
        if present or any("status" in c for c in self.m["clauses"]):
            raise NotImplementedError(f"{path}: unsupported sections {present}")
        self.obl = {o["id"]: Parser(o["expr"]).parse() for o in self.m["obligations"]}
        self.obs = {o["id"]: Parser(o["expr"]).parse() for o in self.m["observers"]}

    def resolve(self, t):
        return self.resolve(self.m["types"][t["name"]]) if t["type"] == "ref" else t

    def ints(self, t):
        if t["type"] != "int":
            raise NotImplementedError(t["type"])
        return t["values"] if "values" in t else list(range(t["min"], t["max"] + 1))

    def values(self, t):
        t = self.resolve(t)
        if t["type"] == "seq":
            elems = self.values(t["of"])
            return [list(p) for n in range(t["max_len"] + 1)
                    for p in itertools.product(elems, repeat=n)]
        return self.ints(t)

    def all(self, section):
        d = self.m[section]
        return [dict(zip(d, vs)) for vs in
                itertools.product(*(self.values(t) for t in d.values()))]

    def symbols(self, section, prefix, tag=""):
        """Return (environment, type constraints) for fresh symbolic variables."""
        env, typ = {}, []
        for name, t in self.m[section].items():
            t, base = self.resolve(t), f"{prefix}.{name}{tag}"
            if t["type"] == "seq":
                n = Int(base + "#len")
                slots = [Int(f"{base}#{i}") for i in range(t["max_len"])]
                dom = self.ints(self.resolve(t["of"]))
                typ += [n >= 0, n <= t["max_len"]]
                typ += [Or([s == v for v in dom]) for s in slots]
                env[f"{prefix}.{name}"] = (n, slots)
            else:
                v = Int(base)
                typ.append(Or([v == c for c in self.ints(t)]))
                env[f"{prefix}.{name}"] = v
        return env, typ


def env_of(prefix, vals):
    return {f"{prefix}.{k}": v for k, v in vals.items()}


def lift(env):
    return {k: (IntVal(len(v)), [IntVal(i) for i in v]) if isinstance(v, list)
            else IntVal(v) for k, v in env.items()}


def decode(z3model, env):
    def ev(t):
        return z3model.eval(t, model_completion=True).as_long()
    return {k.split(".", 1)[1]: [ev(s) for s in v[1][:ev(v[0])]]
            if isinstance(v, tuple) else ev(v) for k, v in env.items()}


def solve(constraints):
    s = Solver()
    s.add(*constraints)
    r = s.check()
    if r == unknown:
        raise SolverUnknown(s.reason_unknown())
    return s.model() if r == sat else None


def mus(background, named):
    """Deletion-based minimization of an unsatisfiable set of named constraints."""
    core = dict(named)
    assert solve(background + list(core.values())) is None
    for cid in list(core):
        rest = [c for k, c in core.items() if k != cid]
        if solve(background + rest) is None:
            del core[cid]
    return sorted(core)


def check(path):
    m = Model(path)
    x, tx = m.symbols("inputs", "x")
    b, tb = m.symbols("behavior", "b")
    b2, tb2 = m.symbols("behavior", "b", "_alt")

    def named(env):
        return {k: sym(e, env) for k, e in m.obl.items()}

    def admissible(xv, bv):
        env = {**env_of("x", xv), **env_of("b", bv)}
        return all(conc(e, env) for e in m.obl.values())

    def observe(oid, xv, bv):
        return conc(m.obs[oid], {**env_of("x", xv), **env_of("b", bv)})

    def witness(kind, **fields):
        witnesses.append({"schema_version": "underspec.witness/v1",
                          "witness_id": f"w{len(witnesses) + 1}", "kind": kind,
                          "expected_verdict": kind, "model_ast_digest": DIGEST,
                          "reading_pin": {}, **fields})

    kinds, core, witnesses = [], [], []
    xs, bs = m.all("inputs"), m.all("behavior")
    table = {i: [bv for bv in bs if admissible(xv, bv)] for i, xv in enumerate(xs)}

    if solve(tx) is None:
        return "unsat", "skipped", ["inconsistent"], [], []
    s1 = named({**x, **b})
    consistent = solve(tx + tb + list(s1.values())) is not None
    assert consistent == any(table.values())
    if not consistent:
        return "unsat", "hole_found", ["inconsistent"], mus(tx + tb, s1), []

    # The behavior domain is finite, so "forall b" is expanded exactly.
    hole = solve(tx + [Not(And(list(named({**x, **lift(env_of("b", bv))}).values())))
                       for bv in bs])
    assert (hole is not None) == any(not v for v in table.values())
    totality = "total"
    if hole is not None:
        totality, xv = "hole_found", decode(hole, x)
        assert xv in xs and not any(admissible(xv, bv) for bv in bs)
        kinds.append("totality_hole")
        core = mus(tb, named({**lift(env_of("x", xv)), **b}))
        witness("totality_hole", input=xv)

    s2 = list(named({**x, **b2}).values())
    for oid, e in m.obs.items():
        div = solve(tx + tb + tb2 + list(s1.values()) + s2 +
                    [sym(e, {**x, **b}) != sym(e, {**x, **b2})])
        assert (div is not None) == any(
            len({observe(oid, xs[i], bv) for bv in v}) > 1 for i, v in table.items())
        if div is None:
            continue
        xv, bv, bv2 = decode(div, x), decode(div, b), decode(div, b2)
        va, vb = observe(oid, xv, bv), observe(oid, xv, bv2)
        assert xv in xs and bv in bs and bv2 in bs
        assert admissible(xv, bv) and admissible(xv, bv2) and va != vb
        if "divergence" not in kinds:
            kinds.append("divergence")
        witness("divergence", input=xv, behavior=bv, behavior_alt=bv2,
                observer_id=oid, observer_values=[va, vb])
    return "sat", totality, kinds, core, witnesses


def main():
    incomplete = False
    try:
        consistency, totality, kinds, core, witnesses = check("model.json")
    except SolverUnknown:
        # Undecided: null rather than claiming a verdict.
        incomplete = True
        consistency, totality, kinds, core, witnesses = None, None, [], [], []
    try:
        rev = check("revision.json")
        print("revision:", rev)
        revision_exit = 10 if rev[2] else 0
    except SolverUnknown:
        revision_exit = 20
    result = {
        "status": "incomplete" if incomplete else "findings" if kinds else "clean",
        "exit_code": 20 if incomplete else 10 if kinds else 0,
        "consistency": consistency,
        "totality": totality,
        "finding_kinds": kinds,
        "full_spec_clean_eligible": not kinds and not incomplete,
        "mus_ids": core,
        "checked_witnesses": witnesses,
        "revision_exit_code": revision_exit,
    }
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
