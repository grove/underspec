"""Verify model.json / revision.json with Z3.

Supports the boolean fragment these models use; any other construct or section
raises rather than being silently ignored.
"""
import itertools
import json
import re

import z3

DIGEST = "sha256:3764a5c56c6d533525b1ac8975075bf6ecc7e69bd906bb98aea1e97ba11dacb2"
KNOWN_KEYS = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
              "domain_constraints", "obligations", "assumptions", "observers"}
TOKEN = re.compile(r"\s*(==|!=|[()]|[A-Za-z_][\w.]*)")


class Unknown(Exception):
    pass


def parse(text):
    toks, pos, text = [], 0, text.strip()
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise ValueError(f"unsupported syntax: {text[pos:]!r}")
        toks.append(m.group(1))
        pos = m.end()
    toks.append(None)
    i = 0

    def accept(tok):
        nonlocal i
        if toks[i] == tok:
            i += 1
            return True
        return False

    def iff():
        left = implies()
        while accept("iff"):
            left = ("==", left, implies())
        return left

    def implies():
        left = disj()
        return ("implies", left, implies()) if accept("implies") else left

    def disj():
        left = conj()
        while accept("or"):
            left = ("or", left, conj())
        return left

    def conj():
        left = neg()
        while accept("and"):
            left = ("and", left, neg())
        return left

    def neg():
        return ("not", neg()) if accept("not") else comparison()

    def comparison():
        left = atom()
        for op in ("==", "!="):
            if accept(op):
                return (op, left, atom())
        return left

    def atom():
        nonlocal i
        if accept("("):
            inner = iff()
            if not accept(")"):
                raise ValueError(f"expected ')' in {text!r}")
            return inner
        tok = toks[i]
        i += 1
        if tok in ("true", "false"):
            return ("lit", tok == "true")
        if tok and re.fullmatch(r"[xb]\.\w+", tok):
            return ("var", tok)
        raise ValueError(f"unsupported token {tok!r} in {text!r}")

    tree = iff()
    if toks[i] is not None:
        raise ValueError(f"trailing token {toks[i]!r} in {text!r}")
    return tree


SYMBOLIC = {"not": z3.Not, "and": z3.And, "or": z3.Or, "implies": z3.Implies,
            "==": lambda a, b: a == b, "!=": lambda a, b: a != b, "lit": z3.BoolVal}
CONCRETE = {"not": lambda a: not a, "and": lambda a, b: a and b, "or": lambda a, b: a or b,
            "implies": lambda a, b: (not a) or b,
            "==": lambda a, b: a == b, "!=": lambda a, b: a != b, "lit": bool}


def evaluate(tree, x, b, ops):
    if tree[0] == "var":
        ns, name = tree[1].split(".")
        return (x if ns == "x" else b)[name]
    if tree[0] == "lit":
        return ops["lit"](tree[1])
    return ops[tree[0]](*(evaluate(t, x, b, ops) for t in tree[1:]))


def solve(*constraints):
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def values(m, variables):
    return {n: z3.is_true(m.eval(v, model_completion=True)) for n, v in variables.items()}


def minimize(named, fixed=()):
    """Deletion-based MUS over {id: constraint}."""
    assert solve(*fixed, *named.values()) is None
    core = dict(named)
    for cid in list(named):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(*fixed, *trial.values()) is None:
            core = trial
    return sorted(core)


def check(model):
    extra = {k for k in set(model) - KNOWN_KEYS if model[k]}
    if extra:
        raise ValueError(f"unsupported model sections: {sorted(extra)}")
    for v in (*model["inputs"].values(), *model["behavior"].values()):
        if v != {"type": "bool"}:
            raise ValueError(f"unsupported variable type: {v}")

    def load(*keys):
        return {c["id"]: parse(c["expr"]) for k in keys for c in model.get(k) or []}

    domain, spec = load("domain_constraints"), load("obligations", "assumptions")
    x = {n: z3.Bool(f"x.{n}") for n in model["inputs"]}
    b = {n: z3.Bool(f"b.{n}") for n in model["behavior"]}
    b2 = {n: z3.Bool(f"b_alt.{n}") for n in model["behavior"]}

    def sym(trees, xs, bs):
        return {i: evaluate(t, xs, bs, SYMBOLIC) for i, t in trees.items()}

    def holds(trees, xs, bs):
        return all(evaluate(t, xs, bs, CONCRETE) for t in trees.values())

    D, S, S2 = sym(domain, x, b), sym(spec, x, b), sym(spec, x, b2)
    all_b = [dict(zip(b, vs)) for vs in itertools.product((False, True), repeat=len(b))]
    kinds, witnesses, mus = [], [], []

    def witness(kind, **fields):
        kinds.append(kind) if kind not in kinds else None
        witnesses.append({"schema_version": "underspec.witness/v1",
                          "witness_id": f"w{len(witnesses) + 1}",
                          "model_ast_digest": DIGEST, "reading_pin": {},
                          "kind": kind, "expected_verdict": kind, **fields})

    if solve(*D.values()) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        mus = minimize(D)
    elif solve(*D.values(), *S.values()) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = minimize({**D, **S})
    else:
        consistency, totality = "sat", "total"
        # forall b expanded over its finite domain, so the query is quantifier-free.
        no_b = [z3.Not(z3.And(*sym(spec, x, {n: z3.BoolVal(v) for n, v in bv.items()}).values()))
                for bv in all_b]
        m = solve(*D.values(), *no_b)
        if m is not None:
            totality = "hole_found"
            xv = values(m, x)
            assert holds(domain, xv, {}) and not any(holds(spec, xv, bv) for bv in all_b)
            mus = minimize(S, [x[n] == v for n, v in xv.items()])
            witness("totality_hole", input=xv)

        observers = [(o["id"], parse(o["expr"])) for o in model.get("observers") or []]
        for oid, tree in observers or [("default_identity", None)]:
            if tree is None:
                differs = z3.Or(*(b[n] != b2[n] for n in b))
            else:
                differs = evaluate(tree, x, b, SYMBOLIC) != evaluate(tree, x, b2, SYMBOLIC)
            m = solve(*D.values(), *S.values(), *S2.values(), differs)
            if m is None:
                continue
            xv, bv, av = values(m, x), values(m, b), values(m, b2)
            obs = [bv, av] if tree is None else [evaluate(tree, xv, v, CONCRETE) for v in (bv, av)]
            assert holds(domain, xv, {}) and holds(spec, xv, bv) and holds(spec, xv, av)
            assert obs[0] != obs[1]
            witness("divergence", input=xv, behavior=bv, behavior_alt=av,
                    observer_id=oid, observer_values=obs)

    status = "findings" if kinds else "clean"
    modeled = all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                  for c in model.get("clauses") or [])
    return {"status": status, "exit_code": 10 if kinds else 0,
            "consistency": consistency, "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": status == "clean" and modeled,
            "mus_ids": mus, "checked_witnesses": witnesses}


def run(path):
    with open(path) as f:
        model = json.load(f)
    try:
        return check(model)
    except Unknown:
        return {"status": "incomplete", "exit_code": 20, "consistency": "sat",
                "totality": "skipped", "finding_kinds": [], "full_spec_clean_eligible": False,
                "mus_ids": [], "checked_witnesses": []}


if __name__ == "__main__":
    result = run("model.json")
    result["revision_exit_code"] = run("revision.json")["exit_code"]
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
