"""Verify model.json with Z3 and write result.json.

Supports the fragment this frozen model uses (bool/enum variables, and/or/not/==/!=).
Anything outside it raises instead of being silently skipped.
"""
import ast
import itertools
import json

import z3

with open("model.json") as f:
    model = json.load(f)

for key in ("observers", "permitted_variations", "competing_readings", "consumer_assumptions"):
    if model.get(key):
        raise NotImplementedError(f"model section not supported: {key}")

DOMAINS, VARS, TYPING = {}, {}, []
for prefix, section in (("x", "inputs"), ("b", "behavior")):
    for name, decl in model[section].items():
        key = f"{prefix}.{name}"
        if decl["type"] == "bool":
            DOMAINS[key], VARS[key] = [False, True], z3.Bool(key)
        elif decl["type"] == "enum":
            DOMAINS[key], VARS[key] = decl["values"], z3.String(key)
            TYPING.append(z3.Or([VARS[key] == z3.StringVal(v) for v in decl["values"]]))
        else:
            raise NotImplementedError(f"type {decl['type']}")


def evaluate(node, env, symbolic):
    rec = lambda n: evaluate(n, env, symbolic)
    if isinstance(node, ast.Expression):
        return rec(node.body)
    if isinstance(node, ast.BoolOp):
        args = [rec(v) for v in node.values]
        is_and = isinstance(node.op, ast.And)
        if symbolic:
            return z3.And(args) if is_and else z3.Or(args)
        return all(args) if is_and else any(args)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        arg = rec(node.operand)
        return z3.Not(arg) if symbolic else not arg
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        lhs, rhs = rec(node.left), rec(node.comparators[0])
        if isinstance(node.ops[0], ast.Eq):
            return lhs == rhs
        if isinstance(node.ops[0], ast.NotEq):
            return lhs != rhs
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return env[f"{node.value.id}.{node.attr}"]
    if isinstance(node, ast.Constant) and isinstance(node.value, (bool, str)):
        return node.value
    raise NotImplementedError(ast.dump(node))


def load(section):
    return {c["id"]: ast.parse(c["expr"], mode="eval") for c in model.get(section, [])}


domain = load("domain_constraints")
spec = {**load("obligations"), **load("assumptions")}
trees = {**domain, **spec}
assert len(trees) == sum(
    len(model.get(s, [])) for s in ("domain_constraints", "obligations", "assumptions")
), "duplicate constraint IDs"
formulas = {i: evaluate(t, VARS, True) for i, t in trees.items()}


def check(ids):
    solver = z3.Solver()
    solver.add(TYPING)
    solver.add([formulas[i] for i in ids])
    return solver.check()


def brute_sat(ids):
    return any(
        all(evaluate(trees[i], dict(zip(DOMAINS, vals)), False) for i in ids)
        for vals in itertools.product(*DOMAINS.values())
    )


def minimize(ids):
    core = list(ids)
    for i in list(core):
        trial = [j for j in core if j != i]
        if check(trial) == z3.unsat:
            core = trial
    assert check(core) == z3.unsat and not brute_sat(core)
    for i in core:
        rest = [j for j in core if j != i]
        assert check(rest) == z3.sat and brute_sat(rest), f"core not minimal at {i}"
    return sorted(core)


def write(result):
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    print(json.dumps(result, indent=2))


domain_status = check(domain)
full_status = check(trees)
assert z3.unknown not in (domain_status, full_status), "solver returned unknown"
assert (domain_status == z3.sat) == brute_sat(domain)
assert (full_status == z3.sat) == brute_sat(trees)

if full_status == z3.sat:
    raise NotImplementedError("consistent model: totality/divergence checks required")

empty_domain = domain_status == z3.unsat
write({
    "status": "findings",
    "exit_code": 10,
    "consistency": "unsat",
    "totality": "skipped" if empty_domain else "hole_found",
    "finding_kinds": ["inconsistent"],
    "full_spec_clean_eligible": False,
    "mus_ids": minimize(domain if empty_domain else trees),
    "checked_witnesses": [],
    "revision_exit_code": None,
})
