"""Tests for the pure-expression BNF parser, typechecker, and canonical AST."""

from __future__ import annotations

import pytest

from underspec.errors import Diagnostic
from underspec.expr import parse_and_typecheck
from underspec.typesys import (
    EnumType,
    IntType,
    OptionalType,
    RecordType,
    SeqType,
    SetType,
    TypeDef,
    sha256_json,
)

STATUS_ENUM = EnumType(("active", "suspended"), nominal_id="types.Status")
OTHER_ENUM = EnumType(("active", "suspended"), nominal_id="inputs.other_status")

INPUTS: dict[str, TypeDef] = {
    "n": IntType(min_val=0, max_val=10),
    "m": IntType(min_val=-5, max_val=5),
    "status": STATUS_ENUM,
    "other_status": OTHER_ENUM,
    "opt_status": OptionalType(STATUS_ENUM),
    "opt_n": OptionalType(IntType(min_val=0, max_val=10)),
    "tags": SetType(STATUS_ENUM, max_len=3),
    "ids": SeqType(IntType(min_val=0, max_val=10), max_len=3),
    "pair": RecordType(
        (("a", IntType(min_val=0, max_val=5)), ("b", IntType(min_val=0, max_val=5))),
        nominal_id="types.Pair",
    ),
}
BEHAVIOR: dict[str, TypeDef] = {
    "out": IntType(min_val=0, max_val=20),
    "status": STATUS_ENUM,
    "resp": SeqType(IntType(min_val=0, max_val=10), max_len=2),
}


def _check(
    expr: str, *, allow_behavior: bool = True, require_bool: bool = True
) -> tuple[dict[str, object] | None, list[Diagnostic]]:
    diags: list[Diagnostic] = []
    checked = parse_and_typecheck(
        expr,
        path="$.expr",
        inputs=INPUTS,
        behavior=BEHAVIOR,
        allow_behavior=allow_behavior,
        require_bool=require_bool,
        diagnostics=diags,
    )
    return (checked.ast if checked is not None else None), diags


def test_whitespace_and_parentheses_produce_identical_ast_digest() -> None:
    ast_a, diags_a = _check('x.n + 1 <= b.out and b.status == "active"')
    ast_b, diags_b = _check('((x.n  +  1) <= (b.out))   and  ("active" == b.status)')
    assert not diags_a and not diags_b
    assert ast_a is not None and ast_b is not None
    # Swapped operand order differs, so check pure whitespace/paren invariance specifically:
    ast_c, diags_c = _check('(((x.n+1)<=b.out)) and (b.status=="active")')
    assert not diags_c and ast_c is not None
    assert sha256_json(ast_a) == sha256_json(ast_c)


def test_implies_is_right_associative() -> None:
    ast, diags = _check("x.n > 0 implies x.m > 0 implies b.out > 0")
    assert not diags and ast is not None
    assert ast["name"] == "implies"
    assert ast["args"][1]["name"] == "implies"


def test_tuple_desugars_to_anonymous_record() -> None:
    _, diags = _check('(x.n, "active")', require_bool=False)
    assert diags  # bare "active" has no enum context inside an unannotated tuple
    ast_ok, diags_ok = _check("(x.n, x.status)", require_bool=False)
    assert not diags_ok and ast_ok is not None
    assert ast_ok["op"] == "record"
    assert sorted(ast_ok["fields"].keys()) == ["_0", "_1"]


def test_contextual_enum_literals_and_nominal_sort_isolation() -> None:
    _, diags_ok = _check('x.status == "active" and "suspended" == b.status')
    assert not diags_ok

    _, diags_bad_member = _check('x.status == "deleted"')
    assert diags_bad_member and diags_bad_member[0].code == "type_error"

    _, diags_bare = _check('"active"', require_bool=False)
    assert diags_bare and diags_bare[0].code == "type_error"

    _, diags_cross_nominal = _check("x.status == x.other_status")
    assert diags_cross_nominal and diags_cross_nominal[0].code == "type_error"


def test_optional_helpers_and_total_semantics() -> None:
    expr = (
        'is_some(x.opt_status) implies coalesce(x.opt_status, "active") == b.status '
        "and coalesce(x.opt_n, 0) <= b.out and x.opt_status != none"
    )
    _, diags = _check(expr)
    assert not diags

    _, diags_bare_none = _check("none", require_bool=False)
    assert diags_bare_none and diags_bare_none[0].code == "type_error"

    _, diags_some = _check("let o = some(x.status) in o == x.opt_status")
    assert not diags_some


@pytest.mark.parametrize(
    "bad_expr",
    [
        "div(x.n, 0) == 0",
        "mod(x.n, 0) == 0",
        "div(x.n, -2) == 0",
        "div(x.n, x.m) == 0",
        "mod(x.n, x.m) == 0",
    ],
)
def test_div_mod_reject_non_positive_or_non_literal_divisors(bad_expr: str) -> None:
    _, diags = _check(bad_expr)
    assert diags and diags[0].code == "invalid_divisor"


def test_div_mod_positive_literal_and_div_or_mod_or_pass() -> None:
    _, diags = _check("div(x.n, 2) + mod(x.n, 3) == div_or(x.n, x.m, 0) + mod_or(x.n, x.m, 0)")
    assert not diags


def test_collections_and_bounded_quantifiers_and_folds() -> None:
    expr = (
        "distinct(x.ids) and len(x.ids) <= 3 and get(x.ids, 0, 99) >= 0 "
        'and contains(x.tags, "active") and subset(to_set(x.ids), {1, 2, 3}) '
        'and union(x.tags, {"suspended"}) == inter(x.tags, diff(x.tags, {"active"})) '
        "and (forall i in range(0, x.n): i >= 0) "
        "and (exists v in x.ids: v == 1) "
        "and (sum v in x.ids: v) + (count v in x.ids: v > 0) == b.out"
    )
    _, diags = _check(expr)
    assert not diags


def test_standalone_range_rejected() -> None:
    _, diags = _check("range(0, 3)", require_bool=False)
    assert diags and diags[0].code == "type_error"


def test_shadowing_rejected() -> None:
    for bad in (
        "let x = 1 in x == 1",
        "let b = 1 in b == 1",
        "let k = 1 in let k = 2 in k == 2",
        "forall k in range(0, 2): exists k in range(0, 2): k == 0",
        "let k = 1 in forall k in range(0, 2): k == 0",
    ):
        _, diags = _check(bad)
        assert diags and diags[0].code == "shadowing_error", bad


def test_behavior_disallowed_in_domain_slot() -> None:
    _, diags = _check("b.out > x.n", allow_behavior=False)
    assert diags and diags[0].code == "scope_error"


def test_record_field_access_and_numeric_helpers() -> None:
    _, diags = _check("min(x.pair.a, max(x.pair.b, abs(x.m))) <= b.out")
    assert not diags
