"""Check model.json / revision.json with Z3 and write result.json.

Supports the constructs these models use (bool/int/enum variables, boolean
connectives, comparisons); anything else raises instead of being ignored.
"""
import itertools
import json
import operator
import re

import z3

DIGEST = "sha256:0b51c32c0d53cc01763da610e814db7d20d40110b29af6876096c5e91292a0ab"
KNOWN_KEYS = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
              "domain_constraints", "obligations", "assumptions", "coverage"}
CMP = {"==": operator.eq, "!=": operator.ne, "<": operator.lt,
       "<=": operator.le, ">": operator.gt, ">=": operator.ge}
TOKEN = re.compile(r'\s*("[^"]*"|\d+|[A-Za-z_][\w.]*|==|!=|<=|>=|[<>()])')


class Unknown(Exception):
    pass


def tokenize(src):
    src, pos, out = src.strip(), 0, []
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise ValueError(f"unsupported syntax: {src[pos:]!r}")
        out.append(m.group(1))
        pos = m.end()
    return out


def parse(src):
    """Precedence, loosest first: iff, implies (right-assoc), or, and, not, comparison."""
    toks = tokenize(src)

    def peek():
        return toks[0] if toks else None

    def left(op, sub):
        node = sub()
        while peek() == op:
            toks.pop(0)
            node = (op, node, sub())
        return node

    def iff():
        return left("iff", implies)

    def implies():
        node = disj()
        if peek() == "implies":
            toks.pop(0)
            return ("implies", node, implies())
        return node

    def disj():
        return left("or", conj)

    def conj():
        return left("and", neg)

    def neg():
        if peek() == "not":
            toks.pop(0)
            return ("not", neg())
        node = atom()
        if peek() in CMP:
            return (toks.pop(0), node, atom())
        return node

    def atom():
        t = toks.pop(0)
        if t == "(":
            node = iff()
            if not toks or toks.pop(0) != ")":
                raise ValueError(f"expected ')' in {src!r}")
            return node
        if t[0] == '"':
            return ("lit", t[1:-1])
        if t.isdigit():
            return ("lit", int(t))
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t.startswith(("x.", "b.")):
            return ("var", t)
        raise ValueError(f"unsupported token {t!r} in {src!r}")

    node = iff()
    if toks:
        raise ValueError(f"trailing tokens {toks} in {src!r}")
    return node


def lit(v):
    if isinstance(v, bool):
        return z3.BoolVal(v)
    return z3.IntVal(v) if isinstance(v, int) else z3.StringVal(v)


def to_z3(n, env):
    op = n[0]
    if op == "lit":
        return lit(n[1])
    if op == "var":
        return env[n[1]]
    a = [to_z3(c, env) for c in n[1:]]
    if op in CMP:
        return CMP[op](*a)
    return {"not": z3.Not, "and": z3.And, "or": z3.Or, "implies": z3.Implies,
            "iff": operator.eq}[op](*a)


def evaluate(n, env):
    op = n[0]
    if op == "lit":
        return n[1]
    if op == "var":
        return env[n[1]]
    a = [evaluate(c, env) for c in n[1:]]
    if op in CMP:
        return CMP[op](*a)
    return {"not": lambda p: not p, "and": lambda p, q: p and q,
            "or": lambda p, q: p or q, "implies": lambda p, q: not p or q,
            "iff": lambda p, q: p == q}[op](*a)


def values(spec):
    if spec["type"] == "bool":
        return [False, True]
    if spec["type"] == "int":
        return spec["values"] if "values" in spec else list(range(spec["min"], spec["max"] + 1))
    if spec["type"] == "enum":
        return spec["values"]
    raise ValueError(f"unsupported type {spec['type']}")


def solve(*cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


class Model:
    def __init__(self, m):
        extra = {k for k in m if k not in KNOWN_KEYS and m[k]}
        if extra:
            raise ValueError(f"unsupported model sections: {sorted(extra)}")
        self.raw = m
        self.xs, self.bs = m["inputs"], m["behavior"]
        self.dom = {c["id"]: parse(c["expr"]) for c in m.get("domain_constraints", [])}
        self.obl = {c["id"]: parse(c["expr"])
                    for c in m.get("obligations", []) + m.get("assumptions", [])}
        self.x = self.variables("x.", self.xs)
        self.b = self.variables("b.", self.bs)
        self.b2 = self.variables("b.", self.bs, "_alt")

    @staticmethod
    def variables(prefix, specs, suffix=""):
        sorts = {"bool": z3.Bool, "int": z3.Int, "enum": z3.String}
        return {prefix + k: sorts[s["type"]](prefix + k + suffix) for k, s in specs.items()}

    @staticmethod
    def typed(prefix, specs, env):
        return [z3.Or([env[prefix + k] == lit(v) for v in values(s)])
                for k, s in specs.items()]

    @staticmethod
    def assignments(prefix, specs):
        for vs in itertools.product(*(values(s) for s in specs.values())):
            yield {prefix + k: v for k, v in zip(specs, vs)}

    @staticmethod
    def concrete(mod, env):
        out = {}
        for k, var in env.items():
            v = mod.eval(var, model_completion=True)
            name = k.split(".", 1)[1]
            out[name] = (z3.is_true(v) if z3.is_bool(v) else
                         v.as_long() if z3.is_int(v) else v.as_string())
        return out

    def S(self, b):
        return [to_z3(e, {**self.x, **b}) for e in self.obl.values()]

    def D(self):
        return self.typed("x.", self.xs, self.x) + [to_z3(e, self.x) for e in self.dom.values()]

    # Concrete evaluation, independent of Z3.
    def admissible(self, x):
        return (all(x[k] in values(s) for k, s in self.xs.items())
                and all(evaluate(e, {"x." + k: v for k, v in x.items()})
                        for e in self.dom.values()))

    def accepts(self, x, b):
        env = {**{"x." + k: v for k, v in x.items()}, **{"b." + k: v for k, v in b.items()}}
        return (all(b[k] in values(s) for k, s in self.bs.items())
                and all(evaluate(e, env) for e in self.obl.values()))

    def points(self, specs):
        for a in self.assignments("", specs):
            yield a


def minimize(background, named):
    """Deletion-based MUS of `named` relative to `background`."""
    core = dict(named)
    if solve(*background, *core.values()) is not None:
        raise AssertionError("MUS requested for satisfiable constraints")
    for k in list(core):
        rest = [v for j, v in core.items() if j != k]
        if solve(*background, *rest) is None:
            del core[k]
    return sorted(core)


def check(raw):
    m = Model(raw)
    kinds, wits, mus = [], [], []
    tx, tb = m.typed("x.", m.xs, m.x), m.typed("b.", m.bs, m.b)
    dom = {k: to_z3(e, m.x) for k, e in m.dom.items()}
    obl = {k: to_z3(e, {**m.x, **m.b}) for k, e in m.obl.items()}

    def witness(kind, **fields):
        wits.append({"schema_version": "underspec.witness/v1",
                     "witness_id": f"w{len(wits) + 1}", "model_ast_digest": DIGEST,
                     "reading_pin": {}, "kind": kind, "expected_verdict": kind, **fields})

    if solve(*m.D()) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        mus = minimize(tx, dom)
    elif solve(*m.D(), *tb, *m.S(m.b)) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = minimize(tx + tb, {**dom, **obl})
    else:
        consistency, totality = "sat", "total"
        # The behavior domain is finite, so expand "forall b" explicitly.
        no_b = [z3.Not(z3.And(m.S({k: lit(v) for k, v in b.items()})))
                for b in m.assignments("b.", m.bs)]
        hole = solve(*m.D(), *no_b)
        if hole is not None:
            totality = "hole_found"
            kinds.append("totality_hole")
            x = m.concrete(hole, m.x)
            witness("totality_hole", input=x)
            mus = minimize([m.x["x." + k] == lit(v) for k, v in x.items()] + tb, obl)
        div = solve(*m.D(), *tb, *m.typed("b.", m.bs, m.b2), *m.S(m.b), *m.S(m.b2),
                    z3.Or([m.b[k] != m.b2[k] for k in m.b]))
        if div is not None:
            kinds.append("divergence")
            b, b2 = m.concrete(div, m.b), m.concrete(div, m.b2)
            witness("divergence", input=m.concrete(div, m.x), behavior=b, behavior_alt=b2,
                    observer_id="default_identity", observer_values=[b, b2])

    verify(m, consistency, totality, kinds, wits)

    cov = raw.get("coverage", [])
    if isinstance(cov, dict):
        cov = cov.get("clauses", [])
    entries = [c for c in list(cov) + raw["clauses"] if isinstance(c, dict)]
    covered = not any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in entries)
    return {"status": "findings" if kinds else "clean", "exit_code": 10 if kinds else 0,
            "consistency": consistency, "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": covered and not kinds,
            "mus_ids": mus, "checked_witnesses": wits}


def require(cond, msg):
    if not cond:
        raise AssertionError(msg)


def verify(m, consistency, totality, kinds, wits):
    """Replay witnesses concretely and cross-check verdicts by exhaustive enumeration."""
    for w in wits:
        x = w["input"]
        require(m.admissible(x), "witness input inadmissible")
        if w["kind"] == "divergence":
            b, b2 = w["behavior"], w["behavior_alt"]
            require(m.accepts(x, b) and m.accepts(x, b2) and b != b2, "bad divergence")
            require(w["observer_values"] == [b, b2], "bad observer values")
        else:
            require(not any(m.accepts(x, b) for b in m.points(m.bs)), "bad hole")

    table = [(x, [b for b in m.points(m.bs) if m.accepts(x, b)])
             for x in m.points(m.xs) if m.admissible(x)]
    sat = any(bs for _, bs in table)
    require((consistency == "sat") == sat, "consistency mismatch")
    if sat:
        require((totality == "total") == all(bs for _, bs in table), "totality mismatch")
        require(("divergence" in kinds) == any(len(bs) > 1 for _, bs in table),
                "divergence mismatch")
    print(m.raw["id"], consistency, totality, kinds)
    for x, bs in table:
        if len(bs) != 1:
            print("  ", x, "->", [b for b in bs])


def load(path):
    with open(path) as f:
        return json.load(f)


def main():
    try:
        result = check(load("model.json"))
    except Unknown:
        result = {"status": "incomplete", "exit_code": 20, "consistency": "sat",
                  "totality": "skipped", "finding_kinds": [],
                  "full_spec_clean_eligible": False, "mus_ids": [], "checked_witnesses": []}
    try:
        result["revision_exit_code"] = check(load("revision.json"))["exit_code"]
    except Unknown:
        result["revision_exit_code"] = 20
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
