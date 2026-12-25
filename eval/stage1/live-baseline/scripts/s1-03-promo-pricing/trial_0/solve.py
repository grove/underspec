"""Verify model.json with Z3; witnesses are re-checked by a solver-free evaluator."""
import itertools
import json
import re
import z3

DIGEST = "sha256:a1f621754565599d121360783313155300e0709fea99176c994d72bab9567a70"
M = json.load(open("model.json"))
for key in ("domain_constraints", "assumptions", "observers", "permitted_variations",
            "consumer_assumptions"):
    if M.get(key):
        raise NotImplementedError(f"model section not supported: {key}")


# --- parser: expression text -> tuple AST ---
class Parser:
    LEVELS = [("iff",), ("implies",), ("or",), ("and",),
              ("==", "!=", "<=", ">=", "<", ">"), ("+", "-"), ("*",)]

    def __init__(self, text):
        pat = r"\s*(\d+|[A-Za-z_][\w.]*|==|!=|<=|>=|[-+*<>=(),])"
        self.toks, pos, text = [], 0, text.strip()
        while pos < len(text):
            m = re.compile(pat).match(text, pos)
            if not m:
                raise SyntaxError(text[pos:])
            self.toks.append(m[1])
            pos = m.end()
        self.toks.append(None)
        self.i = 0

    def take(self, want=None):
        t = self.toks[self.i]
        if want and t != want:
            raise SyntaxError(f"expected {want}, got {t}")
        self.i += 1
        return t

    def parse(self):
        e = self.expr()
        if self.toks[self.i] is not None:
            raise SyntaxError(f"trailing {self.toks[self.i]}")
        return e

    def expr(self, lvl=0):
        t = self.toks[self.i]
        if t == "let":
            self.take()
            name = self.take()
            self.take("=")
            val = self.expr()
            self.take("in")
            return ("let", name, val, self.expr())
        if t == "if":
            self.take()
            c = self.expr()
            self.take("then")
            a = self.expr()
            self.take("else")
            return ("if", c, a, self.expr())
        if lvl == len(self.LEVELS):
            return self.atom()
        if lvl == 4 and t == "not":
            self.take()
            return ("not", self.expr(4))
        left = self.expr(lvl + 1)
        while self.toks[self.i] in self.LEVELS[lvl]:
            op = self.take()
            left = (op, left, self.expr(lvl if op == "implies" else lvl + 1))
        return left

    def atom(self):
        t = self.take()
        if t == "(":
            e = self.expr()
            self.take(")")
            return e
        if t is None:
            raise SyntaxError("unexpected end")
        if t.isdigit():
            return ("lit", int(t))
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t in ("div", "mod", "min", "max"):
            self.take("(")
            a = self.expr()
            self.take(",")
            b = self.expr()
            self.take(")")
            return (t, a, b)
        if re.fullmatch(r"[A-Za-z_][\w.]*", t) and self.toks[self.i] != "(":
            return ("var", t)
        raise NotImplementedError(t)


def ediv(a, b):
    return a // b if b > 0 else -(a // -b)


ARITH = {
    "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b, "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
}
PY = {**ARITH, "not": lambda a: not a, "and": lambda a, b: a and b,
      "or": lambda a, b: a or b, "implies": lambda a, b: not a or b,
      "iff": lambda a, b: a == b, "if": lambda c, a, b: a if c else b,
      "min": min, "max": max, "div": ediv, "mod": lambda a, b: a - b * ediv(a, b),
      "lit": lambda v: v}
Z3 = {**ARITH, "not": z3.Not, "and": z3.And, "or": z3.Or, "implies": z3.Implies,
      "iff": lambda a, b: a == b, "if": z3.If,
      "min": lambda a, b: z3.If(a <= b, a, b), "max": lambda a, b: z3.If(a >= b, a, b),
      "div": lambda a, b: a / b, "mod": lambda a, b: a % b,
      "lit": lambda v: z3.BoolVal(v) if isinstance(v, bool) else z3.IntVal(v)}


def ev(e, env, ops):
    if e[0] == "var":
        return env[e[1]]
    if e[0] == "lit":
        return ops["lit"](e[1])
    if e[0] == "let":
        return ev(e[3], {**env, e[1]: ev(e[2], env, ops)}, ops)
    return ops[e[0]](*(ev(a, env, ops) for a in e[1:]))


# --- finite typed variables ---
def values(d):
    if d["type"] == "bool":
        return [False, True]
    if d["type"] == "int":
        return d["values"] if "values" in d else list(range(d["min"], d["max"] + 1))
    raise NotImplementedError(d["type"])


def declare(decls, prefix, tag=""):
    return {prefix + n: (z3.Bool if d["type"] == "bool" else z3.Int)(prefix + n + tag)
            for n, d in decls.items()}


def typed(decls, vs, prefix):
    return z3.And([z3.Or([vs[prefix + n] == v for v in values(d)])
                   for n, d in decls.items()])


X, B, B2 = declare(M["inputs"], "x."), declare(M["behavior"], "b."), declare(M["behavior"], "b.", "_alt")
TX, TB, TB2 = typed(M["inputs"], X, "x."), typed(M["behavior"], B, "b."), typed(M["behavior"], B2, "b.")
BASE = {o["id"]: Parser(o["expr"]).parse() for o in M["obligations"]}
GROUPS = {g["id"]: {r["id"]: Parser(r["expr"]).parse() for r in g["readings"]}
          for g in M.get("competing_readings", [])}
B_ALL = [dict(zip(B, vs)) for vs in itertools.product(*(values(d) for d in M["behavior"].values()))]
B_ALL_Z3 = [{k: Z3["lit"](v) for k, v in b.items()} for b in B_ALL]


class Unknown(Exception):
    pass


def solve(*cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def S(cons, b):
    return z3.And([ev(e, {**X, **b}, Z3) for e in cons.values()])


def concrete(model, vs):
    out = {}
    for k, v in vs.items():
        val = model.eval(v, model_completion=True)
        out[k] = z3.is_true(val) if z3.is_bool(val) else val.as_long()
    return out


def fixed(xc):
    return z3.And([X[k] == v for k, v in xc.items()])


def mus(cons, ctx):
    core = dict(cons)
    for cid in list(core):
        rest = {k: v for k, v in core.items() if k != cid}
        if solve(ctx, TB, S(rest, B)) is None:
            core = rest
    return sorted(core)


def strip(d):
    return {k.split(".", 1)[1]: v for k, v in d.items()}


def holds(e, x, b):
    return bool(ev(e, {**x, **b}, PY))


def in_types(decls, vs, prefix):
    return all(vs[prefix + n] in values(d) for n, d in decls.items())


def run():
    kinds, wits, core = [], [], []
    res = {"consistency": "sat", "totality": "total"}

    def add(kind, verdict, pin, **fields):
        if kind not in seen:
            seen.add(kind)
            wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                         "model_ast_digest": DIGEST, "reading_pin": pin,
                         "kind": kind, "expected_verdict": verdict, **fields})
    seen = set()

    def finding(k):
        if k not in kinds:
            kinds.append(k)

    # Each combination of readings is one complete interpretation of the spec.
    for combo in itertools.product(*GROUPS.values()):
        pin = dict(zip(GROUPS, combo))
        cons = {**BASE, **{f"{g}.{r}": GROUPS[g][r] for g, r in pin.items()}}
        if solve(TX, TB, S(cons, B)) is None:
            finding("inconsistent")
            res.update(consistency="unsat", totality="hole_found")
            core = core or mus(cons, TX)
            continue
        # Finite expansion of "forall b: not S(x, b)"; no quantifiers needed.
        m = solve(TX, *[z3.Not(S(cons, b)) for b in B_ALL_Z3])
        if m:
            x = concrete(m, X)
            assert in_types(M["inputs"], x, "x.")
            assert not any(all(holds(e, x, b) for e in cons.values()) for b in B_ALL)
            finding("totality_hole")
            res["totality"] = "hole_found"
            core = core or mus(cons, fixed(x))
            add("totality_hole", "totality_hole", pin, input=strip(x))
        m = solve(TX, TB, TB2, S(cons, B), S(cons, B2), z3.Or([B[k] != B2[k] for k in B]))
        if m:
            x, b, b2 = concrete(m, X), concrete(m, B), concrete(m, B2)
            assert in_types(M["inputs"], x, "x.") and b != b2
            for c in (b, b2):
                assert in_types(M["behavior"], c, "b.") and all(holds(e, x, c) for e in cons.values())
            finding("divergence")
            add("divergence", "divergence", pin, input=strip(x), behavior=strip(b),
                behavior_alt=strip(b2), observer_id="default_identity",
                observer_values=[strip(b), strip(b2)])
        print(f"pin {pin}: checked")

    for gid, readings in GROUPS.items():
        for acc, rej in itertools.permutations(readings, 2):
            m = solve(TX, TB, S(BASE, B), S({acc: readings[acc]}, B),
                      z3.Not(S({rej: readings[rej]}, B)))
            if m:
                x, b = concrete(m, X), concrete(m, B)
                assert in_types(M["inputs"], x, "x.") and in_types(M["behavior"], b, "b.")
                assert all(holds(e, x, b) for e in BASE.values())
                assert holds(readings[acc], x, b) and not holds(readings[rej], x, b)
                finding("reading_conflict")
                add("reading_split", "reading_split", {}, input=strip(x), behavior=strip(b),
                    competing_group_id=gid, reading_a=acc, reading_b=rej,
                    accepted_by=acc, rejected_by=rej)
                break

    res.update(status="findings" if kinds else "clean", exit_code=10 if kinds else 0,
               finding_kinds=sorted(kinds), mus_ids=core, checked_witnesses=wits)
    return res


try:
    result = run()
except Unknown as exc:
    print("solver returned unknown:", exc)
    result = {"status": "incomplete", "exit_code": 20, "consistency": "sat", "totality": "skipped",
              "finding_kinds": [], "mus_ids": [], "checked_witnesses": []}
bad_clause = any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in M["clauses"])
result["full_spec_clean_eligible"] = result["status"] == "clean" and not GROUPS and not bad_clause
result["revision_exit_code"] = None
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
print(json.dumps(result, indent=2))
