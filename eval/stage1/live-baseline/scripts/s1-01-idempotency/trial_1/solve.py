"""Check model.json / revision.json with Z3 and write result.json.

Supports the finite scalar fragment these models use; anything else raises.
"""
import itertools
import json
import re

import z3

DIGEST = "sha256:0b51c32c0d53cc01763da610e814db7d20d40110b29af6876096c5e91292a0ab"
UNSUPPORTED = ("observers", "permitted_variations", "competing_readings", "consumer_assumptions")
TOKEN = re.compile(r'\s*(?:("[^"]*")|(\d+)|([A-Za-z_][\w.]*)|(==|!=|<=|>=|[<>()+*-]))')
CMP = {
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
}


class Unknown(Exception):
    pass


def parse(src):
    toks, pos = [], 0
    src = src.strip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise ValueError(f"bad token at {src[pos:]!r}")
        toks.append((m.lastindex, m.group(m.lastindex)))
        pos = m.end()
    i = 0

    def peek():
        return toks[i][1] if i < len(toks) else None

    def take(want=None):
        nonlocal i
        if i >= len(toks) or (want and toks[i][1] != want):
            raise ValueError(f"expected {want}, got {peek()} in {src!r}")
        i += 1
        return toks[i - 1]

    def iff():
        a = implies()
        while peek() == "iff":
            take()
            a = ("iff", a, implies())
        return a

    def implies():
        a = disj()
        if peek() == "implies":
            take()
            return ("implies", a, implies())
        return a

    def disj():
        a = conj()
        while peek() == "or":
            take()
            a = ("or", a, conj())
        return a

    def conj():
        a = neg()
        while peek() == "and":
            take()
            a = ("and", a, neg())
        return a

    def neg():
        if peek() == "not":
            take()
            return ("not", neg())
        a = atom()
        if peek() in CMP:
            return ("cmp", take()[1], a, atom())
        return a

    def atom():
        kind, t = take()
        if t == "(":
            a = iff()
            take(")")
            return a
        if kind == 1:
            return ("lit", t[1:-1])
        if kind == 2:
            return ("lit", int(t))
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t.startswith(("x.", "b.")):
            return ("var", t)
        raise ValueError(f"unsupported construct {t!r} in {src!r}")

    tree = iff()
    if i != len(toks):
        raise ValueError(f"trailing input {peek()!r} in {src!r}")
    return tree


def concrete(e, env):
    op = e[0]
    if op == "lit":
        return e[1]
    if op == "var":
        return env[e[1]]
    if op == "cmp":
        return CMP[e[1]](concrete(e[2], env), concrete(e[3], env))
    a = concrete(e[1], env)
    if op == "not":
        return not a
    b = concrete(e[2], env)
    return {"and": a and b, "or": a or b, "implies": (not a) or b, "iff": a == b}[op]


def domain(spec):
    t = spec["type"]
    if t == "bool":
        return [False, True]
    if t == "enum":
        return spec["values"]
    if t == "int":
        return spec["values"] if "values" in spec else list(range(spec["min"], spec["max"] + 1))
    raise ValueError(f"unsupported type {t}")


def assignments(specs):
    return [dict(zip(specs, vals)) for vals in itertools.product(*map(domain, specs.values()))]


def env_of(x, b):
    return {**{"x." + k: v for k, v in x.items()}, **{"b." + k: v for k, v in b.items()}}


class Model:
    def __init__(self, path):
        with open(path) as f:
            self.raw = m = json.load(f)
        for key in UNSUPPORTED:
            if m.get(key):
                raise NotImplementedError(f"{path}: {key}")
        self.xs, self.bs = m["inputs"], m["behavior"]
        self.dom = {c["id"]: parse(c["expr"]) for c in m.get("domain_constraints", [])}
        self.obl = {c["id"]: parse(c["expr"])
                    for c in m["obligations"] + m.get("assumptions", [])}
        self.x = self.variables("x", self.xs)
        self.b = self.variables("b", self.bs)
        self.b2 = self.variables("b", self.bs, "_alt")

    @staticmethod
    def variables(prefix, specs, suffix=""):
        make = {"bool": z3.Bool, "int": z3.Int, "enum": z3.String}
        return {f"{prefix}.{k}": make[s["type"]](f"{prefix}.{k}{suffix}")
                for k, s in specs.items()}

    @staticmethod
    def lit(v):
        if isinstance(v, bool):
            return z3.BoolVal(v)
        return z3.IntVal(v) if isinstance(v, int) else z3.StringVal(v)

    def z(self, e, env):
        op = e[0]
        if op == "lit":
            return self.lit(e[1])
        if op == "var":
            return env[e[1]]
        if op == "cmp":
            return CMP[e[1]](self.z(e[2], env), self.z(e[3], env))
        args = [self.z(a, env) for a in e[1:]]
        if op == "iff":
            return args[0] == args[1]
        return {"and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies}[op](*args)

    def ranges(self, prefix, specs, env):
        return [z3.Or([env[f"{prefix}.{k}"] == self.lit(v) for v in domain(s)])
                for k, s in specs.items()]

    def D(self):
        return self.ranges("x", self.xs, self.x) + [self.z(e, self.x) for e in self.dom.values()]

    def S(self, benv, ranged=True):
        rng = self.ranges("b", self.bs, benv) if ranged else []
        return rng + [self.z(e, {**self.x, **benv}) for e in self.obl.values()]

    def decode(self, zm, prefix, specs, env):
        out = {}
        for k, s in specs.items():
            v = zm.eval(env[f"{prefix}.{k}"], model_completion=True)
            out[k] = {"bool": z3.is_true, "int": lambda t: t.as_long(),
                      "enum": lambda t: t.as_string()}[s["type"]](v)
        return out

    def admits_x(self, x):
        return (all(x[k] in domain(s) for k, s in self.xs.items())
                and all(concrete(e, env_of(x, {})) for e in self.dom.values()))

    def admits(self, x, b):
        return (self.admits_x(x) and all(b[k] in domain(s) for k, s in self.bs.items())
                and all(concrete(e, env_of(x, b)) for e in self.obl.values()))


def solve(cs):
    s = z3.Solver()
    s.add(cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def mus(background, constraints):
    core = dict(constraints)
    for cid in list(core):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(background + list(trial.values())) is None:
            core = trial
    assert solve(background + list(core.values())) is None
    return sorted(core)


def check(m):
    out = {"consistency": "sat", "totality": "total", "finding_kinds": [],
           "mus_ids": [], "checked_witnesses": []}

    def witness(kind, **fields):
        out["finding_kinds"].append(kind)
        out["checked_witnesses"].append({
            "schema_version": "underspec.witness/v1",
            "witness_id": f"w{len(out['checked_witnesses']) + 1}",
            "model_ast_digest": DIGEST, "reading_pin": {},
            "kind": kind, "expected_verdict": kind, **fields})

    xb = {**m.x, **m.b}
    rx, rb = m.ranges("x", m.xs, m.x), m.ranges("b", m.bs, m.b)
    zdom = {k: m.z(e, m.x) for k, e in m.dom.items()}
    zobl = {k: m.z(e, xb) for k, e in m.obl.items()}

    if solve(m.D()) is None:
        out.update(consistency="unsat", totality="skipped",
                   finding_kinds=["inconsistent"], mus_ids=mus(rx, zdom))
        return out
    if solve(m.D() + m.S(m.b)) is None:
        out.update(consistency="unsat", totality="hole_found",
                   finding_kinds=["inconsistent"], mus_ids=mus(rx + rb, {**zdom, **zobl}))
        return out

    # Expand "forall b" over the finite behavior domain: quantifier-free and complete.
    no_b = [z3.Not(z3.And(m.S({"b." + k: m.lit(v) for k, v in b.items()}, ranged=False)))
            for b in assignments(m.bs)]
    zm = solve(m.D() + no_b)
    if zm is not None:
        x = m.decode(zm, "x", m.xs, m.x)
        out["totality"] = "hole_found"
        out["mus_ids"] = mus(rb + [m.x["x." + k] == m.lit(v) for k, v in x.items()], zobl)
        witness("totality_hole", input=x)

    zm = solve(m.D() + m.S(m.b) + m.S(m.b2) + [z3.Or([m.b[k] != m.b2[k] for k in m.b])])
    if zm is not None:
        b, b2 = m.decode(zm, "b", m.bs, m.b), m.decode(zm, "b", m.bs, m.b2)
        witness("divergence", input=m.decode(zm, "x", m.xs, m.x), behavior=b, behavior_alt=b2,
                observer_id="default_identity", observer_values=[b, b2])
    return out


def verify(m, r):
    """Replay witnesses and recompute every verdict by enumeration, without Z3."""
    for w in r["checked_witnesses"]:
        x = w["input"]
        assert m.admits_x(x)
        if w["kind"] == "divergence":
            assert m.admits(x, w["behavior"]) and m.admits(x, w["behavior_alt"])
            assert w["behavior"] != w["behavior_alt"]
            assert w["observer_values"] == [w["behavior"], w["behavior_alt"]]
        else:
            assert not any(m.admits(x, b) for b in assignments(m.bs))
    counts = [sum(m.admits(x, b) for b in assignments(m.bs))
              for x in assignments(m.xs) if m.admits_x(x)]
    if not any(counts):
        expected = ["inconsistent"]
    else:
        expected = ["totality_hole"] * (0 in counts) + ["divergence"] * (max(counts) > 1)
    assert r["finding_kinds"] == expected, (r["finding_kinds"], expected)


def run(path):
    m = Model(path)
    try:
        r = check(m)
    except Unknown:
        return m, None
    verify(m, r)
    return m, r


def main():
    m, r = run("model.json")
    _, rev = run("revision.json")
    code = 20 if r is None else 10 if r["finding_kinds"] else 0
    status = {0: "clean", 10: "findings", 20: "incomplete"}[code]
    if r is None:
        r = {"consistency": "sat", "totality": "skipped", "finding_kinds": [],
             "mus_ids": [], "checked_witnesses": []}
    covered = all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                  for c in m.raw["clauses"] + m.raw.get("coverage", []))
    result = {
        "status": status, "exit_code": code,
        "consistency": r["consistency"], "totality": r["totality"],
        "finding_kinds": r["finding_kinds"],
        "full_spec_clean_eligible": status == "clean" and covered,
        "mus_ids": r["mus_ids"], "checked_witnesses": r["checked_witnesses"],
        "revision_exit_code": 20 if rev is None else 10 if rev["finding_kinds"] else 0,
    }
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    print("revision:", json.dumps(rev))


if __name__ == "__main__":
    main()
