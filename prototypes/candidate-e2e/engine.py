#!/usr/bin/env python3
"""
PROTOTYPE (throwaway) — End-to-end candidate engine for Underspec (issue #13).
Demonstrates ADR-0001 through ADR-0004 together on representative corpus cases:
  - ADR-0001: Thin JSON declarative envelope + strict pure-expression parser
              -> canonical typed JSON AST (sha256) + SMT-LIB 2 lowering.
  - ADR-0002: Seven primitives on Z3 (via SMT-LIB 2), tiered totality (3-valued),
              deterministic deletion-based MUS, O(1) pure-AST concrete witness
              replay outside Z3, honestly bounded divergence counts.
  - ADR-0003: Auto-generated default_identity observer, pure projection
              Observation Equivalence, first-class Permitted Variation,
              optional Consumer Assumptions entailment check.
  - ADR-0004: Pre-formalization clause inventory, mandatory source_clauses
              provenance (rejects orphans), hard obligations/assumptions split,
              solver-deduplicated competing readings with Splitting Witnesses,
              five-bucket non-collapsible Coverage Ledger, and Model Trust Gate.

Do NOT treat as production code. Runs on Python stdlib + z3-solver only.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import sys
from pathlib import Path
from typing import Any

import z3

# ---------------------------------------------------------------------------
# 1. Strict pure-expression lexer & recursive-descent parser (no eval!)
# ---------------------------------------------------------------------------

TOKEN_SPEC = [
    ("WS", r"\s+"),
    ("OP2", r"==|!=|<=|>=|=>|<=>"),
    ("OP1", r"[+\-*(),{}\[\]=<>:.]"),
    ("STRING", r'"[^"]*"'),
    ("INT", r"-?\d+"),
    ("IDENT", r"[A-Za-z_][A-Za-z0-9_]*"),
]
TOKEN_RE = re.compile("|".join(f"(?P<{k}>{v})" for k, v in TOKEN_SPEC))
KEYWORDS = {"and", "or", "not", "implies", "iff", "if", "then", "else", "in", "true", "false"}


def tokenize(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise ValueError(f"Unexpected character {text[pos]!r} at pos {pos} in {text!r}")
        kind = m.lastgroup
        val = m.group()
        pos = m.end()
        if kind == "WS":
            continue
        if kind == "IDENT" and val in KEYWORDS:
            tokens.append((val.upper(), val))
        else:
            tokens.append((kind, val))
    tokens.append(("EOF", ""))
    return tokens


class Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = tokenize(text)
        self.pos = 0

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.pos]

    def eat(self, expected_kind: str | None = None, expected_val: str | None = None) -> tuple[str, str]:
        kind, val = self.peek()
        if expected_kind and kind != expected_kind:
            raise ValueError(f"Expected {expected_kind}, got {kind}({val!r}) in {self.text!r}")
        if expected_val and val != expected_val:
            raise ValueError(f"Expected {expected_val!r}, got {val!r} in {self.text!r}")
        self.pos += 1
        return kind, val

    def parse(self) -> dict[str, Any]:
        node = self.parse_if()
        if self.peek()[0] != "EOF":
            raise ValueError(f"Trailing token {self.peek()} in {self.text!r}")
        return node

    def parse_if(self) -> dict[str, Any]:
        if self.peek()[0] == "IF":
            self.eat("IF")
            cond = self.parse_if()
            self.eat("THEN")
            then_e = self.parse_if()
            self.eat("ELSE")
            else_e = self.parse_if()
            return {"op": "ite", "cond": cond, "then": then_e, "else": else_e}
        return self.parse_iff()

    def parse_iff(self) -> dict[str, Any]:
        left = self.parse_implies()
        while self.peek()[0] == "IFF" or (self.peek() == ("OP2", "<=>")):
            self.eat()
            right = self.parse_implies()
            left = {"op": "iff", "args": [left, right]}
        return left

    def parse_implies(self) -> dict[str, Any]:
        left = self.parse_or()
        if self.peek()[0] == "IMPLIES" or (self.peek() == ("OP2", "=>")):
            self.eat()
            right = self.parse_implies()
            return {"op": "implies", "args": [left, right]}
        return left

    def parse_or(self) -> dict[str, Any]:
        args = [self.parse_and()]
        while self.peek()[0] == "OR":
            self.eat("OR")
            args.append(self.parse_and())
        return args[0] if len(args) == 1 else {"op": "or", "args": args}

    def parse_and(self) -> dict[str, Any]:
        args = [self.parse_not()]
        while self.peek()[0] == "AND":
            self.eat("AND")
            args.append(self.parse_not())
        return args[0] if len(args) == 1 else {"op": "and", "args": args}

    def parse_not(self) -> dict[str, Any]:
        if self.peek()[0] == "NOT":
            self.eat("NOT")
            return {"op": "not", "args": [self.parse_not()]}
        return self.parse_cmp()

    def parse_cmp(self) -> dict[str, Any]:
        left = self.parse_add()
        kind, val = self.peek()
        if kind == "IN":
            self.eat("IN")
            right = self.parse_primary()
            return {"op": "in", "args": [left, right]}
        if (kind == "OP2" and val in {"==", "!=", "<=", ">="}) or (kind == "OP1" and val in {"<", ">"}):
            self.eat()
            right = self.parse_add()
            op_map = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}
            return {"op": op_map[val], "args": [left, right]}
        return left

    def parse_add(self) -> dict[str, Any]:
        left = self.parse_mul()
        while self.peek()[0] == "OP1" and self.peek()[1] in {"+", "-"}:
            _, op = self.eat()
            right = self.parse_mul()
            left = {"op": "add" if op == "+" else "sub", "args": [left, right]}
        return left

    def parse_mul(self) -> dict[str, Any]:
        left = self.parse_primary()
        while self.peek()[0] == "OP1" and self.peek()[1] == "*":
            self.eat()
            right = self.parse_primary()
            left = {"op": "mul", "args": [left, right]}
        return left

    def parse_primary(self) -> dict[str, Any]:
        kind, val = self.peek()
        if kind == "INT":
            self.eat()
            return {"lit": "int", "value": int(val)}
        if kind == "STRING":
            self.eat()
            return {"lit": "str", "value": val[1:-1]}
        if kind == "TRUE":
            self.eat()
            return {"lit": "bool", "value": True}
        if kind == "FALSE":
            self.eat()
            return {"lit": "bool", "value": False}
        if kind == "OP1" and val == "(":
            self.eat("OP1", "(")
            first = self.parse_if()
            if self.peek() == ("OP1", ","):
                items = [first]
                while self.peek() == ("OP1", ","):
                    self.eat("OP1", ",")
                    items.append(self.parse_if())
                self.eat("OP1", ")")
                return {"op": "tuple", "args": items}
            self.eat("OP1", ")")
            return first
        if kind == "OP1" and val in {"{", "["}:
            close = "}" if val == "{" else "]"
            self.eat()
            items: list[dict[str, Any]] = []
            if self.peek() != ("OP1", close):
                items.append(self.parse_if())
                while self.peek() == ("OP1", ","):
                    self.eat("OP1", ",")
                    items.append(self.parse_if())
            self.eat("OP1", close)
            return {"op": "set" if val == "{" else "list", "args": items}
        if kind == "IDENT":
            _, name = self.eat()
            if self.peek() == ("OP1", "("):
                self.eat("OP1", "(")
                args: list[dict[str, Any]] = []
                if self.peek() != ("OP1", ")"):
                    args.append(self.parse_if())
                    while self.peek() == ("OP1", ","):
                        self.eat("OP1", ",")
                        args.append(self.parse_if())
                self.eat("OP1", ")")
                return {"op": "call", "name": name, "args": args}
            if self.peek() == ("OP1", "."):
                self.eat("OP1", ".")
                _, field = self.eat("IDENT")
                return {"var": f"{name}.{field}"}
            return {"var": name}
        raise ValueError(f"Unexpected token {kind}({val!r}) in {self.text!r}")


def parse_expr(text: str) -> dict[str, Any]:
    return Parser(text).parse()


def canonical_digest(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 2. Pure-AST concrete evaluator (O(1) witness replay outside Z3 — ADR-0002)
# ---------------------------------------------------------------------------

def eval_ast(node: dict[str, Any], env: dict[str, Any]) -> Any:
    if "lit" in node:
        return node["value"]
    if "var" in node:
        v = node["var"]
        if v not in env:
            raise KeyError(f"Unbound variable {v!r} in witness env {sorted(env.keys())}")
        return env[v]
    op = node["op"]
    if op == "ite":
        return eval_ast(node["then"], env) if eval_ast(node["cond"], env) else eval_ast(node["else"], env)
    if op == "and":
        return all(bool(eval_ast(a, env)) for a in node["args"])
    if op == "or":
        return any(bool(eval_ast(a, env)) for a in node["args"])
    if op == "not":
        return not bool(eval_ast(node["args"][0], env))
    if op == "implies":
        return (not bool(eval_ast(node["args"][0], env))) or bool(eval_ast(node["args"][1], env))
    if op == "iff":
        return bool(eval_ast(node["args"][0], env)) == bool(eval_ast(node["args"][1], env))
    if op == "eq":
        return eval_ast(node["args"][0], env) == eval_ast(node["args"][1], env)
    if op == "ne":
        return eval_ast(node["args"][0], env) != eval_ast(node["args"][1], env)
    if op == "lt":
        return eval_ast(node["args"][0], env) < eval_ast(node["args"][1], env)
    if op == "le":
        return eval_ast(node["args"][0], env) <= eval_ast(node["args"][1], env)
    if op == "gt":
        return eval_ast(node["args"][0], env) > eval_ast(node["args"][1], env)
    if op == "ge":
        return eval_ast(node["args"][0], env) >= eval_ast(node["args"][1], env)
    if op == "add":
        return eval_ast(node["args"][0], env) + eval_ast(node["args"][1], env)
    if op == "sub":
        return eval_ast(node["args"][0], env) - eval_ast(node["args"][1], env)
    if op == "mul":
        return eval_ast(node["args"][0], env) * eval_ast(node["args"][1], env)
    if op == "in":
        return eval_ast(node["args"][0], env) in eval_ast(node["args"][1], env)
    if op == "tuple":
        return tuple(eval_ast(a, env) for a in node["args"])
    if op == "list":
        return [eval_ast(a, env) for a in node["args"]]
    if op == "set":
        return frozenset(eval_ast(a, env) for a in node["args"])
    if op == "call":
        name = node["name"]
        args = [eval_ast(a, env) for a in node["args"]]
        if name == "max":
            return max(args)
        if name == "min":
            return min(args)
        if name == "div":
            return args[0] // args[1]
        if name == "set":
            return frozenset(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple, set, frozenset)) else frozenset(args)
        if name == "abs":
            return abs(args[0])
        raise ValueError(f"Unknown pure function {name!r}")
    raise ValueError(f"Unsupported AST op {op!r}")


# ---------------------------------------------------------------------------
# 3. Deterministic template-English rendering (ADR-0004 Model Trust Gate)
# ---------------------------------------------------------------------------

def render_english(node: dict[str, Any]) -> str:
    if "lit" in node:
        return json.dumps(node["value"])
    if "var" in node:
        return f"`{node['var']}`"
    op = node["op"]
    if op == "ite":
        return f"(if {render_english(node['cond'])} then {render_english(node['then'])} else {render_english(node['else'])})"
    if op == "and":
        return " AND ".join(render_english(a) for a in node["args"])
    if op == "or":
        return "(" + " OR ".join(render_english(a) for a in node["args"]) + ")"
    if op == "not":
        return f"NOT ({render_english(node['args'][0])})"
    if op == "implies":
        return f"if {render_english(node['args'][0])}, then {render_english(node['args'][1])}"
    if op == "iff":
        return f"({render_english(node['args'][0])} iff {render_english(node['args'][1])})"
    cmp_words = {
        "eq": "equals", "ne": "does not equal", "lt": "is less than",
        "le": "is at most", "gt": "is greater than", "ge": "is at least",
        "add": "+", "sub": "-", "mul": "*", "in": "is in",
    }
    if op in cmp_words:
        return f"({render_english(node['args'][0])} {cmp_words[op]} {render_english(node['args'][1])})"
    if op == "tuple":
        return "(" + ", ".join(render_english(a) for a in node["args"]) + ")"
    if op == "list":
        return "[" + ", ".join(render_english(a) for a in node["args"]) + "]"
    if op == "set":
        return "{" + ", ".join(render_english(a) for a in node["args"]) + "}"
    if op == "call":
        return f"{node['name']}(" + ", ".join(render_english(a) for a in node["args"]) + ")"
    return str(node)


# ---------------------------------------------------------------------------
# 4. SMT-LIB 2 Lowering (model-scoped enums, no global Z3 EnumSort clashes!)
# ---------------------------------------------------------------------------

def smt_str_sym(model_id: str, field_type_name: str, val: str) -> str:
    safe_m = re.sub(r"[^A-Za-z0-9]", "_", model_id)
    safe_t = re.sub(r"[^A-Za-z0-9]", "_", field_type_name)
    safe_v = re.sub(r"[^A-Za-z0-9]", "_", val)
    return f"E_{safe_m}_{safe_t}_{safe_v}"


def smt_sort_name(model_id: str, field_type_name: str) -> str:
    safe_m = re.sub(r"[^A-Za-z0-9]", "_", model_id)
    safe_t = re.sub(r"[^A-Za-z0-9]", "_", field_type_name)
    return f"Sort_{safe_m}_{safe_t}"


def smt_var_name(var: str, suffix: str = "") -> str:
    return var.replace(".", "__") + suffix


def infer_enum_map(model: dict[str, Any]) -> dict[str, tuple[str, dict[str, str]]]:
    """Maps variable name -> (smt_sort_name, {raw_str: smt_ctor})."""
    mid = model["id"]
    out: dict[str, tuple[str, dict[str, str]]] = {}
    for section, prefix in (("inputs", "x"), ("behavior", "b")):
        for name, spec in model[section].items():
            if spec["type"] == "enum":
                s_name = smt_sort_name(mid, f"{section}_{name}")
                vmap = {v: smt_str_sym(mid, f"{section}_{name}", v) for v in spec["values"]}
                out[f"{prefix}.{name}"] = (s_name, vmap)
    return out


def to_smtlib(node: dict[str, Any], enum_map: dict[str, tuple[str, dict[str, str]]], var_suffix: dict[str, str], expected_enum: dict[str, str] | None = None) -> str:
    if "lit" in node:
        if node["lit"] == "int":
            v = node["value"]
            return f"(- {-v})" if v < 0 else str(v)
        if node["lit"] == "bool":
            return "true" if node["value"] else "false"
        if node["lit"] == "str":
            if expected_enum and node["value"] in expected_enum:
                return expected_enum[node["value"]]
            raise ValueError(f"String literal {node['value']!r} requires enum context")
    if "var" in node:
        v = node["var"]
        suf = var_suffix.get(v.split(".")[0], "")
        return smt_var_name(v, suf)
    op = node["op"]
    if op == "ite":
        c = to_smtlib(node["cond"], enum_map, var_suffix)
        t = to_smtlib(node["then"], enum_map, var_suffix, expected_enum)
        e = to_smtlib(node["else"], enum_map, var_suffix, expected_enum)
        return f"(ite {c} {t} {e})"
    if op == "and":
        return "(and " + " ".join(to_smtlib(a, enum_map, var_suffix) for a in node["args"]) + ")"
    if op == "or":
        return "(or " + " ".join(to_smtlib(a, enum_map, var_suffix) for a in node["args"]) + ")"
    if op == "not":
        return f"(not {to_smtlib(node['args'][0], enum_map, var_suffix)})"
    if op == "implies":
        return f"(=> {to_smtlib(node['args'][0], enum_map, var_suffix)} {to_smtlib(node['args'][1], enum_map, var_suffix)})"
    if op == "iff":
        return f"(= {to_smtlib(node['args'][0], enum_map, var_suffix)} {to_smtlib(node['args'][1], enum_map, var_suffix)})"
    if op in {"eq", "ne"}:
        l_node, r_node = node["args"]
        e_ctx = expected_enum
        if "var" in l_node and l_node["var"] in enum_map:
            e_ctx = enum_map[l_node["var"]][1]
        elif "var" in r_node and r_node["var"] in enum_map:
            e_ctx = enum_map[r_node["var"]][1]
        ls = to_smtlib(l_node, enum_map, var_suffix, e_ctx)
        rs = to_smtlib(r_node, enum_map, var_suffix, e_ctx)
        return f"(= {ls} {rs})" if op == "eq" else f"(not (= {ls} {rs}))"
    if op == "in":
        l_node, r_node = node["args"]
        if r_node.get("op") in {"list", "set"}:
            e_ctx = enum_map[l_node["var"]][1] if "var" in l_node and l_node["var"] in enum_map else None
            ls = to_smtlib(l_node, enum_map, var_suffix, e_ctx)
            disj = [f"(= {ls} {to_smtlib(item, enum_map, var_suffix, e_ctx)})" for item in r_node["args"]]
            return "(or " + " ".join(disj) + ")" if disj else "false"
        raise ValueError(f"Unsupported 'in' rhs: {r_node}")
    arith_map = {"lt": "<", "le": "<=", "gt": ">", "ge": ">=", "add": "+", "sub": "-", "mul": "*"}
    if op in arith_map:
        ls = to_smtlib(node["args"][0], enum_map, var_suffix)
        rs = to_smtlib(node["args"][1], enum_map, var_suffix)
        return f"({arith_map[op]} {ls} {rs})"
    if op == "call":
        name = node["name"]
        if name == "max" and len(node["args"]) == 2:
            a = to_smtlib(node["args"][0], enum_map, var_suffix)
            b = to_smtlib(node["args"][1], enum_map, var_suffix)
            return f"(ite (>= {a} {b}) {a} {b})"
        if name == "min" and len(node["args"]) == 2:
            a = to_smtlib(node["args"][0], enum_map, var_suffix)
            b = to_smtlib(node["args"][1], enum_map, var_suffix)
            return f"(ite (<= {a} {b}) {a} {b})"
        if name == "div" and len(node["args"]) == 2:
            a = to_smtlib(node["args"][0], enum_map, var_suffix)
            b = to_smtlib(node["args"][1], enum_map, var_suffix)
            return f"(div {a} {b})"
    raise ValueError(f"Unsupported SMT-LIB 2 lowering for node: {node}")


def build_smt_decls(model: dict[str, Any], enum_map: dict[str, tuple[str, dict[str, str]]], include_b2: bool = False) -> list[str]:
    lines: list[str] = ["(set-logic ALL)"]
    # Model-scoped datatypes (fixes global EnumSort collision from baseline #08)
    for var_key, (sort_name, vmap) in enum_map.items():
        ctors = " ".join(f"({sym})" for sym in vmap.values())
        lines.append(f"(declare-datatype {sort_name} ({ctors}))")

    def sort_for(section: str, name: str, spec: dict[str, Any]) -> str:
        t = spec["type"]
        if t == "int":
            return "Int"
        if t == "bool":
            return "Bool"
        if t == "enum":
            return enum_map[f"{'x' if section == 'inputs' else 'b'}.{name}"][0]
        raise ValueError(f"Unsupported field type {t!r}")

    for name, spec in model["inputs"].items():
        lines.append(f"(declare-const {smt_var_name('x.' + name)} {sort_for('inputs', name, spec)})")
    for suf in (["_1", "_2"] if include_b2 else [""]):
        for name, spec in model["behavior"].items():
            lines.append(f"(declare-const {smt_var_name('b.' + name, suf)} {sort_for('behavior', name, spec)})")
    return lines


def build_domain_asserts(model: dict[str, Any], enum_map: dict[str, tuple[str, dict[str, str]]]) -> list[str]:
    out: list[str] = []
    for name, spec in model["inputs"].items():
        v = smt_var_name("x." + name)
        if spec["type"] == "int" and "values" in spec:
            out.append("(or " + " ".join(f"(= {v} {val})" for val in spec["values"]) + ")")
        elif spec["type"] == "int":
            if "min" in spec:
                out.append(f"(>= {v} {spec['min']})")
            if "max" in spec:
                out.append(f"(<= {v} {spec['max']})")
    for expr_str in model.get("domain_constraints", []):
        out.append(to_smtlib(parse_expr(expr_str), enum_map, {}))
    return out


def build_behavior_asserts(model: dict[str, Any], enum_map: dict[str, tuple[str, dict[str, str]]], suffix: str = "") -> list[str]:
    out: list[str] = []
    for name, spec in model["behavior"].items():
        v = smt_var_name("b." + name, suffix)
        if spec["type"] == "int":
            if "min" in spec:
                out.append(f"(>= {v} {spec['min']})")
            if "max" in spec:
                out.append(f"(<= {v} {spec['max']})")
            if "values" in spec:
                out.append("(or " + " ".join(f"(= {v} {val})" for val in spec["values"]) + ")")
    return out


def extract_env(z3_model: z3.ModelRef, model: dict[str, Any], enum_map: dict[str, tuple[str, dict[str, str]]], suffix: str = "") -> dict[str, Any]:
    """Decode Z3 model back to plain Python JSON values using model-scoped inverse enum maps."""
    inv_enum = {k: {sym: raw for raw, sym in vmap.items()} for k, (_, vmap) in enum_map.items()}
    env: dict[str, Any] = {}
    for section, prefix, suf in (("inputs", "x", ""), ("behavior", "b", suffix)):
        for name, spec in model[section].items():
            key = f"{prefix}.{name}"
            sym_name = smt_var_name(key, suf)
            val = None
            for d in z3_model.decls():
                if d.name() == sym_name:
                    val = z3_model[d]
                    break
            if val is None:
                # Default value for unconstrained var
                if spec["type"] == "bool":
                    env[key] = False
                elif spec["type"] == "int":
                    env[key] = spec.get("values", [spec.get("min", 0)])[0]
                elif spec["type"] == "enum":
                    env[key] = spec["values"][0]
                continue
            if spec["type"] == "bool":
                env[key] = z3.is_true(val)
            elif spec["type"] == "int":
                env[key] = val.as_long()
            elif spec["type"] == "enum":
                env[key] = inv_enum[key][str(val)]
    return env


def run_smt(smt_lines: list[str], timeout_ms: int = 5000) -> tuple[str, z3.ModelRef | None]:
    s = z3.Solver()
    s.set("timeout", timeout_ms)
    s.from_string("\n".join(smt_lines))
    res = s.check()
    if res == z3.sat:
        return "SAT", s.model()
    if res == z3.unsat:
        return "UNSAT", None
    return "UNKNOWN", None


# ---------------------------------------------------------------------------
# 5. Validation (ADR-0004: no orphan provenance, hard partition, coverage)
# ---------------------------------------------------------------------------

def validate_model(model: dict[str, Any]) -> dict[str, Any]:
    clause_ids = {c["id"] for c in model["clauses"]}
    errors: list[str] = []
    for section in ("obligations", "permitted_variations"):
        for item in model.get(section, []):
            sc = item.get("source_clauses", [])
            if not sc:
                errors.append(f"Orphan {section} entry {item['id']!r}: empty source_clauses")
            for cid in sc:
                if cid not in clause_ids:
                    errors.append(f"Unknown clause {cid!r} in {section}/{item['id']}")
    for cr in model.get("competing_readings", []):
        if not cr.get("source_clauses"):
            errors.append(f"Orphan competing_reading {cr['id']!r}: empty source_clauses")
    if errors:
        raise ValueError("Model validation failed:\n  - " + "\n  - ".join(errors))

    # Build five-bucket non-collapsible Coverage Ledger
    buckets = {
        "modeled": [],
        "competing_readings": [],
        "abstracted": [],
        "unmodeled_unsupported": [],
        "non_normative": [],
    }
    cr_clauses = {cid for cr in model.get("competing_readings", []) for cid in cr.get("source_clauses", [])}
    ob_clauses = {cid for ob in model.get("obligations", []) for cid in ob.get("source_clauses", [])}
    pv_clauses = {cid for pv in model.get("permitted_variations", []) for cid in pv.get("source_clauses", [])}
    for c in model["clauses"]:
        cid = c["id"]
        if c.get("coverage") in buckets:
            buckets[c["coverage"]].append(cid)
        elif cid in cr_clauses:
            buckets["competing_readings"].append(cid)
        elif cid in ob_clauses or cid in pv_clauses:
            buckets["modeled"].append(cid)
        else:
            buckets["non_normative"].append(cid)

    full_spec_clean_eligible = (
        len(buckets["competing_readings"]) == 0
        and len(buckets["abstracted"]) == 0
        and len(buckets["unmodeled_unsupported"]) == 0
    )
    return {
        "clause_count": len(model["clauses"]),
        "buckets": buckets,
        "full_spec_clean_eligible": full_spec_clean_eligible,
        "model_ast_digest": canonical_digest({
            "inputs": model["inputs"],
            "behavior": model["behavior"],
            "obligations": [parse_expr(o["expr"]) for o in model.get("obligations", [])],
            "assumptions": [parse_expr(a["expr"]) for a in model.get("assumptions", [])],
        }),
    }


# ---------------------------------------------------------------------------
# 6. Deterministic Deletion-Based MUS (ADR-0002)
# ---------------------------------------------------------------------------

def deletion_mus(
    decls: list[str],
    base_asserts: list[str],
    named_constraints: list[tuple[str, str, str]],  # (id, kind, smt_expr)
) -> list[dict[str, str]]:
    """Deterministic deletion-based minimal UNSAT core preserving kind (obligation/assumption)."""
    active = list(named_constraints)

    def is_unsat(items: list[tuple[str, str, str]]) -> bool:
        lines = decls + [f"(assert {a})" for a in base_asserts] + [f"(assert {e})" for _, _, e in items]
        status, _ = run_smt(lines)
        return status == "UNSAT"

    if not is_unsat(active):
        return []
    i = 0
    while i < len(active):
        candidate = active[:i] + active[i + 1 :]
        if is_unsat(candidate):
            active = candidate
        else:
            i += 1
    return [{"id": cid, "kind": kind} for cid, kind, _ in active]


# ---------------------------------------------------------------------------
# 7. Active constraints helper (handles competing reading selection)
# ---------------------------------------------------------------------------

def get_named_constraints(model: dict[str, Any], enum_map: dict[str, tuple[str, dict[str, str]]], reading_choices: dict[str, str] | None = None, suffix: str = "") -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    vs = {"b": suffix} if suffix else {}
    for ob in model.get("obligations", []):
        out.append((ob["id"], "obligation", to_smtlib(parse_expr(ob["expr"]), enum_map, vs)))
    for a in model.get("assumptions", []):
        out.append((a["id"], "assumption", to_smtlib(parse_expr(a["expr"]), enum_map, vs)))
    for cr in model.get("competing_readings", []):
        chosen_id = (reading_choices or {}).get(cr["id"], cr["readings"][0]["id"])
        chosen = next(r for r in cr["readings"] if r["id"] == chosen_id)
        out.append((f"{cr['id']}:{chosen_id}", "competing_reading", to_smtlib(parse_expr(chosen["expr"]), enum_map, vs)))
    return out


def replay_single_witness(model: dict[str, Any], env: dict[str, Any], reading_choices: dict[str, str] | None = None) -> bool:
    for expr_str in model.get("domain_constraints", []):
        if not eval_ast(parse_expr(expr_str), env):
            return False
    for name, spec in model["inputs"].items():
        v = env[f"x.{name}"]
        if "values" in spec and v not in spec["values"]:
            return False
    for ob in model.get("obligations", []):
        if not eval_ast(parse_expr(ob["expr"]), env):
            return False
    for a in model.get("assumptions", []):
        if not eval_ast(parse_expr(a["expr"]), env):
            return False
    for cr in model.get("competing_readings", []):
        chosen_id = (reading_choices or {}).get(cr["id"], cr["readings"][0]["id"])
        chosen = next(r for r in cr["readings"] if r["id"] == chosen_id)
        if not eval_ast(parse_expr(chosen["expr"]), env):
            return False
    return True


def replay_divergence_witness(model: dict[str, Any], x_env: dict[str, Any], b1_env: dict[str, Any], b2_env: dict[str, Any], obs_expr: str, reading_choices: dict[str, str] | None = None) -> bool:
    env1 = {**x_env, **b1_env}
    env2 = {**x_env, **b2_env}
    if not replay_single_witness(model, env1, reading_choices):
        return False
    if not replay_single_witness(model, env2, reading_choices):
        return False
    obs_ast = parse_expr(obs_expr)
    return eval_ast(obs_ast, env1) != eval_ast(obs_ast, env2)


def enumerate_inputs(model: dict[str, Any]) -> list[dict[str, Any]]:
    names = list(model["inputs"].keys())
    domains = []
    for n in names:
        spec = model["inputs"][n]
        if spec["type"] == "bool":
            domains.append([False, True])
        elif "values" in spec:
            domains.append(spec["values"])
        else:
            domains.append(list(range(spec["min"], spec["max"] + 1)))
    out = []
    dom_asts = [parse_expr(e) for e in model.get("domain_constraints", [])]
    for combo in itertools.product(*domains):
        env = {f"x.{n}": v for n, v in zip(names, combo)}
        if all(eval_ast(a, env) for a in dom_asts):
            out.append(env)
    return out


def x_eq_smt(x_env: dict[str, Any], enum_map: dict[str, tuple[str, dict[str, str]]]) -> list[str]:
    out = []
    for k, v in x_env.items():
        sv = smt_var_name(k)
        if isinstance(v, bool):
            out.append(f"(= {sv} {'true' if v else 'false'})")
        elif isinstance(v, int):
            lit = f"(- {-v})" if v < 0 else str(v)
            out.append(f"(= {sv} {lit})")
        elif isinstance(v, str):
            out.append(f"(= {sv} {enum_map[k][1][v]})")
    return out


# ---------------------------------------------------------------------------
# 8. Core Analyzer (7 Primitives + Observers + Trust Gate)
# ---------------------------------------------------------------------------

def analyze_model(model: dict[str, Any], reading_choices: dict[str, str] | None = None) -> dict[str, Any]:
    coverage = validate_model(model)
    enum_map = infer_enum_map(model)
    decls = build_smt_decls(model, enum_map, include_b2=False)
    dom_asserts = build_domain_asserts(model, enum_map)
    beh_asserts = build_behavior_asserts(model, enum_map)
    named = get_named_constraints(model, enum_map, reading_choices)

    # Primitive 1: Vacuity (non-empty D)
    d_status, _ = run_smt(decls + [f"(assert {a})" for a in dom_asserts])

    # Primitive 2: Consistency + deterministic deletion-based MUS
    c_lines = decls + [f"(assert {a})" for a in dom_asserts + beh_asserts] + [f"(assert {e})" for _, _, e in named]
    c_status, c_model = run_smt(c_lines)
    consistency: dict[str, Any] = {"verdict": c_status}
    if c_status == "UNSAT":
        consistency["mus"] = deletion_mus(decls, dom_asserts + beh_asserts, named)
    elif c_status == "SAT" and c_model is not None:
        w = extract_env(c_model, model, enum_map)
        consistency["sample_witness"] = w
        consistency["replay_ok"] = replay_single_witness(model, w, reading_choices)

    # Primitive 3: Tiered Totality (Tier 1: direct per-input check for small |D|)
    inputs = enumerate_inputs(model)
    holes: list[dict[str, Any]] = []
    totality_verdict = "UNKNOWN"
    if len(inputs) <= 256:
        for x_env in inputs:
            xeq = x_eq_smt(x_env, enum_map)
            lines = decls + [f"(assert {a})" for a in beh_asserts + xeq] + [f"(assert {e})" for _, _, e in named]
            st, _ = run_smt(lines)
            if st == "UNSAT":
                mus = deletion_mus(decls, beh_asserts + xeq, named)
                holes.append({"input": x_env, "mus": mus})
            elif st == "UNKNOWN":
                totality_verdict = "UNKNOWN"
                break
        else:
            totality_verdict = "UNSAT" if holes else "SAT"  # SAT = total, UNSAT = has holes
    totality = {
        "tier": "tier1_direct_per_input" if len(inputs) <= 256 else "tier3_smt_timeout",
        "domain_size": len(inputs),
        "verdict": totality_verdict,
        "hole_count": len(holes),
        "sample_holes": holes[:2],
    }

    # Observers (ADR-0003: auto-generate default_identity if none declared)
    observers = list(model.get("observers", []))
    if not any(o["id"] == "default_identity" for o in observers):
        b_fields = [f"b.{n}" for n in model["behavior"].keys()]
        id_expr = b_fields[0] if len(b_fields) == 1 else "(" + ", ".join(b_fields) + ")"
        observers.insert(0, {"id": "default_identity", "consumer": "auto-generated full-output identity", "expr": id_expr})

    # Primitive 4: Self-composed Divergence search (per Observer)
    decls2 = build_smt_decls(model, enum_map, include_b2=True)
    beh1 = build_behavior_asserts(model, enum_map, "_1")
    beh2 = build_behavior_asserts(model, enum_map, "_2")
    n1 = get_named_constraints(model, enum_map, reading_choices, "_1")
    n2 = get_named_constraints(model, enum_map, reading_choices, "_2")

    observer_results = []
    for obs in observers:
        obs_ast = parse_expr(obs["expr"])
        if obs_ast.get("op") == "tuple":
            comps = [
                f"(not (= {to_smtlib(a, enum_map, {'b': '_1'})} {to_smtlib(a, enum_map, {'b': '_2'})}))"
                for a in obs_ast["args"]
            ]
            obs_neq = "(or " + " ".join(comps) + ")"
        else:
            obs_neq = f"(not (= {to_smtlib(obs_ast, enum_map, {'b': '_1'})} {to_smtlib(obs_ast, enum_map, {'b': '_2'})}))"

        div_count = 0
        sample_witness = None
        for x_env in inputs:
            xeq = x_eq_smt(x_env, enum_map)
            lines = (
                decls2
                + [f"(assert {a})" for a in beh1 + beh2 + xeq]
                + [f"(assert {e})" for _, _, e in n1]
                + [f"(assert {e})" for _, _, e in n2]
                + [f"(assert {obs_neq})"]
            )
            st, m = run_smt(lines)
            if st == "SAT" and m is not None:
                div_count += 1
                if sample_witness is None:
                    env1 = extract_env(m, model, enum_map, "_1")
                    env2 = extract_env(m, model, enum_map, "_2")
                    b1_only = {k: v for k, v in env1.items() if k.startswith("b.")}
                    b2_only = {k: v for k, v in env2.items() if k.startswith("b.")}
                    replay_ok = replay_divergence_witness(model, x_env, b1_only, b2_only, obs["expr"], reading_choices)
                    sample_witness = {
                        "input": x_env,
                        "b1": b1_only,
                        "b2": b2_only,
                        "obs1": eval_ast(obs_ast, {**x_env, **b1_only}),
                        "obs2": eval_ast(obs_ast, {**x_env, **b2_only}),
                        "replay_ok": replay_ok,
                    }
        observer_results.append({
            "observer": obs["id"],
            "consumer": obs.get("consumer", ""),
            "count_exact": len(inputs) <= 256,
            "divergent_inputs": div_count,
            "sample_witness": sample_witness,
        })

    # Primitive 5: Competing-reading comparison (solver equivalence dedup + Splitting Witnesses)
    cr_results = []
    for cr in model.get("competing_readings", []):
        readings = cr["readings"]
        distinct_pairs = []
        for i in range(len(readings)):
            for j in range(i + 1, len(readings)):
                r1, r2 = readings[i], readings[j]
                e1 = to_smtlib(parse_expr(r1["expr"]), enum_map, {})
                e2 = to_smtlib(parse_expr(r2["expr"]), enum_map, {})
                base_other = (
                    [f"(assert {a})" for a in dom_asserts + beh_asserts]
                    + [f"(assert {to_smtlib(parse_expr(ob['expr']), enum_map, {})})" for ob in model.get("obligations", [])]
                    + [f"(assert {to_smtlib(parse_expr(a['expr']), enum_map, {})})" for a in model.get("assumptions", [])]
                )
                lines = decls + base_other + [f"(assert (not (= {e1} {e2})))"]
                st, m = run_smt(lines)
                if st == "SAT" and m is not None:
                    w = extract_env(m, model, enum_map)
                    r1_val = eval_ast(parse_expr(r1["expr"]), w)
                    r2_val = eval_ast(parse_expr(r2["expr"]), w)
                    distinct_pairs.append({
                        "pair": [r1["id"], r2["id"]],
                        "equivalent": False,
                        "splitting_witness": {"env": w, f"{r1['id']}": r1_val, f"{r2['id']}": r2_val},
                    })
                elif st == "UNSAT":
                    distinct_pairs.append({"pair": [r1["id"], r2["id"]], "equivalent": True})
        cr_results.append({"id": cr["id"], "source_clauses": cr["source_clauses"], "comparisons": distinct_pairs})

    # ADR-0003: Consumer Assumptions entailment check (model ∧ ¬assumption)
    ca_results = []
    for ca in model.get("consumer_assumptions", []):
        ca_ast = parse_expr(ca["expr"])
        ca_smt = to_smtlib(ca_ast, enum_map, {})
        lines = (
            decls
            + [f"(assert {a})" for a in dom_asserts + beh_asserts]
            + [f"(assert {e})" for _, _, e in named]
            + [f"(assert (not {ca_smt}))"]
        )
        st, m = run_smt(lines)
        entry: dict[str, Any] = {"id": ca["id"], "entailed": st == "UNSAT", "verdict": st}
        if st == "SAT" and m is not None:
            w = extract_env(m, model, enum_map)
            entry["counterexample"] = w
            entry["replay_ok"] = replay_single_witness(model, w, reading_choices) and (not eval_ast(ca_ast, w))
        ca_results.append(entry)

    # ADR-0004: Model Trust Gate (zero solver syntax)
    trust_gate = {
        "coverage_and_assumption_card": {
            "buckets": coverage["buckets"],
            "full_spec_clean_eligible": coverage["full_spec_clean_eligible"],
            "assumptions": [a["id"] for a in model.get("assumptions", [])],
            "permitted_variations": [pv["id"] for pv in model.get("permitted_variations", [])],
        },
        "clause_provenance_table": [
            {
                "id": ob["id"],
                "source_clauses": ob["source_clauses"],
                "english": render_english(parse_expr(ob["expr"])),
            }
            for ob in model.get("obligations", [])
        ],
    }

    # Primitive 6 check: label active reading_choices explicitly (never silently default!)
    active_choices = {}
    for cr in model.get("competing_readings", []):
        active_choices[cr["id"]] = (reading_choices or {}).get(cr["id"], cr["readings"][0]["id"])

    return {
        "id": model["id"],
        "ast_digest": coverage["model_ast_digest"],
        "active_reading_choices": active_choices,
        "vacuity_domain_nonempty": d_status,
        "consistency": consistency,
        "totality": totality,
        "observers": observer_results,
        "competing_readings": cr_results,
        "permitted_variations": model.get("permitted_variations", []),
        "consumer_assumptions": ca_results,
        "coverage_ledger": coverage,
        "trust_gate": trust_gate,
    }


# ---------------------------------------------------------------------------
# 9. Primitive 6: Revision / Narrowing Check (S_new vs S_old)
# ---------------------------------------------------------------------------

def check_revision(old_model: dict[str, Any], new_model: dict[str, Any], obs_id: str) -> dict[str, Any]:
    r_old = analyze_model(old_model)
    r_new = analyze_model(new_model)
    old_obs = next(o for o in r_old["observers"] if o["observer"] == obs_id)
    new_obs = next(o for o in r_new["observers"] if o["observer"] == obs_id)
    return {
        "old_id": old_model["id"],
        "new_id": new_model["id"],
        "observer": obs_id,
        "holes_before": r_old["totality"]["hole_count"],
        "holes_after": r_new["totality"]["hole_count"],
        "div_before": old_obs["divergent_inputs"],
        "div_after": new_obs["divergent_inputs"],
        "new_totality_regression": r_new["totality"]["hole_count"] > r_old["totality"]["hole_count"],
        "new_divergence_introduced": new_obs["divergent_inputs"] > old_obs["divergent_inputs"],
        "new_sample_witness": new_obs["sample_witness"],
    }


def main() -> int:
    models_dir = Path(__file__).parent / "models"
    if len(sys.argv) > 1:
        paths = [Path(p) for p in sys.argv[1:]]
    else:
        paths = sorted(models_dir.glob("*.json"))

    results = {}
    for p in paths:
        model = json.loads(p.read_text(encoding="utf-8"))
        # Run twice for case 08 to verify no global EnumSort collision!
        res = analyze_model(model)
        if model["id"].startswith("08_"):
            _ = analyze_model(model)
        results[model["id"]] = res

        obs_summary = ", ".join(
            f"{o['observer']}={o['divergent_inputs']}{'' if o['count_exact'] else '+'} (replay={'OK' if (not o['sample_witness'] or o['sample_witness']['replay_ok']) else 'FAIL'})"
            for o in res["observers"]
        )
        print(
            f"[{model['id']}] digest={res['ast_digest']} "
            f"consistent={res['consistency']['verdict']} "
            f"totality={res['totality']['verdict']}(holes={res['totality']['hole_count']}/{res['totality']['domain_size']}) "
            f"obs=[{obs_summary}] "
            f"clean_eligible={res['coverage_ledger']['full_spec_clean_eligible']}"
        )
        if res["active_reading_choices"]:
            print(f"  NOTE active_reading_choices (pinned, NOT union): {res['active_reading_choices']}")
        if res["consistency"]["verdict"] == "UNSAT":
            print(f"  MUS: {res['consistency']['mus']}")
        if res["totality"]["sample_holes"]:
            print(f"  sample hole MUS: {res['totality']['sample_holes'][0]['mus']} @ {res['totality']['sample_holes'][0]['input']}")
        for cr in res["competing_readings"]:
            for comp in cr["comparisons"]:
                print(f"  competing_reading {cr['id']} {comp['pair']} eq={comp['equivalent']} split={comp.get('splitting_witness')}")
        for ca in res["consumer_assumptions"]:
            print(f"  consumer_assumption {ca['id']} entailed={ca['entailed']} replay_ok={ca.get('replay_ok', 'N/A')}")
        if res["permitted_variations"]:
            print(f"  permitted_variations: {[pv['id'] for pv in res['permitted_variations']]}")

    # Revision checks for weak fixes
    p04_old = models_dir / "04-quota-rate-limiter.json"
    p04_new = models_dir / "04-quota-rate-limiter.rev1.json"
    if p04_old.exists() and p04_new.exists():
        rev04 = check_revision(json.loads(p04_old.read_text()), json.loads(p04_new.read_text()), "billing_portal")
        print(
            f"\n[REVISION 04] holes {rev04['holes_before']}->{rev04['holes_after']}, "
            f"div {rev04['div_before']}->{rev04['div_after']}, "
            f"new_divergence_introduced={rev04['new_divergence_introduced']}"
        )

    # Note: for revision 03, compare both with same R5 reading to isolate the weak fix
    p03_old = models_dir / "03-promo-pricing-stack.json"
    p03_new = models_dir / "03-promo-pricing-stack.rev1.json"
    if p03_old.exists() and p03_new.exists():
        m03_old = json.loads(p03_old.read_text())
        m03_old_no_pin = {k: v for k, v in m03_old.items() if k != "competing_readings"}
        rev03 = check_revision(m03_old_no_pin, json.loads(p03_new.read_text()), "payment_gateway")
        print(
            f"[REVISION 03 (same R5 scope)] holes {rev03['holes_before']}->{rev03['holes_after']}, "
            f"div {rev03['div_before']}->{rev03['div_after']}, "
            f"new_divergence_introduced={rev03['new_divergence_introduced']}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
