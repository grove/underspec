"""Canonical finite type definitions and deterministic JSON hashing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, TypeGuard

from underspec.errors import Diagnostic


def is_strict_int(value: Any) -> TypeGuard[int]:
    """Return True for JSON integers, excluding booleans."""
    return isinstance(value, int) and not isinstance(value, bool)


def canonical_json(obj: Any) -> str:
    """Serialize data using Underspec's canonical UTF-8 JSON rules."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_bytes(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_json(obj: Any) -> str:
    return sha256_text(canonical_json(obj))


class TypeDef:
    """Base class for canonical MVP types."""

    def to_ast_dict(self) -> dict[str, Any]:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class BoolType(TypeDef):
    def to_ast_dict(self) -> dict[str, Any]:
        return {"type": "bool"}


@dataclass(frozen=True, slots=True)
class IntType(TypeDef):
    """Finite integer type, or internal unbounded expr marker when bounds are None."""

    min_val: int | None = None
    max_val: int | None = None
    values: tuple[int, ...] | None = None

    @property
    def is_finite(self) -> bool:
        return self.values is not None or (self.min_val is not None and self.max_val is not None)

    @property
    def static_min(self) -> int | None:
        if self.values is not None:
            return min(self.values)
        return self.min_val

    @property
    def static_max(self) -> int | None:
        if self.values is not None:
            return max(self.values)
        return self.max_val

    def to_ast_dict(self) -> dict[str, Any]:
        if self.values is not None:
            return {"type": "int", "values": list(self.values)}
        if self.min_val is not None and self.max_val is not None:
            return {"type": "int", "min": self.min_val, "max": self.max_val}
        return {"type": "int"}


@dataclass(frozen=True, slots=True)
class EnumType(TypeDef):
    values: tuple[str, ...]
    nominal_id: str

    def to_ast_dict(self) -> dict[str, Any]:
        return {"type": "enum", "nominal_id": self.nominal_id, "values": list(self.values)}


@dataclass(frozen=True, slots=True)
class OptionalType(TypeDef):
    of: TypeDef

    def to_ast_dict(self) -> dict[str, Any]:
        return {"type": "optional", "of": self.of.to_ast_dict()}


@dataclass(frozen=True, slots=True)
class RecordType(TypeDef):
    fields: tuple[tuple[str, TypeDef], ...]
    nominal_id: str | None = None

    def field_map(self) -> dict[str, TypeDef]:
        return dict(self.fields)

    def to_ast_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "type": "record",
            "fields": {name: ftype.to_ast_dict() for name, ftype in self.fields},
        }
        if self.nominal_id is not None:
            result["nominal_id"] = self.nominal_id
        return result


@dataclass(frozen=True, slots=True)
class SetType(TypeDef):
    of: TypeDef
    max_len: int

    def to_ast_dict(self) -> dict[str, Any]:
        return {"type": "set", "of": self.of.to_ast_dict(), "max_len": self.max_len}


@dataclass(frozen=True, slots=True)
class SeqType(TypeDef):
    of: TypeDef
    max_len: int

    def to_ast_dict(self) -> dict[str, Any]:
        return {"type": "seq", "of": self.of.to_ast_dict(), "max_len": self.max_len}


BOOL_TYPE = BoolType()
EXPR_INT_TYPE = IntType()


def types_compatible(a: TypeDef, b: TypeDef) -> bool:
    """Return True if two expression types are compatible for equality/unification."""
    if isinstance(a, BoolType) and isinstance(b, BoolType):
        return True
    if isinstance(a, IntType) and isinstance(b, IntType):
        return True
    if isinstance(a, EnumType) and isinstance(b, EnumType):
        return a.nominal_id == b.nominal_id
    if isinstance(a, OptionalType) and isinstance(b, OptionalType):
        return types_compatible(a.of, b.of)
    if isinstance(a, RecordType) and isinstance(b, RecordType):
        if a.nominal_id is not None or b.nominal_id is not None:
            return a.nominal_id == b.nominal_id
        if [k for k, _ in a.fields] != [k for k, _ in b.fields]:
            return False
        return all(
            types_compatible(va, vb) for (_, va), (_, vb) in zip(a.fields, b.fields, strict=True)
        )
    if isinstance(a, SetType) and isinstance(b, SetType):
        return types_compatible(a.of, b.of)
    if isinstance(a, SeqType) and isinstance(b, SeqType):
        return types_compatible(a.of, b.of)
    return False


def join_collection_types(a: TypeDef, b: TypeDef) -> TypeDef | None:
    """Compute a common type when combining two compatible expressions (e.g. if/set/seq)."""
    if not types_compatible(a, b):
        return None
    if isinstance(a, IntType) and isinstance(b, IntType):
        if a.is_finite and b.is_finite:
            lo = min(a.static_min, b.static_min)  # type: ignore[type-var]
            hi = max(a.static_max, b.static_max)  # type: ignore[type-var]
            return IntType(min_val=lo, max_val=hi)
        return EXPR_INT_TYPE
    if isinstance(a, SetType) and isinstance(b, SetType):
        elem = join_collection_types(a.of, b.of)
        return SetType(elem, max(a.max_len, b.max_len)) if elem is not None else None
    if isinstance(a, SeqType) and isinstance(b, SeqType):
        elem = join_collection_types(a.of, b.of)
        return SeqType(elem, max(a.max_len, b.max_len)) if elem is not None else None
    if isinstance(a, OptionalType) and isinstance(b, OptionalType):
        inner = join_collection_types(a.of, b.of)
        return OptionalType(inner) if inner is not None else None
    if isinstance(a, RecordType) and isinstance(b, RecordType):
        if a.nominal_id is not None:
            return a
        joined_fields: list[tuple[str, TypeDef]] = []
        for (name, va), (_, vb) in zip(a.fields, b.fields, strict=True):
            jf = join_collection_types(va, vb)
            if jf is None:
                return None
            joined_fields.append((name, jf))
        return RecordType(tuple(joined_fields), nominal_id=None)
    return a


def parse_type_def(
    raw: Any,
    path: str,
    named_types: dict[str, TypeDef],
    diagnostics: list[Diagnostic],
    *,
    allow_refs: bool = True,
    resolving: set[str] | None = None,
    raw_named_defs: dict[str, Any] | None = None,
) -> TypeDef | None:
    """Parse and validate a JSON TypeDef declaration."""
    if not isinstance(raw, dict):
        diagnostics.append(Diagnostic("invalid_type", path, "type definition must be an object"))
        return None

    kind = raw.get("type")
    if not isinstance(kind, str):
        diagnostics.append(
            Diagnostic("invalid_type", f"{path}.type", "type field must be a string")
        )
        return None

    if kind == "bool":
        _reject_extra_keys(raw, {"type"}, path, diagnostics)
        return BOOL_TYPE

    if kind == "int":
        has_range = "min" in raw or "max" in raw
        has_values = "values" in raw
        if has_range and has_values:
            diagnostics.append(
                Diagnostic("invalid_type", path, "int type cannot specify both min/max and values")
            )
            return None
        if has_values:
            _reject_extra_keys(raw, {"type", "values"}, path, diagnostics)
            vals = raw["values"]
            if not isinstance(vals, list) or not vals or not all(is_strict_int(v) for v in vals):
                diagnostics.append(
                    Diagnostic(
                        "invalid_type",
                        f"{path}.values",
                        "int values must be a non-empty list of integers",
                    )
                )
                return None
            if len(set(vals)) != len(vals):
                diagnostics.append(
                    Diagnostic("invalid_type", f"{path}.values", "int values must be unique")
                )
                return None
            return IntType(values=tuple(sorted(vals)))
        if has_range:
            _reject_extra_keys(raw, {"type", "min", "max"}, path, diagnostics)
            lo = raw.get("min")
            hi = raw.get("max")
            if not is_strict_int(lo) or not is_strict_int(hi):
                diagnostics.append(
                    Diagnostic("invalid_type", path, "int type requires integer min and max")
                )
                return None
            if lo > hi:
                diagnostics.append(
                    Diagnostic("invalid_type", path, f"int min ({lo}) must be <= max ({hi})")
                )
                return None
            return IntType(min_val=lo, max_val=hi)
        diagnostics.append(
            Diagnostic(
                "unbounded_int",
                path,
                "unbounded bare int type is rejected; specify min/max or values",
            )
        )
        return None

    if kind == "enum":
        _reject_extra_keys(raw, {"type", "values"}, path, diagnostics)
        vals = raw.get("values")
        if not isinstance(vals, list) or not vals or not all(isinstance(v, str) for v in vals):
            diagnostics.append(
                Diagnostic(
                    "invalid_type",
                    f"{path}.values",
                    "enum values must be a non-empty list of strings",
                )
            )
            return None
        if any(v == "" for v in vals):
            diagnostics.append(
                Diagnostic("invalid_type", f"{path}.values", "enum values must be non-empty")
            )
            return None
        if len(set(vals)) != len(vals):
            diagnostics.append(
                Diagnostic("invalid_type", f"{path}.values", "enum values must be unique")
            )
            return None
        return EnumType(values=tuple(vals), nominal_id=path)

    if kind == "optional":
        _reject_extra_keys(raw, {"type", "of"}, path, diagnostics)
        if "of" not in raw:
            diagnostics.append(Diagnostic("invalid_type", path, "optional type requires 'of'"))
            return None
        inner = parse_type_def(
            raw["of"],
            f"{path}.of",
            named_types,
            diagnostics,
            allow_refs=allow_refs,
            resolving=resolving,
            raw_named_defs=raw_named_defs,
        )
        return OptionalType(inner) if inner is not None else None

    if kind == "record":
        _reject_extra_keys(raw, {"type", "fields"}, path, diagnostics)
        fields_raw = raw.get("fields")
        if not isinstance(fields_raw, dict) or not fields_raw:
            diagnostics.append(
                Diagnostic(
                    "invalid_type",
                    f"{path}.fields",
                    "record fields must be a non-empty object",
                )
            )
            return None
        parsed_fields: list[tuple[str, TypeDef]] = []
        ok = True
        for fname in sorted(fields_raw):
            if not _is_ident(fname):
                diagnostics.append(
                    Diagnostic(
                        "invalid_identifier",
                        f"{path}.fields.{fname}",
                        f"invalid record field name {fname!r}",
                    )
                )
                ok = False
                continue
            ftype = parse_type_def(
                fields_raw[fname],
                f"{path}.fields.{fname}",
                named_types,
                diagnostics,
                allow_refs=allow_refs,
                resolving=resolving,
                raw_named_defs=raw_named_defs,
            )
            if ftype is None:
                ok = False
            else:
                parsed_fields.append((fname, ftype))
        return RecordType(tuple(parsed_fields), nominal_id=path) if ok else None

    if kind in {"set", "seq"}:
        _reject_extra_keys(raw, {"type", "of", "max_len"}, path, diagnostics)
        if "of" not in raw:
            diagnostics.append(Diagnostic("invalid_type", path, f"{kind} type requires 'of'"))
            return None
        max_len = raw.get("max_len")
        if not is_strict_int(max_len) or max_len < 0:
            diagnostics.append(
                Diagnostic(
                    "invalid_type",
                    f"{path}.max_len",
                    f"{kind} max_len must be an integer >= 0",
                )
            )
            return None
        inner = parse_type_def(
            raw["of"],
            f"{path}.of",
            named_types,
            diagnostics,
            allow_refs=allow_refs,
            resolving=resolving,
            raw_named_defs=raw_named_defs,
        )
        if inner is None:
            return None
        return SetType(inner, max_len) if kind == "set" else SeqType(inner, max_len)

    if kind == "ref":
        if not allow_refs:
            diagnostics.append(Diagnostic("invalid_type", path, "type refs are not allowed here"))
            return None
        _reject_extra_keys(raw, {"type", "name"}, path, diagnostics)
        name = raw.get("name")
        if not isinstance(name, str) or not name:
            diagnostics.append(
                Diagnostic("invalid_type", f"{path}.name", "ref name must be a non-empty string")
            )
            return None
        if name in named_types:
            return named_types[name]
        if raw_named_defs is not None and name in raw_named_defs:
            active = set() if resolving is None else resolving
            if name in active:
                diagnostics.append(
                    Diagnostic("cyclic_type", path, f"cyclic type reference to {name!r}")
                )
                return None
            active.add(name)
            try:
                resolved = parse_type_def(
                    raw_named_defs[name],
                    f"$.types.{name}",
                    named_types,
                    diagnostics,
                    allow_refs=True,
                    resolving=active,
                    raw_named_defs=raw_named_defs,
                )
            finally:
                active.discard(name)
            if resolved is not None:
                named_types[name] = resolved
            return resolved
        diagnostics.append(Diagnostic("unknown_type", path, f"unknown named type {name!r}"))
        return None

    diagnostics.append(Diagnostic("unsupported_type", path, f"unsupported type kind {kind!r}"))
    return None


def _reject_extra_keys(
    raw: dict[str, Any], allowed: set[str], path: str, diagnostics: list[Diagnostic]
) -> None:
    for key in sorted(raw):
        if key not in allowed:
            diagnostics.append(
                Diagnostic("unknown_field", f"{path}.{key}", f"unexpected field {key!r}")
            )


def _is_ident(name: str) -> bool:
    return (
        bool(name)
        and (name[0].isalpha() or name[0] == "_")
        and all(ch.isalnum() or ch == "_" for ch in name)
    )
