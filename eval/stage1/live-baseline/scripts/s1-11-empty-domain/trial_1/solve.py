"""Verifies model.json with Z3. Scoped to this frozen model: any construct or
outcome it does not handle raises instead of being silently skipped."""
import ast
import json
import operator

import z3

OPS = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
       ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}


def evaluate(node, env):
    """Evaluate a comparison over Z3 terms or concrete Python ints."""
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return OPS[type(node.ops[0])](evaluate(node.left, env),
                                      evaluate(node.comparators[0], env))
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return env[f"{node.value.id}.{node.attr}"]
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    raise NotImplementedError(ast.dump(node))


with open("model.json") as f:
    model = json.load(f)

env, bounds, ranges = {}, [], {}
for prefix, section in (("x", "inputs"), ("b", "behavior")):
    for name, spec in model[section].items():
        if spec["type"] != "int" or "min" not in spec or "max" not in spec:
            raise NotImplementedError(spec)
        key = f"{prefix}.{name}"
        env[key] = z3.Int(key)
        ranges[key] = range(spec["min"], spec["max"] + 1)
        bounds += [env[key] >= spec["min"], env[key] <= spec["max"]]

trees = {c["id"]: ast.parse(c["expr"], mode="eval").body
         for c in model["domain_constraints"]}


def check(ids):
    solver = z3.Solver()
    solver.add(*bounds)
    solver.add(*(evaluate(trees[i], env) for i in ids))
    verdict = solver.check()
    if verdict == z3.unknown:
        raise RuntimeError(f"solver returned unknown: {solver.reason_unknown()}")
    return verdict


def enumerated_sat(ids):
    """Z3-independent check; the domain here ranges over a single input."""
    (key,) = [k for k in ranges if k.startswith("x.")]
    return any(all(evaluate(trees[i], {key: v}) for i in ids) for v in ranges[key])


if check(trees) != z3.unsat:
    raise NotImplementedError("D(x) is satisfiable; remaining checks not implemented")

# D(x) is empty, so every later existential check is vacuous and has no witness.
mus = sorted(trees)
for cid in list(mus):
    rest = [i for i in mus if i != cid]
    if check(rest) == z3.unsat:
        mus = rest

assert check(mus) == z3.unsat and not enumerated_sat(mus)
for cid in mus:
    rest = [i for i in mus if i != cid]
    assert check(rest) == z3.sat and enumerated_sat(rest)

result = {
    "status": "findings",
    "exit_code": 10,
    "consistency": "unsat",
    "totality": "skipped",
    "finding_kinds": ["inconsistent"],
    "full_spec_clean_eligible": False,
    "mus_ids": mus,
    "checked_witnesses": [],
    "revision_exit_code": None,
}
with open("result.json", "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")
