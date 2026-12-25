"""Check model.json / revision.json with Z3. Supports the boolean fragment
these files use; anything else raises rather than being silently ignored."""
import itertools
import json
import re
import z3

DIGEST = "sha256:3764a5c56c6d533525b1ac8975075bf6ecc7e69bd906bb98aea1e97ba11dacb2"
KNOWN_KEYS = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
              "domain_constraints", "obligations", "assumptions", "observers", "coverage"}
TOKEN = re.compile(r"\s*(==|!=|[()]|[xb]\.\w+|\w+)")


class Unknown(Exception):
    pass


def parse(src):
    toks, pos = [], 0
    src = src.strip()
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise ValueError(f"cannot tokenize {src[pos:]!r}")
        toks.append(m.group(1))
        pos = m.end()
    i = 0

    def peek():
        return toks[i] if i < len(toks) else None

    def take():
        nonlocal i
        i += 1
        return toks[i - 1]

    def left(op, sub):
        def rule():
            n = sub()
            while peek() == op:
                take()
                n = (op, n, sub())
            return n
        return rule

    def atom():
        t = take()
        if t == "(":
            n = iff()
            if take() != ")":
                raise ValueError("expected )")
            return n
        if t in ("true", "false"):
            return ("lit", t == "true")
        if t[:2] in ("x.", "b."):
            return ("var", t)
        raise ValueError(f"unsupported token {t!r}")

    def cmp():
        n = atom()
        if peek() in ("==", "!="):
            op = take()
            n = (op, n, atom())
        return n

    def neg():
        if peek() == "not":
            take()
            return ("not", neg())
        return cmp()

    disj = left("or", left("and", neg))

    def imp():
        n = disj()
        if peek() == "implies":
            take()
            n = ("implies", n, imp())
        return n

    iff = left("iff", imp)
    n = iff()
    if i != len(toks):
        raise ValueError(f"trailing tokens {toks[i:]}")
    return n


Z3_OPS = {"and": z3.And, "or": z3.Or, "not": z3.Not, "implies": z3.Implies,
          "iff": lambda a, b: a == b, "==": lambda a, b: a == b, "!=": lambda a, b: a != b}
PY_OPS = {"and": lambda a, b: a and b, "or": lambda a, b: a or b, "not": lambda a: not a,
          "implies": lambda a, b: (not a) or b, "iff": lambda a, b: a == b,
          "==": lambda a, b: a == b, "!=": lambda a, b: a != b}


def ev(n, env, ops, lit):
    if n[0] == "lit":
        return lit(n[1])
    if n[0] == "var":
        return env[n[1]]
    return ops[n[0]](*(ev(k, env, ops, lit) for k in n[1:]))


def to_z3(n, x, b):
    return ev(n, {**x, **b}, Z3_OPS, z3.BoolVal)


def to_py(n, x, b):
    env = {**{f"x.{k}": v for k, v in x.items()}, **{f"b.{k}": v for k, v in b.items()}}
    return ev(n, env, PY_OPS, bool)


def solve(*cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def shrink(named, *fixed):
    """Deletion-based MUS of an UNSAT set {id: formula}."""
    core = dict(named)
    for k in list(named):
        rest = [f for j, f in core.items() if j != k]
        if solve(*fixed, *rest) is None:
            del core[k]
    return sorted(core)


def check(model):
    extra = {k for k in model if k not in KNOWN_KEYS and model[k]}
    if extra:
        raise NotImplementedError(f"unsupported model sections: {extra}")
    for name, d in {**model["inputs"], **model["behavior"]}.items():
        if d["type"] != "bool":
            raise NotImplementedError(f"{name}: type {d['type']}")

    def consts(prefix, names, tag=""):
        return {f"{prefix}.{k}": z3.Bool(f"{prefix}.{k}{tag}") for k in names}

    x = consts("x", model["inputs"])
    b, b2 = consts("b", model["behavior"]), consts("b", model["behavior"], "_alt")

    def value(m, vs):
        return {k[2:]: z3.is_true(m.eval(v, model_completion=True)) for k, v in vs.items()}

    dom = {c["id"]: parse(c["expr"]) for c in model.get("domain_constraints", [])}
    obl = {c["id"]: parse(c["expr"])
           for key in ("obligations", "assumptions") for c in model.get(key, [])}
    obs = {o["id"]: parse(o["expr"]) for o in model.get("observers", [])}
    D = {k: to_z3(n, x, {}) for k, n in dom.items()}

    def S(beh):
        return {k: to_z3(n, x, beh) for k, n in obl.items()}

    kinds, wits, mus = [], [], []

    def witness(kind, **kw):
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                     "expected_verdict": kind, **kw})

    if solve(*D.values()) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        mus = shrink(D)
    elif solve(*D.values(), *S(b).values()) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = shrink({**D, **S(b)})
    else:
        consistency, totality = "sat", "total"
        # Forall over b is expanded over its finite domain, so no quantifiers.
        no_b = [z3.Not(z3.And(*S(dict(zip(b, map(z3.BoolVal, vs)))).values()))
                for vs in itertools.product([False, True], repeat=len(b))]
        m = solve(*D.values(), *no_b)
        if m is not None:
            totality = "hole_found"
            kinds.append("totality_hole")
            xv = value(m, x)
            witness("totality_hole", input=xv)
            mus = shrink(S(b), *(x[f"x.{k}"] == v for k, v in xv.items()))
        for oid, n in (obs or {"default_identity": None}).items():
            differ = (z3.Or(*(b[k] != b2[k] for k in b)) if n is None
                      else to_z3(n, x, b) != to_z3(n, x, b2))
            m = solve(*D.values(), *S(b).values(), *S(b2).values(), differ)
            if m is not None:
                if "divergence" not in kinds:
                    kinds.append("divergence")
                xv, bv, bw = value(m, x), value(m, b), value(m, b2)
                vals = [bv, bw] if n is None else [to_py(n, xv, bv), to_py(n, xv, bw)]
                witness("divergence", input=xv, behavior=bv, behavior_alt=bw,
                        observer_id=oid, observer_values=vals)

    # Replay witnesses with the plain-Python evaluator, independent of Z3.
    def admissible(xv, bv):
        return all(to_py(n, xv, bv) for n in obl.values())

    for w in wits:
        xv = w["input"]
        ok = all(to_py(n, xv, {}) for n in dom.values())
        if w["kind"] == "divergence":
            ok = (ok and admissible(xv, w["behavior"]) and admissible(xv, w["behavior_alt"])
                  and w["observer_values"][0] != w["observer_values"][1])
        else:
            ok = ok and not any(admissible(xv, dict(zip(model["behavior"], vs)))
                                for vs in itertools.product([False, True], repeat=len(b)))
        if not ok:
            raise AssertionError(f"witness failed replay: {w}")

    cov = model.get("coverage") or {}
    entries = model["clauses"] + (cov.get("clauses", []) if isinstance(cov, dict) else cov)
    lossy = any(c.get("status") in ("unmodeled_unsupported", "abstracted") for c in entries)
    return {"status": "findings" if kinds else "clean", "exit_code": 10 if kinds else 0,
            "consistency": consistency, "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": not kinds and not lossy,
            "mus_ids": mus, "checked_witnesses": wits}


def load(path):
    with open(path) as f:
        return json.load(f)


def main():
    try:
        result = check(load("model.json"))
    except Unknown:
        result = {"status": "incomplete", "exit_code": 20, "consistency": None, "totality": None,
                  "finding_kinds": [], "full_spec_clean_eligible": False, "mus_ids": [],
                  "checked_witnesses": []}
    try:
        result["revision_exit_code"] = check(load("revision.json"))["exit_code"]
    except Unknown:
        result["revision_exit_code"] = 20
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
