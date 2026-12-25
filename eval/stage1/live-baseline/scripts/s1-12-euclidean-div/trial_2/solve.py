import ast
import itertools
import json
import operator

import z3

DIGEST = "sha256:ca5cfe6bf0cbf85518e832a7f623bda0793733da6319b1f3d177646829cb6d10"
CMP = {ast.GtE: operator.ge, ast.Gt: operator.gt, ast.LtE: operator.le,
       ast.Lt: operator.lt, ast.Eq: operator.eq, ast.NotEq: operator.ne}
ARITH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}


def py_div(a, b):
    r = a % abs(b)
    return (a - r) // b


# z3 Int division/modulo is Euclidean per SMT-LIB.
Z3_FUNCS = {"div": lambda a, b: a / b, "mod": lambda a, b: a % b}
PY_FUNCS = {"div": py_div, "mod": lambda a, b: a % abs(b)}


def evaluate(expr, x, b, funcs):
    """Evaluate the integer comparison fragment; reject anything else."""
    def go(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": x, "b": b}[n.value.id][n.attr]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -go(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in ARITH:
            return ARITH[type(n.op)](go(n.left), go(n.right))
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            return CMP[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        if isinstance(n, ast.Call) and n.func.id in funcs:
            return funcs[n.func.id](*map(go, n.args))
        raise NotImplementedError(ast.dump(n))
    return go(ast.parse(expr, mode="eval").body)


def write(result):
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


def write_incomplete():
    write({"status": "incomplete", "exit_code": 20, "consistency": None, "totality": "skipped",
           "finding_kinds": [], "full_spec_clean_eligible": False, "mus_ids": [],
           "checked_witnesses": [], "revision_exit_code": None})
    return 20


def check(*cs):
    s = z3.Solver()
    s.add(*cs)
    r = s.check()
    if r == z3.unknown:
        raise SystemExit(write_incomplete())
    return s.model() if r == z3.sat else None


def shrink(named, *fixed):
    keep = dict(named)
    for cid in sorted(named):
        rest = {k: v for k, v in keep.items() if k != cid}
        if check(*fixed, *rest.values()) is None:
            keep = rest
    return sorted(keep)


def values(decl):
    if decl["type"] != "int":
        raise NotImplementedError(decl["type"])
    return decl["values"] if "values" in decl else range(decl["min"], decl["max"] + 1)


def main():
    model = json.load(open("model.json"))
    for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
        if model.get(key):
            raise NotImplementedError(key)
    inputs, behavior = model["inputs"], model["behavior"]
    dom = model.get("domain_constraints", [])
    obl = model["obligations"] + model.get("assumptions", [])

    def mk(decls, prefix):
        vs = {k: z3.Int(f"{prefix}.{k}") for k in decls}
        return vs, z3.And([z3.Or([vs[k] == v for v in values(d)]) for k, d in decls.items()])

    x, tx = mk(inputs, "x")
    b, tb = mk(behavior, "b")
    b2, tb2 = mk(behavior, "b_alt")

    def enc(cs, bb):
        return {c["id"]: evaluate(c["expr"], x, bb, Z3_FUNCS) for c in cs}

    D, S, S2 = enc(dom, b), enc(obl, b), enc(obl, b2)

    def concrete(m, vs):
        return {k: m.eval(v, model_completion=True).as_long() for k, v in vs.items()}

    def holds(cs, xv, bv):
        return all(evaluate(c["expr"], xv, bv, PY_FUNCS) for c in cs)

    def in_type(decls, v):
        return v.keys() == decls.keys() and all(v[k] in values(d) for k, d in decls.items())

    def space(decls):
        return [dict(zip(decls, t)) for t in itertools.product(*map(values, decls.values()))]

    kinds, mus, wits = [], [], []

    def witness(kind, **fields):
        wits.append({"schema_version": "underspec.witness/v1", "witness_id": f"w{len(wits) + 1}",
                     "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
                     "expected_verdict": kind, **fields})

    if check(tx, *D.values()) is None:
        consistency, totality = "unsat", "skipped"
        kinds.append("inconsistent")
        mus = shrink(D, tx)
    elif check(tx, tb, *D.values(), *S.values()) is None:
        consistency, totality = "unsat", "hole_found"
        kinds.append("inconsistent")
        mus = shrink({**D, **S}, tx, tb)
    else:
        consistency, totality = "sat", "total"
        # Expand the universal over the finite behavior space.
        no_b = [z3.Not(z3.substitute(z3.And(*S.values()),
                                     *[(b[k], z3.IntVal(v)) for k, v in bv.items()]))
                for bv in space(behavior)]
        m = check(tx, *D.values(), *no_b)
        if m is not None:
            totality = "hole_found"
            kinds.append("totality_hole")
            xv = concrete(m, x)
            mus = shrink(S, tb, *[x[k] == v for k, v in xv.items()])
            witness("totality_hole", input=xv)
        m = check(tx, tb, tb2, *D.values(), *S.values(), *S2.values(),
                  z3.Or([b[k] != b2[k] for k in b]))
        if m is not None:
            kinds.append("divergence")
            bv, bw = concrete(m, b), concrete(m, b2)
            witness("divergence", input=concrete(m, x), behavior=bv, behavior_alt=bw,
                    observer_id="default_identity", observer_values=[bv, bw])

    for w in wits:
        xv = w["input"]
        assert in_type(inputs, xv) and holds(dom, xv, {})
        if w["kind"] == "divergence":
            p, q = w["behavior"], w["behavior_alt"]
            assert p != q and w["observer_values"] == [p, q]
            assert all(in_type(behavior, v) and holds(obl, xv, v) for v in (p, q))
        else:
            assert not any(holds(obl, xv, v) for v in space(behavior))

    # Cross-check the verdicts by exhaustive enumeration, independent of Z3.
    counts = [sum(holds(obl, xv, v) for v in space(behavior))
              for xv in space(inputs) if holds(dom, xv, {})]
    assert (consistency == "sat") == any(counts)
    if consistency == "sat":
        assert (totality == "total") == all(counts)
        assert ("divergence" in kinds) == any(c > 1 for c in counts)

    clean = not kinds
    covered = all(c.get("status") not in ("unmodeled_unsupported", "abstracted")
                  for c in model["clauses"] + model.get("coverage", []))
    return {"status": "clean" if clean else "findings", "exit_code": 0 if clean else 10,
            "consistency": consistency, "totality": totality, "finding_kinds": kinds,
            "full_spec_clean_eligible": clean and covered, "mus_ids": mus,
            "checked_witnesses": wits, "revision_exit_code": None}


if __name__ == "__main__":
    write(main())
