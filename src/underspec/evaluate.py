"""Solver-free O(1) concrete AST evaluator and `underspec.witness/v1` replay."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from underspec import WITNESS_SCHEMA_VERSION
from underspec.errors import Diagnostic, UnderspecError
from underspec.model import CompetingGroup, FormalModel, Observer, PermittedVariation
from underspec.typesys import (
    BoolType,
    EnumType,
    IntType,
    OptionalType,
    RecordType,
    SeqType,
    SetType,
    TypeDef,
    canonical_json,
    is_strict_int,
)

# ---------------------------------------------------------------------------
# Runtime canonical values (all hashable for exact set/seq semantics)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SomeValue:
    """Wrapper distinguishing `some(none)` from `none` for nested optionals."""

    value: RuntimeValue


@dataclass(frozen=True, slots=True)
class RecordValue:
    """Hashable fixed-shape record stored as sorted (field, value) pairs."""

    fields: tuple[tuple[str, RuntimeValue], ...]

    def get(self, name: str) -> RuntimeValue:
        for k, v in self.fields:
            if k == name:
                return v
        raise KeyError(name)

    def to_dict(self) -> dict[str, RuntimeValue]:
        return dict(self.fields)


RuntimeValue = (
    bool
    | int
    | str
    | None
    | SomeValue
    | RecordValue
    | frozenset["RuntimeValue"]
    | tuple["RuntimeValue", ...]
)


# ---------------------------------------------------------------------------
# Value validation & JSON conversion
# ---------------------------------------------------------------------------


class ValueValidationError(Exception):
    def __init__(self, path: str, message: str) -> None:
        super().__init__(message)
        self.path = path
        self.message = message


def parse_value(raw: Any, typ: TypeDef, path: str) -> RuntimeValue:
    """Validate and convert a JSON value into a canonical RuntimeValue."""
    if isinstance(typ, BoolType):
        if not isinstance(raw, bool):
            raise ValueValidationError(path, f"expected bool, got {type(raw).__name__}")
        return raw

    if isinstance(typ, IntType):
        if not is_strict_int(raw):
            raise ValueValidationError(path, f"expected int, got {type(raw).__name__}")
        if typ.values is not None:
            if raw not in typ.values:
                raise ValueValidationError(
                    path, f"integer {raw} not in allowed values {list(typ.values)}"
                )
        elif (
            typ.min_val is not None
            and typ.max_val is not None
            and not (typ.min_val <= raw <= typ.max_val)
        ):
            raise ValueValidationError(
                path, f"integer {raw} out of bounds [{typ.min_val}, {typ.max_val}]"
            )
        return raw

    if isinstance(typ, EnumType):
        if not isinstance(raw, str):
            raise ValueValidationError(path, f"expected enum string, got {type(raw).__name__}")
        if raw not in typ.values:
            raise ValueValidationError(
                path, f"enum value {raw!r} not in {typ.nominal_id} ({list(typ.values)})"
            )
        return raw

    if isinstance(typ, OptionalType):
        if raw is None:
            return None
        if isinstance(typ.of, OptionalType):
            if not isinstance(raw, dict) or set(raw.keys()) != {"$some"}:
                raise ValueValidationError(
                    path, "nested optional non-null value must use {'$some': ...}"
                )
            return SomeValue(parse_value(raw["$some"], typ.of, f"{path}.$some"))
        return SomeValue(parse_value(raw, typ.of, path))

    if isinstance(typ, RecordType):
        if not isinstance(raw, dict):
            raise ValueValidationError(path, f"expected record object, got {type(raw).__name__}")
        expected_keys = {k for k, _ in typ.fields}
        actual_keys = set(raw.keys())
        if actual_keys != expected_keys:
            missing = sorted(expected_keys - actual_keys)
            extra = sorted(actual_keys - expected_keys)
            raise ValueValidationError(
                path, f"record field mismatch (missing={missing}, extra={extra})"
            )
        items: list[tuple[str, RuntimeValue]] = []
        for fname, ftype in typ.fields:
            items.append((fname, parse_value(raw[fname], ftype, f"{path}.{fname}")))
        return RecordValue(tuple(items))

    if isinstance(typ, SetType):
        if not isinstance(raw, list):
            raise ValueValidationError(path, f"expected set list, got {type(raw).__name__}")
        if len(raw) > typ.max_len:
            raise ValueValidationError(path, f"set length {len(raw)} exceeds max_len {typ.max_len}")
        elems: list[RuntimeValue] = []
        for idx, item in enumerate(raw):
            elems.append(parse_value(item, typ.of, f"{path}[{idx}]"))
        frozen = frozenset(elems)
        if len(frozen) != len(elems):
            raise ValueValidationError(path, "set contains duplicate elements")
        return frozen

    if isinstance(typ, SeqType):
        if not isinstance(raw, list):
            raise ValueValidationError(path, f"expected seq list, got {type(raw).__name__}")
        if len(raw) > typ.max_len:
            raise ValueValidationError(path, f"seq length {len(raw)} exceeds max_len {typ.max_len}")
        return tuple(parse_value(item, typ.of, f"{path}[{idx}]") for idx, item in enumerate(raw))

    raise ValueValidationError(path, f"unsupported type {type(typ).__name__}")


def parse_var_record(
    raw: Any, var_map: dict[str, TypeDef], path: str, nominal_id: str
) -> RecordValue:
    rec_type = RecordType(tuple(sorted(var_map.items())), nominal_id=nominal_id)
    val = parse_value(raw, rec_type, path)
    assert isinstance(val, RecordValue)
    return val


def parse_json_value_for_obs(raw: Any, ast_type: dict[str, Any], path: str) -> RuntimeValue:
    """Parse a JSON observation value against an AST node's canonical type dict."""
    t = _type_from_ast_dict(ast_type)
    return parse_value(raw, t, path)


def _type_from_ast_dict(raw: dict[str, Any]) -> TypeDef:
    kind = raw["type"]
    if kind == "bool":
        return BoolType()
    if kind == "int":
        if "values" in raw:
            return IntType(values=tuple(raw["values"]))
        if "min" in raw and "max" in raw:
            return IntType(min_val=raw["min"], max_val=raw["max"])
        return IntType()
    if kind == "enum":
        return EnumType(values=tuple(raw["values"]), nominal_id=raw["nominal_id"])
    if kind == "optional":
        return OptionalType(_type_from_ast_dict(raw["of"]))
    if kind == "record":
        fields = tuple(sorted((k, _type_from_ast_dict(v)) for k, v in raw["fields"].items()))
        return RecordType(fields, nominal_id=raw.get("nominal_id"))
    if kind == "set":
        return SetType(_type_from_ast_dict(raw["of"]), raw["max_len"])
    if kind == "seq":
        return SeqType(_type_from_ast_dict(raw["of"]), raw["max_len"])
    raise ValueError(f"unknown AST type kind: {kind!r}")


def value_to_json(val: RuntimeValue) -> Any:
    """Serialize a canonical RuntimeValue into deterministic JSON."""
    if isinstance(val, (bool, int, str)) or val is None:
        return val
    if isinstance(val, SomeValue):
        if isinstance(val.value, SomeValue):
            return {"$some": value_to_json(val.value)}
        return value_to_json(val.value)
    if isinstance(val, RecordValue):
        return {k: value_to_json(v) for k, v in val.fields}
    if isinstance(val, frozenset):
        items = [value_to_json(v) for v in val]
        items.sort(key=canonical_json)
        return items
    if isinstance(val, tuple):
        return [value_to_json(v) for v in val]
    raise TypeError(f"unsupported runtime value: {type(val).__name__}")


def values_equal(a: RuntimeValue, b: RuntimeValue) -> bool:
    """Strict structural equality distinguishing bool from int."""
    if type(a) is not type(b):
        return False
    if isinstance(a, RecordValue) and isinstance(b, RecordValue):
        return len(a.fields) == len(b.fields) and all(
            ka == kb and values_equal(va, vb)
            for (ka, va), (kb, vb) in zip(a.fields, b.fields, strict=True)
        )
    if isinstance(a, SomeValue) and isinstance(b, SomeValue):
        return values_equal(a.value, b.value)
    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and all(values_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


# ---------------------------------------------------------------------------
# Pure AST evaluator (matching SMT-LIB 2 Euclidean semantics)
# ---------------------------------------------------------------------------


def euclidean_div(a: int, b: int) -> int:
    """SMT-LIB 2 Euclidean integer division (b != 0)."""
    r = a % abs(b)
    return (a - r) // b


def euclidean_mod(a: int, b: int) -> int:
    """SMT-LIB 2 Euclidean integer modulo: 0 <= r < |b| (b != 0)."""
    return a % abs(b)


def eval_ast(ast: dict[str, Any], env: dict[str, RuntimeValue]) -> RuntimeValue:
    """Evaluate a canonical typed JSON AST node in O(size) concrete operations."""
    op = ast["op"]

    if op == "const":
        val = ast["value"]
        if val is None:
            return None
        if isinstance(val, (bool, int, str)):
            return val
        raise ValueError(f"unsupported const value: {val!r}")

    if op == "var":
        return env[ast["name"]]

    if op == "field":
        target = eval_ast(ast["target"], env)
        assert isinstance(target, RecordValue)
        return target.get(ast["field"])

    if op == "record":
        fields = tuple(sorted((k, eval_ast(v, env)) for k, v in ast["fields"].items()))
        return RecordValue(fields)

    if op == "seq_lit":
        return tuple(eval_ast(item, env) for item in ast["items"])

    if op == "set_lit":
        return frozenset(eval_ast(item, env) for item in ast["items"])

    if op == "if":
        cond = eval_ast(ast["cond"], env)
        assert isinstance(cond, bool)
        return eval_ast(ast["then"] if cond else ast["else"], env)

    if op == "let":
        val = eval_ast(ast["value"], env)
        inner = dict(env)
        inner[ast["name"]] = val
        return eval_ast(ast["body"], inner)

    if op == "quant":
        quant = ast["quant"]
        binder = ast["binder"]
        dom_spec = ast["domain"]
        if dom_spec["kind"] == "range":
            start = _as_int(eval_ast(dom_spec["start"], env))
            end = _as_int(eval_ast(dom_spec["end"], env))
            domain: list[RuntimeValue] = list(range(start, end)) if end > start else []
        else:
            col = eval_ast(dom_spec["expr"], env)
            assert isinstance(col, (frozenset, tuple))
            domain = list(col)

        body = ast["body"]
        inner = dict(env)
        if quant == "forall":
            for v in domain:
                inner[binder] = v
                if not _as_bool(eval_ast(body, inner)):
                    return False
            return True
        if quant == "exists":
            for v in domain:
                inner[binder] = v
                if _as_bool(eval_ast(body, inner)):
                    return True
            return False
        if quant == "sum":
            total = 0
            for v in domain:
                inner[binder] = v
                total += _as_int(eval_ast(body, inner))
            return total
        if quant == "count":
            cnt = 0
            for v in domain:
                inner[binder] = v
                if _as_bool(eval_ast(body, inner)):
                    cnt += 1
            return cnt
        raise ValueError(f"unknown quantifier: {quant!r}")

    if op == "call":
        return _eval_call(ast["name"], ast["args"], env)

    raise ValueError(f"unknown AST op: {op!r}")


def _eval_call(name: str, args: list[dict[str, Any]], env: dict[str, RuntimeValue]) -> RuntimeValue:
    if name == "not":
        return not _as_bool(eval_ast(args[0], env))
    if name == "and":
        return _as_bool(eval_ast(args[0], env)) and _as_bool(eval_ast(args[1], env))
    if name == "or":
        return _as_bool(eval_ast(args[0], env)) or _as_bool(eval_ast(args[1], env))
    if name == "implies":
        return (not _as_bool(eval_ast(args[0], env))) or _as_bool(eval_ast(args[1], env))
    if name == "iff":
        return _as_bool(eval_ast(args[0], env)) == _as_bool(eval_ast(args[1], env))

    vals = [eval_ast(a, env) for a in args]

    if name == "neg":
        return -_as_int(vals[0])
    if name == "==":
        return values_equal(vals[0], vals[1])
    if name == "!=":
        return not values_equal(vals[0], vals[1])
    if name == "<":
        return _as_int(vals[0]) < _as_int(vals[1])
    if name == "<=":
        return _as_int(vals[0]) <= _as_int(vals[1])
    if name == ">":
        return _as_int(vals[0]) > _as_int(vals[1])
    if name == ">=":
        return _as_int(vals[0]) >= _as_int(vals[1])
    if name == "+":
        return _as_int(vals[0]) + _as_int(vals[1])
    if name == "-":
        return _as_int(vals[0]) - _as_int(vals[1])
    if name == "*":
        return _as_int(vals[0]) * _as_int(vals[1])
    if name == "div":
        return euclidean_div(_as_int(vals[0]), _as_int(vals[1]))
    if name == "mod":
        return euclidean_mod(_as_int(vals[0]), _as_int(vals[1]))
    if name == "div_or":
        a, b, fb = _as_int(vals[0]), _as_int(vals[1]), _as_int(vals[2])
        return fb if b == 0 else euclidean_div(a, b)
    if name == "mod_or":
        a, b, fb = _as_int(vals[0]), _as_int(vals[1]), _as_int(vals[2])
        return fb if b == 0 else euclidean_mod(a, b)
    if name == "min":
        return min(_as_int(vals[0]), _as_int(vals[1]))
    if name == "max":
        return max(_as_int(vals[0]), _as_int(vals[1]))
    if name == "abs":
        return abs(_as_int(vals[0]))

    if name == "some":
        return SomeValue(vals[0])
    if name == "is_none":
        return vals[0] is None
    if name == "is_some":
        return vals[0] is not None
    if name == "coalesce":
        if vals[0] is None:
            return vals[1]
        assert isinstance(vals[0], SomeValue)
        return vals[0].value

    if name == "len":
        assert isinstance(vals[0], (frozenset, tuple))
        return len(vals[0])
    if name == "get":
        assert isinstance(vals[0], tuple)
        idx = _as_int(vals[1])
        return vals[0][idx] if 0 <= idx < len(vals[0]) else vals[2]
    if name == "contains":
        assert isinstance(vals[0], (frozenset, tuple))
        return any(values_equal(item, vals[1]) for item in vals[0])
    if name == "distinct":
        assert isinstance(vals[0], tuple)
        return len(vals[0]) == len(frozenset(vals[0]))
    if name == "to_set":
        assert isinstance(vals[0], tuple)
        return frozenset(vals[0])
    if name == "subset":
        assert isinstance(vals[0], frozenset) and isinstance(vals[1], frozenset)
        return vals[0] <= vals[1]
    if name == "union":
        assert isinstance(vals[0], frozenset) and isinstance(vals[1], frozenset)
        return vals[0] | vals[1]
    if name == "inter":
        assert isinstance(vals[0], frozenset) and isinstance(vals[1], frozenset)
        return vals[0] & vals[1]
    if name == "diff":
        assert isinstance(vals[0], frozenset) and isinstance(vals[1], frozenset)
        return vals[0] - vals[1]

    raise ValueError(f"unknown function call: {name!r}")


def _as_bool(v: RuntimeValue) -> bool:
    assert isinstance(v, bool)
    return v


def _as_int(v: RuntimeValue) -> int:
    assert is_strict_int(v)
    return v


# ---------------------------------------------------------------------------
# Model-level evaluation helpers
# ---------------------------------------------------------------------------


def eval_domain_ok(model: FormalModel, x_val: RecordValue) -> list[str]:
    """Return IDs of domain_constraints that fail on x_val."""
    env: dict[str, RuntimeValue] = {"x": x_val}
    return [c.id for c in model.domain_constraints if not _as_bool(eval_ast(c.ast, env))]


def eval_behavior_failures(
    model: FormalModel,
    x_val: RecordValue,
    b_val: RecordValue,
    reading_pin: dict[str, str],
    *,
    skip_group_id: str | None = None,
) -> list[str]:
    """Return IDs of assumptions, obligations, and pinned readings that fail on (x, b)."""
    env: dict[str, RuntimeValue] = {"x": x_val, "b": b_val}
    failed: list[str] = []
    for a in model.assumptions:
        if not _as_bool(eval_ast(a.ast, env)):
            failed.append(a.id)
    for o in model.obligations:
        if not _as_bool(eval_ast(o.ast, env)):
            failed.append(o.id)
    for grp in model.competing_readings:
        if grp.id == skip_group_id or grp.id not in reading_pin:
            continue
        rid = reading_pin[grp.id]
        reading = next(r for r in grp.readings if r.id == rid)
        if not _as_bool(eval_ast(reading.ast, env)):
            failed.append(f"{grp.id}={rid}")
    return failed


def matching_permitted_variations(
    model: FormalModel,
    x_val: RecordValue,
    b_val: RecordValue,
    b_alt_val: RecordValue,
    observer_id: str,
) -> list[str]:
    """Return IDs of PermittedVariations covering the pair (x, b, b_alt) under observer_id."""
    matched: list[str] = []
    for pv in model.permitted_variations:
        if _pv_matches(pv, x_val, b_val, b_alt_val, observer_id):
            matched.append(pv.id)
    return matched


def _pv_matches(
    pv: PermittedVariation,
    x_val: RecordValue,
    b_val: RecordValue,
    b_alt_val: RecordValue,
    observer_id: str,
) -> bool:
    scope = pv.scope_ast
    if "when" in scope and not _as_bool(eval_ast(scope["when"], {"x": x_val})):
        return False
    kind = scope["kind"]
    if kind == "observer":
        return bool(scope["observer"] == observer_id)
    if kind == "fields":
        allowed = set(scope["fields"])
        for fname, va in b_val.fields:
            if fname not in allowed and not values_equal(va, b_alt_val.get(fname)):
                return False
        return True
    if kind == "expr":
        env_a: dict[str, RuntimeValue] = {"x": x_val, "b": b_val}
        env_b: dict[str, RuntimeValue] = {"x": x_val, "b": b_alt_val}
        if "invariant_expr" in scope:
            inv_a = eval_ast(scope["invariant_expr"], env_a)
            inv_b = eval_ast(scope["invariant_expr"], env_b)
            if not values_equal(inv_a, inv_b):
                return False
        val_a = eval_ast(scope["expr"], env_a)
        val_b = eval_ast(scope["expr"], env_b)
        return not values_equal(val_a, val_b)
    return False


# ---------------------------------------------------------------------------
# `underspec.witness/v1` validation and replay
# ---------------------------------------------------------------------------

_WITNESS_KEYS = frozenset(
    {
        "schema_version",
        "witness_id",
        "model_ast_digest",
        "reading_pin",
        "kind",
        "input",
        "behavior",
        "behavior_alt",
        "observer_id",
        "observer_values",
        "competing_group_id",
        "reading_a",
        "reading_b",
        "accepted_by",
        "rejected_by",
        "assumption_id",
        "assertion_id",
        "permitted_by",
        "blame_core",
        "expected_verdict",
    }
)

_KIND_TO_VERDICT = {
    "divergence": "divergence",
    "totality_hole": "totality_hole",
    "reading_split": "reading_split",
    "consumer_assumption_violation": "assumption_violated",
    "sanity_admitted": "admitted",
    "sanity_forbidden": "forbidden",
    "regression": "regression",
    "assertion_counterexample": "assertion_counterexample",
}


@dataclass(frozen=True, slots=True)
class ReplayOutcome:
    witness_id: str
    kind: str
    ok: bool
    digest_match: bool
    message: str
    source_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "witness_id": self.witness_id,
            "kind": self.kind,
            "ok": self.ok,
            "digest_match": self.digest_match,
            "message": self.message,
            "file": self.source_file,
        }


def load_witness_file(path: Path) -> dict[str, Any]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UnderspecError(
            [Diagnostic("file_error", "$", f"cannot read witness file {path}: {exc}")]
        ) from exc
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise UnderspecError(
            [Diagnostic("json_error", "$", f"invalid witness JSON: {exc.msg} (line {exc.lineno})")]
        ) from exc
    if not isinstance(raw, dict):
        raise UnderspecError([Diagnostic("invalid_witness", "$", "witness must be a JSON object")])
    return raw


def replay_witness(
    model: FormalModel,
    raw: dict[str, Any],
    *,
    allow_digest_mismatch: bool = False,
    source_file: str | None = None,
) -> ReplayOutcome:
    """Validate and independently replay one `underspec.witness/v1` record.

    Raises `UnderspecError` for input/schema/digest errors (CLI exit 2).
    Returns `ReplayOutcome(ok=False, ...)` for mathematical/value mismatches (CLI exit 10).
    """
    diags: list[Diagnostic] = []
    for key in sorted(raw):
        if key not in _WITNESS_KEYS:
            diags.append(Diagnostic("unknown_field", f"$.{key}", f"unexpected field {key!r}"))

    if raw.get("schema_version") != WITNESS_SCHEMA_VERSION:
        diags.append(
            Diagnostic(
                "unsupported_schema_version",
                "$.schema_version",
                f"expected {WITNESS_SCHEMA_VERSION!r}, got {raw.get('schema_version')!r}",
            )
        )

    witness_id = raw.get("witness_id")
    if not isinstance(witness_id, str) or not witness_id.strip():
        diags.append(Diagnostic("invalid_id", "$.witness_id", "witness_id must be non-empty"))
        witness_id = ""

    w_digest = raw.get("model_ast_digest")
    if not isinstance(w_digest, str) or not w_digest.strip():
        diags.append(
            Diagnostic("missing_digest", "$.model_ast_digest", "model_ast_digest is required")
        )
        w_digest = ""

    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _KIND_TO_VERDICT:
        diags.append(
            Diagnostic("invalid_witness_kind", "$.kind", f"unsupported witness kind {kind!r}")
        )
        kind = ""

    expected_verdict = raw.get("expected_verdict")
    if kind and expected_verdict != _KIND_TO_VERDICT[kind]:
        diags.append(
            Diagnostic(
                "invalid_expected_verdict",
                "$.expected_verdict",
                f"kind {kind!r} expects expected_verdict {_KIND_TO_VERDICT[kind]!r}, "
                f"got {expected_verdict!r}",
            )
        )

    reading_pin = _validate_reading_pin(model, raw.get("reading_pin"), kind, raw, diags)

    if diags:
        raise UnderspecError(diags)

    digest_match = w_digest == model.model_ast_digest
    if not digest_match and not allow_digest_mismatch:
        raise UnderspecError(
            [
                Diagnostic(
                    "digest_mismatch",
                    "$.model_ast_digest",
                    f"witness digest {w_digest} does not match model digest "
                    f"{model.model_ast_digest} (pass --allow-digest-mismatch to replay anyway)",
                )
            ]
        )

    # Validate concrete input/behavior values; domain/type/enum violations are replay failures.
    try:
        x_val = parse_var_record(raw.get("input"), model.inputs, "$.input", "root.x")
    except ValueValidationError as exc:
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"invalid input at {exc.path}: {exc.message}",
            source_file,
        )

    domain_fails = eval_domain_ok(model, x_val)
    if domain_fails:
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"input violates domain_constraints: {', '.join(domain_fails)}",
            source_file,
        )

    if kind == "totality_hole":
        return _replay_totality_hole(
            model, raw, x_val, reading_pin, witness_id, digest_match, source_file
        )

    try:
        b_val = parse_var_record(raw.get("behavior"), model.behavior, "$.behavior", "root.b")
    except ValueValidationError as exc:
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"invalid behavior at {exc.path}: {exc.message}",
            source_file,
        )

    if kind == "sanity_admitted":
        fails = eval_behavior_failures(model, x_val, b_val, reading_pin)
        if fails:
            return ReplayOutcome(
                witness_id,
                kind,
                False,
                digest_match,
                f"expected admitted but failed: {', '.join(fails)}",
                source_file,
            )
        return ReplayOutcome(
            witness_id, kind, True, digest_match, "admitted behavior verified", source_file
        )

    if kind == "assertion_counterexample":
        return _replay_assertion_counterexample(
            model, raw, x_val, b_val, reading_pin, witness_id, digest_match, source_file
        )

    if kind == "sanity_forbidden":
        fails = eval_behavior_failures(model, x_val, b_val, reading_pin)
        if not fails:
            return ReplayOutcome(
                witness_id,
                kind,
                False,
                digest_match,
                "expected forbidden but behavior is admitted",
                source_file,
            )
        return ReplayOutcome(
            witness_id,
            kind,
            True,
            digest_match,
            f"forbidden behavior verified (failed: {', '.join(fails)})",
            source_file,
        )

    if kind == "consumer_assumption_violation":
        return _replay_consumer_assumption(
            model, raw, x_val, b_val, reading_pin, witness_id, digest_match, source_file
        )

    if kind == "reading_split":
        return _replay_reading_split(
            model, raw, x_val, b_val, reading_pin, witness_id, digest_match, source_file
        )

    if kind == "divergence":
        return _replay_divergence(
            model, raw, x_val, b_val, reading_pin, witness_id, kind, digest_match, source_file
        )

    if kind == "regression":
        if raw.get("behavior_alt") is not None:
            return _replay_divergence(
                model, raw, x_val, b_val, reading_pin, witness_id, kind, digest_match, source_file
            )
        fails = eval_behavior_failures(model, x_val, b_val, reading_pin)
        if fails:
            return ReplayOutcome(
                witness_id,
                kind,
                False,
                digest_match,
                f"regression behavior failed: {', '.join(fails)}",
                source_file,
            )
        return ReplayOutcome(
            witness_id, kind, True, digest_match, "regression behavior verified", source_file
        )

    raise AssertionError(f"unhandled witness kind: {kind!r}")


def _replay_assertion_counterexample(
    model: FormalModel,
    raw: dict[str, Any],
    x_val: RecordValue,
    b_val: RecordValue,
    reading_pin: dict[str, str],
    witness_id: str,
    digest_match: bool,
    source_file: str | None,
) -> ReplayOutcome:
    assertion_id = raw.get("assertion_id")
    if not isinstance(assertion_id, str) or not assertion_id:
        return ReplayOutcome(
            witness_id,
            "assertion_counterexample",
            False,
            digest_match,
            "assertion_id is required for an assertion counterexample",
            source_file,
        )
    assertions = [item for item in model.assumptions if item.id == assertion_id]
    if len(assertions) != 1:
        return ReplayOutcome(
            witness_id,
            "assertion_counterexample",
            False,
            digest_match,
            f"assertion {assertion_id!r} is not present in the Probe semantic view",
            source_file,
        )
    failures = eval_behavior_failures(model, x_val, b_val, reading_pin)
    if assertion_id not in failures or any(item != assertion_id for item in failures):
        return ReplayOutcome(
            witness_id,
            "assertion_counterexample",
            False,
            digest_match,
            "expected only the named assertion to fail on the counterexample",
            source_file,
        )
    return ReplayOutcome(
        witness_id,
        "assertion_counterexample",
        True,
        digest_match,
        f"counterexample refutes Probe assertion {assertion_id!r}",
        source_file,
    )


def _validate_reading_pin(
    model: FormalModel,
    raw_pin: Any,
    kind: str,
    raw: dict[str, Any],
    diags: list[Diagnostic],
) -> dict[str, str]:
    if raw_pin is None:
        raw_pin = {}
    if not isinstance(raw_pin, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw_pin.items()
    ):
        diags.append(
            Diagnostic(
                "invalid_reading_pin", "$.reading_pin", "reading_pin must map group->reading"
            )
        )
        return {}
    group_map = {g.id: g for g in model.competing_readings}
    for gid, rid in raw_pin.items():
        if gid not in group_map:
            diags.append(
                Diagnostic(
                    "invalid_reading_pin", "$.reading_pin", f"unknown competing group {gid!r}"
                )
            )
            continue
        if rid not in {r.id for r in group_map[gid].readings}:
            diags.append(
                Diagnostic(
                    "invalid_reading_pin",
                    "$.reading_pin",
                    f"unknown reading {rid!r} in group {gid!r}",
                )
            )
    split_gid = raw.get("competing_group_id") if kind == "reading_split" else None
    for gid in group_map:
        if gid == split_gid:
            continue
        if gid not in raw_pin:
            diags.append(
                Diagnostic(
                    "missing_reading_pin",
                    "$.reading_pin",
                    f"reading_pin must explicitly pin competing group {gid!r}",
                )
            )
    return dict(raw_pin)


def _resolve_observer(model: FormalModel, raw_obs_id: Any) -> Observer | None:
    if raw_obs_id is None:
        return model.observers[0] if len(model.observers) == 1 else None
    if not isinstance(raw_obs_id, str):
        return None
    for obs in model.observers:
        if obs.id == raw_obs_id:
            return obs
    return None


def _replay_divergence(
    model: FormalModel,
    raw: dict[str, Any],
    x_val: RecordValue,
    b_val: RecordValue,
    reading_pin: dict[str, str],
    witness_id: str,
    kind: str,
    digest_match: bool,
    source_file: str | None,
) -> ReplayOutcome:
    if raw.get("behavior_alt") is None:
        return ReplayOutcome(
            witness_id, kind, False, digest_match, "behavior_alt is required", source_file
        )
    try:
        b_alt = parse_var_record(
            raw.get("behavior_alt"), model.behavior, "$.behavior_alt", "root.b"
        )
    except ValueValidationError as exc:
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"invalid behavior_alt at {exc.path}: {exc.message}",
            source_file,
        )

    fails_a = eval_behavior_failures(model, x_val, b_val, reading_pin)
    if fails_a:
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"behavior rejected by: {', '.join(fails_a)}",
            source_file,
        )
    fails_b = eval_behavior_failures(model, x_val, b_alt, reading_pin)
    if fails_b:
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"behavior_alt rejected by: {', '.join(fails_b)}",
            source_file,
        )

    observer = _resolve_observer(model, raw.get("observer_id"))
    if observer is None:
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"unknown or ambiguous observer_id {raw.get('observer_id')!r}",
            source_file,
        )

    obs_a = eval_ast(observer.ast, {"x": x_val, "b": b_val})
    obs_b = eval_ast(observer.ast, {"x": x_val, "b": b_alt})

    obs_vals_raw = raw.get("observer_values")
    if obs_vals_raw is not None:
        if not isinstance(obs_vals_raw, list) or len(obs_vals_raw) != 2:
            return ReplayOutcome(
                witness_id,
                kind,
                False,
                digest_match,
                "observer_values must be a 2-element list",
                source_file,
            )
        try:
            exp_a = parse_json_value_for_obs(
                obs_vals_raw[0], observer.ast["type"], "$.observer_values[0]"
            )
            exp_b = parse_json_value_for_obs(
                obs_vals_raw[1], observer.ast["type"], "$.observer_values[1]"
            )
        except ValueValidationError as exc:
            return ReplayOutcome(
                witness_id,
                kind,
                False,
                digest_match,
                f"invalid observer_values at {exc.path}: {exc.message}",
                source_file,
            )
        if not values_equal(obs_a, exp_a) or not values_equal(obs_b, exp_b):
            return ReplayOutcome(
                witness_id,
                kind,
                False,
                digest_match,
                f"forged observer_values: recorded [{canonical_json(value_to_json(exp_a))}, "
                f"{canonical_json(value_to_json(exp_b))}] != computed "
                f"[{canonical_json(value_to_json(obs_a))}, {canonical_json(value_to_json(obs_b))}]",
                source_file,
            )

    if values_equal(obs_a, obs_b):
        return ReplayOutcome(
            witness_id,
            kind,
            False,
            digest_match,
            f"no divergence under observer {observer.id!r}: both evaluate to "
            f"{canonical_json(value_to_json(obs_a))}",
            source_file,
        )

    claimed_pv = raw.get("permitted_by") or []
    if claimed_pv:
        actual_pv = set(matching_permitted_variations(model, x_val, b_val, b_alt, observer.id))
        missing = [p for p in claimed_pv if p not in actual_pv]
        if missing:
            return ReplayOutcome(
                witness_id,
                kind,
                False,
                digest_match,
                f"permitted_by mismatch: {', '.join(missing)} do not cover this pair",
                source_file,
            )

    return ReplayOutcome(
        witness_id,
        kind,
        True,
        digest_match,
        f"divergence verified under observer {observer.id!r} "
        f"({canonical_json(value_to_json(obs_a))} != {canonical_json(value_to_json(obs_b))})",
        source_file,
    )


def _replay_reading_split(
    model: FormalModel,
    raw: dict[str, Any],
    x_val: RecordValue,
    b_val: RecordValue,
    reading_pin: dict[str, str],
    witness_id: str,
    digest_match: bool,
    source_file: str | None,
) -> ReplayOutcome:
    gid = raw.get("competing_group_id")
    grp: CompetingGroup | None = next((g for g in model.competing_readings if g.id == gid), None)
    if grp is None:
        return ReplayOutcome(
            witness_id,
            "reading_split",
            False,
            digest_match,
            f"unknown competing_group_id {gid!r}",
            source_file,
        )
    rmap = {r.id: r for r in grp.readings}
    ra, rb = raw.get("reading_a"), raw.get("reading_b")
    acc, rej = raw.get("accepted_by"), raw.get("rejected_by")
    if ra not in rmap or rb not in rmap or ra == rb:
        return ReplayOutcome(
            witness_id,
            "reading_split",
            False,
            digest_match,
            "reading_a and reading_b must be distinct readings in group",
            source_file,
        )
    if acc not in {ra, rb} or rej not in {ra, rb} or acc == rej:
        return ReplayOutcome(
            witness_id,
            "reading_split",
            False,
            digest_match,
            "accepted_by/rejected_by must partition {reading_a, reading_b}",
            source_file,
        )
    base_fails = eval_behavior_failures(model, x_val, b_val, reading_pin, skip_group_id=grp.id)
    if base_fails:
        return ReplayOutcome(
            witness_id,
            "reading_split",
            False,
            digest_match,
            f"base constraints failed: {', '.join(base_fails)}",
            source_file,
        )
    env: dict[str, RuntimeValue] = {"x": x_val, "b": b_val}
    acc_ok = _as_bool(eval_ast(rmap[acc].ast, env))
    rej_ok = _as_bool(eval_ast(rmap[rej].ast, env))
    if not acc_ok or rej_ok:
        return ReplayOutcome(
            witness_id,
            "reading_split",
            False,
            digest_match,
            f"reading_split mismatch: accepted_by {acc!r}={acc_ok}, rejected_by {rej!r}={rej_ok}",
            source_file,
        )
    return ReplayOutcome(
        witness_id,
        "reading_split",
        True,
        digest_match,
        f"reading_split verified ({acc!r} accepts, {rej!r} rejects)",
        source_file,
    )


def _replay_consumer_assumption(
    model: FormalModel,
    raw: dict[str, Any],
    x_val: RecordValue,
    b_val: RecordValue,
    reading_pin: dict[str, str],
    witness_id: str,
    digest_match: bool,
    source_file: str | None,
) -> ReplayOutcome:
    aid = raw.get("assumption_id")
    ca = next((c for c in model.consumer_assumptions if c.id == aid), None)
    if ca is None:
        return ReplayOutcome(
            witness_id,
            "consumer_assumption_violation",
            False,
            digest_match,
            f"unknown assumption_id {aid!r}",
            source_file,
        )
    fails = eval_behavior_failures(model, x_val, b_val, reading_pin)
    if fails:
        return ReplayOutcome(
            witness_id,
            "consumer_assumption_violation",
            False,
            digest_match,
            f"behavior rejected by model: {', '.join(fails)}",
            source_file,
        )
    if _as_bool(eval_ast(ca.ast, {"x": x_val, "b": b_val})):
        return ReplayOutcome(
            witness_id,
            "consumer_assumption_violation",
            False,
            digest_match,
            f"consumer assumption {aid!r} holds on witness (expected violation)",
            source_file,
        )
    return ReplayOutcome(
        witness_id,
        "consumer_assumption_violation",
        True,
        digest_match,
        f"consumer assumption {aid!r} violation verified",
        source_file,
    )


def _replay_totality_hole(
    model: FormalModel,
    raw: dict[str, Any],
    x_val: RecordValue,
    reading_pin: dict[str, str],
    witness_id: str,
    digest_match: bool,
    source_file: str | None,
) -> ReplayOutcome:
    # A concrete record can verify D(x) and (if behavior provided) ¬S(x, b); proving ∀b: ¬S(x, b)
    # requires the solver (`check`), never a single sample alone.
    beh_raw = raw.get("behavior")
    if beh_raw is not None:
        try:
            b_val = parse_var_record(beh_raw, model.behavior, "$.behavior", "root.b")
        except ValueValidationError as exc:
            return ReplayOutcome(
                witness_id,
                "totality_hole",
                False,
                digest_match,
                f"invalid behavior at {exc.path}: {exc.message}",
                source_file,
            )
        fails = eval_behavior_failures(model, x_val, b_val, reading_pin)
        if not fails:
            return ReplayOutcome(
                witness_id,
                "totality_hole",
                False,
                digest_match,
                "supplied behavior is actually admitted; input is not a totality hole",
                source_file,
            )
    return ReplayOutcome(
        witness_id,
        "totality_hole",
        True,
        digest_match,
        "totality_hole input admissible (universal ∀b non-existence requires `check`)",
        source_file,
    )
