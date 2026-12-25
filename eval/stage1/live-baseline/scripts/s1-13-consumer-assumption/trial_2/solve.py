"""Verify model.json with Z3. Supports scalar (bool/int/enum) models; anything else raises."""
import itertools
import json
import operator
import re

import z3

DIGEST = "sha256:ce86962d4b1027a38595eb1549096d507b9912a511b027b3dc169dc3537abcb5"
MODEL = json.load(open("model.json"))
for key in ("competing_readings", "permitted_variations", "observers"):
    if MODEL.get(key):
        raise NotImplementedError(f"model section not supported: {key}")

TOKEN = re.compile(r"\s*(?:(\d+)|([A-Za-z_][\w.]*)|(\"[^\"]*\"|'[^']*')|(==|!=|<=|>=|[-+*<>()=,]))")
CMP = {"==": operator.eq, "!=": operator.ne, "<=": operator.le,
       ">=": operator.ge, "<": operator.lt, ">": operator.gt}
ARITH = {"+": operator.add, "-": operator.sub, "*": operator.mul}


def tokenize(text):
    text, pos, out = text.strip(), 0, []
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise SyntaxError(f"bad token at {pos}: {text!r}")
        out.append(m.group().strip())
        pos = m.end()
    return out + [None]


class Parser:
    def __init__(self, text):
        self.toks, self.i = tokenize(text), 0

    def peek(self):
        return self.toks[self.i]

    def take(self, expected=None):
        tok = self.peek()
        if tok is None or (expected and tok != expected):
            raise SyntaxError(f"expected {expected}, got {tok}")
        self.i += 1
        return tok

    def parse(self):
        tree = self.expr()
        if self.peek() is not None:
            raise SyntaxError(f"unsupported trailing token {self.peek()}")
        return tree

    def expr(self):
        if self.peek() == "if":
            self.take()
            c = self.expr()
            self.take("then")
            t = self.expr()
            self.take("else")
            return ("if", c, t, self.expr())
        if self.peek() == "let":
            self.take()
            name = self.take()
            self.take("=")
            value = self.expr()
            self.take("in")
            return ("let", name, value, self.expr())
        return self.left(("iff",), self.implies)

    def left(self, ops, sub):
        node = sub()
        while self.peek() in ops:
            node = (self.take(), node, sub())
        return node

    def implies(self):
        node = self.left(("or",), lambda: self.left(("and",), self.negation))
        if self.peek() == "implies":
            self.take()
            return ("implies", node, self.implies())
        return node

    def negation(self):
        if self.peek() == "not":
            self.take()
            return ("not", self.negation())
        node = self.sum()
        if self.peek() in CMP:
            return (self.take(), node, self.sum())
        return node

    def sum(self):
        return self.left(("+", "-"), lambda: self.left(("*",), self.atom))

    def atom(self):
        if self.peek() in ("if", "let"):
            return self.expr()
        tok = self.take()
        if tok == "(":
            node = self.expr()
            self.take(")")
            return node
        if tok == "-":
            return ("-", ("lit", 0), self.atom())
        if tok.isdigit():
            return ("lit", int(tok))
        if tok in ("true", "false"):
            return ("lit", tok == "true")
        if tok[0] in "\"'":
            return ("lit", tok[1:-1])
        if self.peek() == "(" and tok in ("min", "max", "div", "mod"):
            self.take("(")
            a = self.expr()
            self.take(",")
            b = self.expr()
            self.take(")")
            return (tok, a, b)
        if self.peek() == "(" or not re.fullmatch(r"[A-Za-z_][\w.]*", tok):
            raise NotImplementedError(f"unsupported construct: {tok}")
        return ("var", tok)


def to_z3(n, env):
    op = n[0]
    if op == "lit":
        v = n[1]
        return (z3.BoolVal if isinstance(v, bool) else
                z3.IntVal if isinstance(v, int) else z3.StringVal)(v)
    if op == "var":
        return env[n[1]]
    if op == "let":
        return to_z3(n[3], {**env, n[1]: to_z3(n[2], env)})
    a = [to_z3(c, env) for c in n[1:]]
    if op in CMP:
        return CMP[op](*a)
    if op in ARITH:
        return ARITH[op](*a)
    return {
        "and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies, "if": z3.If,
        "iff": operator.eq,
        "min": lambda p, q: z3.If(p <= q, p, q),
        "max": lambda p, q: z3.If(p >= q, p, q),
        "div": lambda p, q: p / q,
        "mod": lambda p, q: p % q,
    }[op](*a)


def evaluate(n, env):
    """Concrete evaluator, independent of Z3, used to check witnesses."""
    op = n[0]
    if op == "lit":
        return n[1]
    if op == "var":
        return env[n[1]]
    if op == "let":
        return evaluate(n[3], {**env, n[1]: evaluate(n[2], env)})
    if op == "if":
        return evaluate(n[2] if evaluate(n[1], env) else n[3], env)
    a = [evaluate(c, env) for c in n[1:]]
    if op in CMP:
        return CMP[op](*a)
    if op in ARITH:
        return ARITH[op](*a)
    if op in ("div", "mod"):
        r = a[0] % abs(a[1])
        return r if op == "mod" else (a[0] - r) // a[1]
    return {
        "and": lambda p, q: p and q, "or": lambda p, q: p or q, "not": lambda p: not p,
        "implies": lambda p, q: not p or q, "iff": operator.eq, "min": min, "max": max,
    }[op](*a)


def domain(t):
    if t["type"] == "bool":
        return [False, True]
    if t["type"] == "int":
        return t["values"] if "values" in t else list(range(t["min"], t["max"] + 1))
    if t["type"] == "enum":
        return t["values"]
    raise NotImplementedError(f"unsupported type: {t['type']}")


SORT = {"bool": z3.Bool, "int": z3.Int, "enum": z3.String}
XT, BT = MODEL["inputs"], MODEL["behavior"]


def lit(v):
    return to_z3(("lit", v), {})


def make_vars(types, prefix):
    return {k: SORT[t["type"]](f"{prefix}.{k}") for k, t in types.items()}


def typed(types, vs):
    return z3.And([z3.Or([vs[k] == lit(v) for v in domain(t)]) for k, t in types.items()])


def scope(x, b):
    return {**{f"x.{k}": v for k, v in x.items()}, **{f"b.{k}": v for k, v in b.items()}}


def load(section):
    return {c["id"]: Parser(c["expr"]).parse() for c in MODEL.get(section, [])}


DOM = load("domain_constraints")
OBL = {**load("obligations"), **load("assumptions")}
CAS = load("consumer_assumptions")
X, B, B2 = make_vars(XT, "x"), make_vars(BT, "b"), make_vars(BT, "b_alt")
TX, TB, TB2 = typed(XT, X), typed(BT, B), typed(BT, B2)


def conj(cs, x, b):
    return z3.And([to_z3(c, scope(x, b)) for c in cs.values()])


class Unknown(Exception):
    pass


def solve(*fs):
    s = z3.Solver()
    s.add(*fs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def concrete(m, vs):
    def conv(v):
        v = m.eval(v, model_completion=True)
        return z3.is_true(v) if z3.is_bool(v) else v.as_long() if z3.is_int(v) else v.as_string()
    return {k: conv(v) for k, v in vs.items()}


def mus(cs, *background):
    core = dict(cs)
    for cid in list(cs):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(*background, conj(trial, X, B)) is None:
            core = trial
    return sorted(core)


def in_types(types, vals):
    return set(types) == set(vals) and all(vals[k] in domain(t) for k, t in types.items())


def in_domain(x):
    return in_types(XT, x) and all(evaluate(c, scope(x, {})) for c in DOM.values())


def admissible(x, b):
    return in_domain(x) and in_types(BT, b) and all(evaluate(c, scope(x, b)) for c in OBL.values())


def behaviors():
    for vals in itertools.product(*(domain(t) for t in BT.values())):
        yield dict(zip(BT, vals))


def verify(w):
    x, kind = w["input"], w["kind"]
    if kind == "totality_hole":
        return in_domain(x) and not any(admissible(x, b) for b in behaviors())
    if not admissible(x, w["behavior"]):
        return False
    if kind == "divergence":
        return (admissible(x, w["behavior_alt"]) and w["behavior"] != w["behavior_alt"]
                and w["observer_values"] == [w["behavior"], w["behavior_alt"]])
    return not evaluate(CAS[w["assumption_id"]], scope(x, w["behavior"]))


def main():
    kinds, witnesses, mus_ids = [], [], []
    consistency, totality, incomplete = "sat", "skipped", False

    def emit(kind, verdict, **fields):
        w = {"schema_version": "underspec.witness/v1", "witness_id": f"w{len(witnesses) + 1}",
             "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
             "expected_verdict": verdict, **fields}
        if not verify(w):
            raise AssertionError(f"witness failed verification: {w}")
        witnesses.append(w)

    D, S = z3.And(TX, conj(DOM, X, B)), z3.And(TB, conj(OBL, X, B))
    try:
        if solve(D) is None:
            consistency = "unsat"
            kinds.append("inconsistent")
            mus_ids = mus(DOM, TX)
        elif solve(D, S) is None:
            consistency, totality = "unsat", "hole_found"
            kinds.append("inconsistent")
            mus_ids = mus({**DOM, **OBL}, TX, TB)
        else:
            # The behavior domain is finite, so "forall b" is expanded explicitly.
            no_b = [z3.Not(conj(OBL, X, {k: lit(v) for k, v in b.items()})) for b in behaviors()]
            m = solve(D, *no_b)
            totality = "hole_found" if m else "total"
            if m:
                x = concrete(m, X)
                kinds.append("totality_hole")
                emit("totality_hole", "totality_hole", input=x)
                mus_ids = mus(OBL, TB, *[X[k] == lit(v) for k, v in x.items()])

            m = solve(D, S, TB2, conj(OBL, X, B2), z3.Or([B[k] != B2[k] for k in BT]))
            if m:
                b, b2 = concrete(m, B), concrete(m, B2)
                kinds.append("divergence")
                emit("divergence", "divergence", input=concrete(m, X), behavior=b, behavior_alt=b2,
                     observer_id="default_identity", observer_values=[b, b2])

            for cid, ca in CAS.items():
                m = solve(D, S, z3.Not(to_z3(ca, scope(X, B))))
                if m:
                    if "consumer_assumption_violated" not in kinds:
                        kinds.append("consumer_assumption_violated")
                    emit("consumer_assumption_violation", "assumption_violated",
                         input=concrete(m, X), behavior=concrete(m, B), assumption_id=cid)
    except Unknown:
        incomplete = True

    status = "incomplete" if incomplete else "findings" if kinds else "clean"
    unmodeled = any(c.get("status") in ("unmodeled_unsupported", "abstracted")
                    for c in MODEL.get("clauses", []) + MODEL.get("coverage", []))
    result = {
        "status": status,
        "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
        "consistency": consistency,
        "totality": totality,
        "finding_kinds": kinds,
        "full_spec_clean_eligible": status == "clean" and not unmodeled,
        "mus_ids": mus_ids,
        "checked_witnesses": witnesses,
        "revision_exit_code": None,
    }
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
