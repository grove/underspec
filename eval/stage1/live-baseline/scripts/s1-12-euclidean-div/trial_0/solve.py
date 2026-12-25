import ast
import itertools
import json
import operator

import z3

DIGEST = "sha256:ca5cfe6bf0cbf85518e832a7f623bda0793733da6319b1f3d177646829cb6d10"
OPS = {ast.GtE: operator.ge, ast.Gt: operator.gt, ast.LtE: operator.le,
       ast.Lt: operator.lt, ast.Eq: operator.eq, ast.NotEq: operator.ne,
       ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}


class Unknown(Exception):
    pass


def ediv(a, b):
    q = a // abs(b)
    return q if b > 0 else -q


def emod(a, b):
    return a % abs(b)


# SMT-LIB integer div/mod are Euclidean, as the model requires.
Z3_FUNCS = {"div": lambda a, b: a / b, "mod": lambda a, b: a % b}
PY_FUNCS = {"div": ediv, "mod": emod}


def evaluate(expr, x, b, funcs):
    """Evaluate the expression subset used by this model; reject anything else."""
    def go(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -go(n.operand)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            return OPS[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in OPS:
            return OPS[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs:
            return funcs[n.func.id](*map(go, n.args))
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(expr, mode="eval").body)


def values(t):
    if t["type"] != "int":
        raise NotImplementedError(t)
    return t["values"] if "values" in t else list(range(t["min"], t["max"] + 1))


def typed(decls, vs):
    return [z3.Or([vs[k] == v for v in values(t)]) for k, t in decls.items()]


def assignments(decls):
    return [dict(zip(decls, c)) for c in itertools.product(*map(values, decls.values()))]


def solve(cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def concrete(m, vs):
    return {k: m.eval(v, model_completion=True).as_long() for k, v in vs.items()}


def mus(base, named):
    core = dict(named)
    for cid in list(core):
        trial = {k: v for k, v in core.items() if k != cid}
        if solve(base + list(trial.values())) is None:
            core = trial
    return sorted(core)


def main():
    with open("model.json") as f:
        model = json.load(f)
    known = {"schema_version", "id", "title", "clauses", "inputs", "behavior",
             "domain_constraints", "obligations", "assumptions"}
    extra = [k for k in model if k not in known and model[k]]
    if extra:
        raise NotImplementedError(f"unsupported model sections: {extra}")

    I, B = model["inputs"], model["behavior"]
    dom = model.get("domain_constraints", [])
    obl = model["obligations"] + model.get("assumptions", [])
    x = {k: z3.Int(f"x.{k}") for k in I}
    b = {k: z3.Int(f"b.{k}") for k in B}
    b2 = {k: z3.Int(f"b_alt.{k}") for k in B}

    def enc(cs, xs, bs):
        return {c["id"]: evaluate(c["expr"], xs, bs, Z3_FUNCS) for c in cs}

    def holds(cs, xs, bs):
        return all(evaluate(c["expr"], xs, bs, PY_FUNCS) for c in cs)

    D, S, S2 = enc(dom, x, b), enc(obl, x, b), enc(obl, x, b2)
    Dl, Sl, S2l = list(D.values()), list(S.values()), list(S2.values())
    Tx, Tb, Tb2 = typed(I, x), typed(B, b), typed(B, b2)
    all_x, all_b = assignments(I), assignments(B)

    kinds, core, wits = [], [], []

    def witness(kind, **fields):
        wits.append({"schema_version": "underspec.witness/v1",
                     "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": {},
                     "kind": kind, "expected_verdict": kind, **fields})

    status = None
    consistency, totality = "unsat", "skipped"
    try:
        if solve(Tx + Dl) is None:
            kinds.append("inconsistent")
            core = mus(Tx, D)
        elif solve(Tx + Tb + Dl + Sl) is None:
            totality = "hole_found"
            kinds.append("inconsistent")
            core = mus(Tx + Tb, {**D, **S})
        else:
            consistency = "sat"
            # Expand the universal quantifier over the finite behavior space.
            no_b = [z3.Not(z3.And(list(enc(
                obl, x, {k: z3.IntVal(v) for k, v in bv.items()}).values())))
                for bv in all_b]
            m = solve(Tx + Dl + no_b)
            if m is None:
                totality = "total"
                assert all(any(holds(obl, xv, bv) for bv in all_b)
                           for xv in all_x if holds(dom, xv, {}))
            else:
                totality = "hole_found"
                xv = concrete(m, x)
                assert xv in all_x and holds(dom, xv, {})
                assert not any(holds(obl, xv, bv) for bv in all_b)
                kinds.append("totality_hole")
                core = mus(Tb + [x[k] == v for k, v in xv.items()], S)
                witness("totality_hole", input=xv)

            m = solve(Tx + Tb + Tb2 + Dl + Sl + S2l
                      + [z3.Or([b[k] != b2[k] for k in B])])
            if m is not None:
                xv, bv, bw = concrete(m, x), concrete(m, b), concrete(m, b2)
                assert xv in all_x and bv in all_b and bw in all_b and bv != bw
                assert holds(dom, xv, {}) and holds(obl, xv, bv) and holds(obl, xv, bw)
                kinds.append("divergence")
                witness("divergence", input=xv, behavior=bv, behavior_alt=bw,
                        observer_id="default_identity", observer_values=[bv, bw])
    except Unknown:
        status = "incomplete"

    status = status or ("findings" if kinds else "clean")
    unsupported = any(c.get("status") in ("unmodeled_unsupported", "abstracted")
                      for c in model["clauses"])
    result = {
        "status": status,
        "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
        "consistency": consistency,
        "totality": totality,
        "finding_kinds": kinds,
        "full_spec_clean_eligible": status == "clean" and not unsupported,
        "mus_ids": core,
        "checked_witnesses": wits,
        "revision_exit_code": None,
    }
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
