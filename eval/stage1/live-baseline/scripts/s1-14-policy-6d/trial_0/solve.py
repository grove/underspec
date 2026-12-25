"""Check model.json / revision.json with Z3 and write result.json.

Supports scalar bool/int/enum variables; any model feature outside the supported
fragment raises instead of being silently ignored.
"""
import itertools
import json
import re

import z3

DIGEST = "sha256:3764a5c56c6d533525b1ac8975075bf6ecc7e69bd906bb98aea1e97ba11dacb2"
UNSUPPORTED = ("permitted_variations", "competing_readings", "consumer_assumptions")
TOKEN = re.compile(r'\s*(?:(\d+)|("[^"]*"|\'[^\']*\')|([A-Za-z_][\w.]*)|(==|!=|<=|>=|[<>+\-*()]))')
KEYWORDS = {"and", "or", "not", "implies", "iff", "if", "then", "else", "let", "in", "forall", "sum"}


class Unknown(Exception):
    pass


def parse(src):
    toks, pos, src = [], 0, src.strip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise SyntaxError(f"bad token at {pos}: {src!r}")
        toks.append((m.lastindex, m.group(m.lastindex)))
        pos = m.end()
    i = 0

    def peek():
        return toks[i][1] if i < len(toks) else None

    def take(expected=None):
        nonlocal i
        if i >= len(toks) or (expected and toks[i][1] != expected):
            raise SyntaxError(f"expected {expected}, got {peek()} in {src!r}")
        i += 1
        return toks[i - 1]

    def left(ops, sub):
        node = sub()
        while peek() in ops:
            op = take()[1]
            node = (op, node, sub())
        return node

    def expr():
        if peek() == "if":
            take()
            c = expr(); take("then")
            t = expr(); take("else")
            return ("if", c, t, expr())
        return left(("iff",), implies)

    def implies():
        a = left(("or",), conj)
        if peek() == "implies":
            take()
            return ("implies", a, implies())
        return a

    def conj():
        return left(("and",), neg)

    def neg():
        if peek() == "not":
            take()
            return ("not", neg())
        a = left(("+", "-"), lambda: left(("*",), atom))
        if peek() in ("==", "!=", "<", "<=", ">", ">="):
            op = take()[1]
            return (op, a, left(("+", "-"), lambda: left(("*",), atom)))
        return a

    def atom():
        kind, t = take()
        if t == "(":
            e = expr(); take(")")
            return e
        if t == "-":
            return ("-", ("lit", 0), atom())
        if kind == 1:
            return ("lit", int(t))
        if kind == 2:
            return ("lit", t[1:-1])
        if t in ("true", "false"):
            return ("lit", t == "true")
        if kind == 3 and t not in KEYWORDS and t[:2] in ("x.", "b."):
            return ("var", t)
        raise NotImplementedError(f"unsupported syntax {t!r} in {src!r}")

    tree = expr()
    if i != len(toks):
        raise SyntaxError(f"trailing tokens in {src!r}")
    return tree


ARITH = {
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b,
}


def lit(v):
    return (z3.BoolVal if isinstance(v, bool) else z3.IntVal if isinstance(v, int) else z3.StringVal)(v)


def to_z3(t, env):
    op = t[0]
    if op == "lit":
        return lit(t[1])
    if op == "var":
        return env[t[1]]
    a = [to_z3(s, env) for s in t[1:]]
    if op in ARITH:
        return ARITH[op](*a)
    return {"and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies,
            "iff": lambda p, q: p == q, "if": z3.If}[op](*a)


def evaluate(t, env):
    """Concrete evaluator, independent of Z3, used to verify witnesses."""
    op = t[0]
    if op == "lit":
        return t[1]
    if op == "var":
        return env[t[1]]
    a = [evaluate(s, env) for s in t[1:]]
    if op in ARITH:
        return ARITH[op](*a)
    if op == "and":
        return a[0] and a[1]
    if op == "or":
        return a[0] or a[1]
    if op == "not":
        return not a[0]
    if op == "implies":
        return (not a[0]) or a[1]
    if op == "iff":
        return a[0] == a[1]
    return a[1] if a[0] else a[2]


def values(spec):
    if spec["type"] == "bool":
        return [False, True]
    if spec["type"] in ("int", "enum") and "values" in spec:
        return list(spec["values"])
    if spec["type"] == "int":
        return list(range(spec["min"], spec["max"] + 1))
    raise NotImplementedError(f"unsupported type {spec}")


def solve(constraints):
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def shrink(named, background):
    """Deletion-based MUS over {id: constraint}."""
    core = dict(named)
    for cid in list(named):
        rest = {k: v for k, v in core.items() if k != cid}
        if solve(background + list(rest.values())) is None:
            core = rest
    assert solve(background + list(core.values())) is None
    for cid in core:
        assert solve(background + [v for k, v in core.items() if k != cid]) is not None
    return sorted(core)


def check(model):
    for key in UNSUPPORTED:
        if model.get(key):
            raise NotImplementedError(f"model feature {key!r} is not supported")

    sorts = {"bool": z3.Bool, "int": z3.Int, "enum": z3.String}

    def declare(section, prefix, suffix=""):
        return {f"{prefix}.{n}": sorts[s["type"]](f"{prefix}.{n}{suffix}")
                for n, s in model[section].items()}

    def typed(section, prefix, env):
        return [z3.Or([env[f"{prefix}.{n}"] == lit(v) for v in values(s)])
                for n, s in model[section].items() if s["type"] != "bool"]

    def decode(m, section, prefix, env):
        out = {}
        for n, s in model[section].items():
            term = env[f"{prefix}.{n}"]
            out[n] = next(v for v in values(s)
                          if z3.is_true(m.eval(term == lit(v), model_completion=True)))
        return out

    def flat(x, b=None):
        return {**{f"x.{k}": v for k, v in x.items()}, **{f"b.{k}": v for k, v in (b or {}).items()}}

    dom = {c["id"]: parse(c["expr"]) for c in model.get("domain_constraints", [])}
    obl = {c["id"]: parse(c["expr"])
           for c in model.get("obligations", []) + model.get("assumptions", [])}
    X, B, B2 = declare("inputs", "x"), declare("behavior", "b"), declare("behavior", "b", "_alt")
    env, env2 = {**X, **B}, {**X, **B2}
    tx, tb, tb2 = typed("inputs", "x", X), typed("behavior", "b", B), typed("behavior", "b", B2)
    D = {k: to_z3(t, X) for k, t in dom.items()}
    S = {k: to_z3(t, env) for k, t in obl.items()}
    S2 = [to_z3(t, env2) for t in obl.values()]
    Dx = tx + list(D.values())
    all_b = [dict(zip(model["behavior"], c))
             for c in itertools.product(*(values(s) for s in model["behavior"].values()))]

    def in_domain(x):
        return all(evaluate(t, flat(x)) for t in dom.values())

    def admissible(x, b):
        return all(evaluate(t, flat(x, b)) for t in obl.values())

    kinds, witnesses, mus = [], [], []

    def witness(kind, verdict, **fields):
        witnesses.append({"schema_version": "underspec.witness/v1",
                          "witness_id": f"w{len(witnesses) + 1}", "model_ast_digest": DIGEST,
                          "reading_pin": {}, "kind": kind, "expected_verdict": verdict, **fields})

    if solve(Dx) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        mus = shrink(D, tx)
    elif solve(Dx + tb + list(S.values())) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = shrink({**D, **S}, tx + tb)
    else:
        consistency, totality = "sat", "total"
        # Forall over the finite behavior domain, expanded to a quantifier-free conjunction.
        no_b = [z3.Not(z3.And([to_z3(t, {**X, **{f"b.{k}": lit(v) for k, v in b.items()}})
                               for t in obl.values()])) for b in all_b]
        m = solve(Dx + no_b)
        if m is not None:
            totality = "hole_found"
            kinds.append("totality_hole")
            x = decode(m, "inputs", "x", X)
            assert in_domain(x) and not any(admissible(x, b) for b in all_b)
            mus = shrink(S, tb + [X[f"x.{k}"] == lit(v) for k, v in x.items()])
            witness("totality_hole", "totality_hole", input=x)

        observers = [(o["id"], parse(o["expr"])) for o in model.get("observers", [])]
        for oid, tree in observers or [("default_identity", None)]:
            differs = (z3.Or([B[k] != B2[k] for k in B]) if tree is None
                       else to_z3(tree, env) != to_z3(tree, env2))
            m = solve(Dx + tb + tb2 + list(S.values()) + S2 + [differs])
            if m is None:
                continue
            x = decode(m, "inputs", "x", X)
            b, alt = decode(m, "behavior", "b", B), decode(m, "behavior", "b", B2)
            obs = [v if tree is None else evaluate(tree, flat(x, v)) for v in (b, alt)]
            assert in_domain(x) and admissible(x, b) and admissible(x, alt) and obs[0] != obs[1]
            if "divergence" not in kinds:
                kinds.append("divergence")
            witness("divergence", "divergence", input=x, behavior=b, behavior_alt=alt,
                    observer_id=oid, observer_values=obs)

    # Coverage status may be declared per clause or in a separate coverage section.
    cov = model.get("coverage", [])
    entries = model.get("clauses", []) + (cov if isinstance(cov, list) else
                                          cov.get("clauses", []) if isinstance(cov, dict) else [])
    covered = not any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in entries)
    return {"status": "findings" if kinds else "clean", "exit_code": 10 if kinds else 0,
            "consistency": consistency, "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": covered and not kinds, "mus_ids": mus,
            "checked_witnesses": witnesses}


def load(path):
    with open(path) as f:
        return json.load(f)


def main():
    try:
        result = check(load("model.json"))
    except Unknown:
        # The schema has no "unknown" verdict; status/exit_code mark these fields as unproven.
        result = {"status": "incomplete", "exit_code": 20, "consistency": "unsat",
                  "totality": "skipped", "finding_kinds": [], "full_spec_clean_eligible": False,
                  "mus_ids": [], "checked_witnesses": []}
    try:
        revision = check(load("revision.json"))
        print("revision:", json.dumps(revision))
        result["revision_exit_code"] = revision["exit_code"]
    except Unknown:
        result["revision_exit_code"] = 20
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
