"""Verify model.json (bool/enum fragment) with Z3 and write result.json."""
import ast
import itertools
import json

from z3 import (And, Bool, BoolVal, Const, EnumSort, Not, Or, Solver, is_true,
                sat, simplify, substitute, unknown, unsat)

DIGEST = "sha256:70c0413130f6990cae814d1cc066355c32f97c4dd1783c93c7fcf8968b3a46be"


class Unknown(Exception):
    pass


with open("model.json") as f:
    model = json.load(f)

for section in ("observers", "permitted_variations", "competing_readings",
                "consumer_assumptions"):
    if model.get(section):
        raise NotImplementedError(f"section not supported: {section}")


def declare(prefix, decls):
    """Return name -> (z3 constant, {python value: z3 value})."""
    out = {}
    for name, d in decls.items():
        full = f"{prefix}.{name}"
        if d["type"] == "bool":
            out[name] = (Bool(full), {v: BoolVal(v) for v in (False, True)})
        elif d["type"] == "enum":
            sort, vals = EnumSort(f"{full}.sort", d["values"])
            out[name] = (Const(full, sort), dict(zip(d["values"], vals)))
        else:
            raise NotImplementedError(f"type not supported: {d['type']}")
    return out


X = declare("x", model["inputs"])
B = declare("b", model["behavior"])


def compile_expr(text):
    def go(n):
        if isinstance(n, ast.BoolOp):
            return (And if isinstance(n.op, ast.And) else Or)(*map(go, n.values))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return Not(go(n.operand))
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return {"x": X, "b": B}[n.value.id][n.attr][0]
        raise NotImplementedError(f"expression not supported: {text}")
    return go(ast.parse(text, mode="eval").body)


def load(section):
    return {c["id"]: compile_expr(c["expr"]) for c in model.get(section, [])}


domain = load("domain_constraints")
spec = {**load("obligations"), **load("assumptions")}


def check(*constraints):
    s = Solver()
    s.add(*constraints)
    r = s.check()
    if r == unknown:
        raise Unknown(s.reason_unknown())
    return r, (s.model() if r == sat else None)


def minimize(constraints, fixed=()):
    core = dict(constraints)
    for cid in list(core):
        rest = [e for k, e in core.items() if k != cid]
        if check(*fixed, *rest)[0] == unsat:
            del core[cid]
    assert check(*fixed, *core.values())[0] == unsat
    for cid in core:
        assert check(*fixed, *(e for k, e in core.items() if k != cid))[0] == sat
    return sorted(core)


def assignments(vs):
    return [dict(zip(vs, c)) for c in itertools.product(*(v[1] for v in vs.values()))]


def pairs(vs, a):
    return [(vs[k][0], vs[k][1][v]) for k, v in a.items()]


def holds(constraints, *subs):
    flat = [p for s in subs for p in s]
    return all(is_true(simplify(substitute(e, *flat))) for e in constraints.values())


def decode(m, vs):
    return {k: next(p for p, z in vals.items()
                    if m.eval(c, model_completion=True).eq(z))
            for k, (c, vals) in vs.items()}


def witness(kind, wid, **fields):
    return {"schema_version": "underspec.witness/v1", "witness_id": wid,
            "model_ast_digest": DIGEST, "reading_pin": {}, "kind": kind,
            "expected_verdict": kind, **fields}


result = {"status": "incomplete", "exit_code": 20, "consistency": "unsat",
          "totality": "skipped", "finding_kinds": [],
          "full_spec_clean_eligible": False, "mus_ids": [],
          "checked_witnesses": [], "revision_exit_code": None}
kinds, wits = result["finding_kinds"], result["checked_witnesses"]
xs, bs = assignments(X), assignments(B)

try:
    if check(*domain.values())[0] == unsat:
        assert not any(holds(domain, pairs(X, x)) for x in xs)
        kinds.append("inconsistent")
        result["mus_ids"] = minimize(domain)
    elif check(*domain.values(), *spec.values())[0] == unsat:
        # Independent exhaustive confirmation over the finite domains.
        assert not any(holds({**domain, **spec}, pairs(X, x), pairs(B, b))
                       for x in xs for b in bs)
        result["totality"] = "hole_found"
        kinds.append("inconsistent")
        result["mus_ids"] = minimize({**domain, **spec})
    else:
        result["consistency"] = "sat"
        S = And(*spec.values())

        # Expand "forall b" over the finite behavior domain.
        r, m = check(*domain.values(),
                     *(Not(substitute(S, *pairs(B, b))) for b in bs))
        result["totality"] = "hole_found" if r == sat else "total"
        if r == sat:
            x = decode(m, X)
            assert holds(domain, pairs(X, x))
            assert not any(holds(spec, pairs(X, x), pairs(B, b)) for b in bs)
            kinds.append("totality_hole")
            wits.append(witness("totality_hole", f"w{len(wits) + 1}", input=x))
            result["mus_ids"] = minimize(spec, [c == v for c, v in pairs(X, x)])

        alt = {k: (Const(f"b_alt.{k}", c.sort()), vals) for k, (c, vals) in B.items()}
        ren = [(B[k][0], alt[k][0]) for k in B]
        r, m = check(*domain.values(), S, substitute(S, *ren),
                     Or(*(p != q for p, q in ren)))
        if r == sat:
            x, b, b2 = decode(m, X), decode(m, B), decode(m, alt)
            assert b != b2 and holds(domain, pairs(X, x))
            assert all(holds(spec, pairs(X, x), pairs(B, y)) for y in (b, b2))
            kinds.append("divergence")
            wits.append(witness("divergence", f"w{len(wits) + 1}", input=x,
                                behavior=b, behavior_alt=b2,
                                observer_id="default_identity",
                                observer_values=[b, b2]))
    result["status"], result["exit_code"] = ("findings", 10) if kinds else ("clean", 0)
except Unknown as e:
    print("solver returned unknown:", e)

unsupported = any(c.get("status") in ("unmodeled_unsupported", "abstracted")
                  for sec in (model["clauses"], model.get("coverage") or [])
                  for c in (sec.values() if isinstance(sec, dict) else sec)
                  if isinstance(c, dict))
result["full_spec_clean_eligible"] = result["status"] == "clean" and not unsupported

with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
