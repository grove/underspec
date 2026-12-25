"""Verify model.json with Z3. Supports the constructs this frozen model uses and
fails loudly on anything else, rather than silently skipping a check."""
import ast
import json
import operator
from types import SimpleNamespace

import z3

OPS = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
       ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}


class Unknown(Exception):
    pass


def evaluate(src, x, b):
    """Evaluate a comparison over Z3 terms or concrete integers."""
    def go(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            return getattr({"x": x, "b": b}[n.value.id], n.attr)
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            return OPS[type(n.ops[0])](go(n.left), go(n.comparators[0]))
        raise NotImplementedError(f"unsupported expression: {src}")
    return go(ast.parse(src, mode="eval").body)


def is_sat(bounds, constraints):
    s = z3.Solver()
    s.add(*bounds, *constraints)
    r = s.check()
    if r == z3.unknown:
        raise Unknown(s.reason_unknown())
    return r == z3.sat


def minimize(bounds, cs):
    core = dict(cs)
    for cid in sorted(cs):
        trial = {k: v for k, v in core.items() if k != cid}
        if not is_sat(bounds, trial.values()):
            core = trial
    assert not is_sat(bounds, core.values())
    for cid in core:
        assert is_sat(bounds, [v for k, v in core.items() if k != cid])
    return sorted(core)


def solve(m):
    for key in ("competing_readings", "consumer_assumptions", "observers",
                "permitted_variations"):
        if m.get(key):
            raise NotImplementedError(key)
    bounds, spaces = [], {}
    for ns, decls in (("x", m["inputs"]), ("b", m["behavior"])):
        terms = {}
        for name, d in decls.items():
            if d["type"] != "int" or "min" not in d or "max" not in d:
                raise NotImplementedError(f"type of {ns}.{name}")
            terms[name] = z3.Int(f"{ns}.{name}")
            bounds += [terms[name] >= d["min"], terms[name] <= d["max"]]
        spaces[ns] = SimpleNamespace(**terms)
    domain = {c["id"]: evaluate(c["expr"], spaces["x"], spaces["b"])
              for c in m["domain_constraints"]}

    if is_sat(bounds, domain.values()):
        raise NotImplementedError("non-empty domain: sat-only checks not implemented")
    mus = minimize(bounds, domain)

    # Independent check without Z3: brute-force the single finite input.
    (name, d), = m["inputs"].items()
    points = [SimpleNamespace(**{name: v}) for v in range(d["min"], d["max"] + 1)]
    exprs = {c["id"]: c["expr"] for c in m["domain_constraints"]}

    def admits(ids):
        return any(all(evaluate(exprs[i], p, None) for i in ids) for p in points)
    assert not admits(mus)
    assert all(admits([i for i in mus if i != drop]) for drop in mus)

    return {"status": "findings", "exit_code": 10, "consistency": "unsat",
            "totality": "skipped", "finding_kinds": ["inconsistent"],
            "full_spec_clean_eligible": False, "mus_ids": mus,
            "checked_witnesses": [], "revision_exit_code": None}


def main():
    with open("model.json") as f:
        m = json.load(f)
    try:
        result = solve(m)
    except Unknown:
        # Consistency is undecided here; "unsat" would be an unproven claim.
        result = {"status": "incomplete", "exit_code": 20, "consistency": None,
                  "totality": "skipped", "finding_kinds": [],
                  "full_spec_clean_eligible": False, "mus_ids": [],
                  "checked_witnesses": [], "revision_exit_code": None}
    with open("result.json", "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
