"""Z3 checks for model.json (int/bool scalars; unsupported features raise)."""
import ast
import itertools
import json
import operator
import z3

DIGEST = "sha256:56070641363368b3959518e9e4bccf81d845ca5d489e2f6f660ffb8dc69c8a3f"
OPS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
       ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
       ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}


class Unknown(Exception):
    pass


def euclid_div(a, b):
    if z3.is_expr(a) or z3.is_expr(b):
        return a / b  # Z3 Int division is Euclidean
    return (a - a % abs(b)) // b


def euclid_mod(a, b):
    return a % b if z3.is_expr(a) or z3.is_expr(b) else a % abs(b)


def evaluate(node, x, b):
    """Evaluate an expression over Z3 terms or over concrete Python values."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return {"x": x, "b": b}[node.value.id][node.attr]
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return OPS[type(node.ops[0])](evaluate(node.left, x, b),
                                      evaluate(node.comparators[0], x, b))
    if isinstance(node, ast.BinOp):
        return OPS[type(node.op)](evaluate(node.left, x, b), evaluate(node.right, x, b))
    if isinstance(node, ast.Call) and node.func.id in ("div", "mod"):
        fn = euclid_div if node.func.id == "div" else euclid_mod
        return fn(*(evaluate(a, x, b) for a in node.args))
    raise NotImplementedError(ast.dump(node))


def values(spec):
    if spec["type"] == "bool":
        return [False, True]
    if spec["type"] == "int":
        return spec.get("values") or list(range(spec["min"], spec["max"] + 1))
    raise NotImplementedError(spec["type"])


def declare(specs, prefix):
    return {n: (z3.Bool if s["type"] == "bool" else z3.Int)(f"{prefix}.{n}")
            for n, s in specs.items()}


def bounds(specs, vs):
    return [z3.Or([vs[n] == v for v in values(s)]) for n, s in specs.items()]


def assignments(specs):
    for combo in itertools.product(*(values(s) for s in specs.values())):
        yield dict(zip(specs, combo))


def solve(*constraints):
    """Return a Z3 model, or None when UNSAT."""
    s = z3.Solver()
    s.add(*constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return s.model() if r == z3.sat else None


def concrete(m, vs):
    out = {}
    for n, v in vs.items():
        val = m.eval(v, model_completion=True)
        out[n] = z3.is_true(val) if z3.is_bool(v) else val.as_long()
    return out


def mus(named, background):
    core = dict(named)
    for cid in list(core):
        if solve(*background, *(c for k, c in core.items() if k != cid)) is None:
            del core[cid]
    return sorted(core)


def main():
    with open("model.json") as f:
        model = json.load(f)
    for key in ("observers", "permitted_variations", "competing_readings",
                "consumer_assumptions"):
        if model.get(key):
            raise NotImplementedError(key)

    xs, bs = model["inputs"], model["behavior"]
    parse = lambda key: {c["id"]: ast.parse(c["expr"], mode="eval").body
                         for c in model.get(key, [])}
    dom = parse("domain_constraints")
    obl = {**parse("obligations"), **parse("assumptions")}

    X, B, B2 = declare(xs, "x"), declare(bs, "b"), declare(bs, "b_alt")
    xb, bb, bb2 = bounds(xs, X), bounds(bs, B), bounds(bs, B2)
    D = {k: evaluate(e, X, B) for k, e in dom.items()}
    S = lambda x, b: {k: evaluate(e, x, b) for k, e in obl.items()}
    ok = lambda es, x, b: all(evaluate(e, x, b) for e in es.values())

    kinds, core, wits = [], [], []

    def witness(kind, **fields):
        wits.append({"schema_version": "underspec.witness/v1",
                     "witness_id": f"w{len(wits) + 1}", "kind": kind,
                     "model_ast_digest": DIGEST, "reading_pin": {},
                     "expected_verdict": kind, **fields})

    consistency, totality, status = "sat", "total", None
    try:
        if solve(*xb, *D.values()) is None:
            consistency, totality = "unsat", "skipped"
            kinds.append("inconsistent")
            core = mus(D, xb)
        elif solve(*xb, *bb, *D.values(), *S(X, B).values()) is None:
            consistency, totality = "unsat", "hole_found"
            kinds.append("inconsistent")
            core = mus({**D, **S(X, B)}, xb + bb)
        else:
            # Finite behavior domain: expand "forall b" explicitly.
            none_ok = [z3.Not(z3.And(*S(X, b).values())) for b in assignments(bs)]
            m = solve(*xb, *D.values(), *none_ok)
            if m is not None:
                x = concrete(m, X)
                assert ok(dom, x, {}) and not any(ok(obl, x, b) for b in assignments(bs))
                totality = "hole_found"
                kinds.append("totality_hole")
                core = mus(S(X, B), bb + [X[n] == v for n, v in x.items()])
                witness("totality_hole", input=x)

            m = solve(*xb, *bb, *bb2, *D.values(), *S(X, B).values(),
                      *S(X, B2).values(), z3.Or([B[n] != B2[n] for n in bs]))
            if m is not None:
                x, b, b2 = concrete(m, X), concrete(m, B), concrete(m, B2)
                assert ok(dom, x, b) and ok(obl, x, b) and ok(obl, x, b2) and b != b2
                kinds.append("divergence")
                witness("divergence", input=x, behavior=b, behavior_alt=b2,
                        observer_id="default_identity", observer_values=[b, b2])

        # Independent exhaustive cross-check without Z3.
        counts = [sum(ok(obl, x, b) for b in assignments(bs))
                  for x in assignments(xs) if ok(dom, x, {})]
        assert (consistency == "sat") == any(counts)
        if consistency == "sat":
            assert (totality == "total") == all(counts)
            assert ("divergence" in kinds) == any(c > 1 for c in counts)
        print(f"brute force: {len(counts)} inputs, admissible behaviors per input "
              f"min={min(counts, default=0)} max={max(counts, default=0)}")
    except Unknown as e:
        print("solver returned unknown:", e)
        status = "incomplete"

    status = status or ("findings" if kinds else "clean")
    eligible = status == "clean" and not any(
        c.get("status") in ("unmodeled_unsupported", "abstracted")
        for c in model["clauses"] + model.get("coverage", []))
    result = {"status": status,
              "exit_code": {"clean": 0, "findings": 10, "incomplete": 20}[status],
              "consistency": consistency, "totality": totality,
              "finding_kinds": kinds, "full_spec_clean_eligible": eligible,
              "mus_ids": core, "checked_witnesses": wits, "revision_exit_code": None}
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
