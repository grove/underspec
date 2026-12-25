"""Model-scoped SMT-LIB 2 lowering from canonical typed JSON AST."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from underspec.model import FormalModel
from underspec.typesys import (
    BoolType,
    EnumType,
    IntType,
    OptionalType,
    RecordType,
    SeqType,
    SetType,
    TypeDef,
    sha256_text,
)

# Cap for static unrolling of bounded range/domain folds so SMT files stay small.
MAX_RANGE_UNROLL = 256


class SmtLoweringError(Exception):
    """Raised when an expression or type cannot be lowered within static bounds."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _short_hash(text: str) -> str:
    return sha256_text(text).split(":")[1][:8]


def _sanitize_ident(name: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in name)
    return cleaned or "id"


def smt_int(val: int) -> str:
    return str(val) if val >= 0 else f"(- {-val})"


@dataclass(frozen=True, slots=True)
class SmtSet:
    """Symbolic finite collection of (present_bool, element_smt) pairs."""

    elem_type: TypeDef
    entries: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class SmtSeq:
    """Symbolic bounded sequence of positional (present_bool, element_smt) pairs."""

    elem_type: TypeDef
    entries: tuple[tuple[str, str], ...]


SmtValue = str | SmtSet | SmtSeq


@dataclass(frozen=True, slots=True)
class EnumSortInfo:
    sort_name: str
    values: tuple[str, ...]
    ctors: dict[str, str]


@dataclass(frozen=True, slots=True)
class OptionalSortInfo:
    sort_name: str
    none_ctor: str
    some_ctor: str
    val_sel: str
    inner_type: TypeDef


@dataclass(frozen=True, slots=True)
class RecordSortInfo:
    sort_name: str
    ctor: str
    field_sels: tuple[tuple[str, str, TypeDef], ...]


@dataclass(frozen=True, slots=True)
class SeqSortInfo:
    sort_name: str
    ctor: str
    len_sel: str
    slot_sels: tuple[str, ...]
    elem_type: TypeDef
    max_len: int


@dataclass(frozen=True, slots=True)
class SetSortInfo:
    sort_name: str
    ctor: str
    len_sel: str
    slot_sels: tuple[str, ...]
    elem_type: TypeDef
    max_len: int


class SmtContext:
    """Model-scoped SMT-LIB 2 declaration registry and AST compiler."""

    def __init__(self, model: FormalModel) -> None:
        self.model = model
        self.prefix = f"m_{_short_hash(model.id)}"
        self.declarations: list[str] = []
        self._declared_sorts: set[str] = set()
        self.enums: dict[str, EnumSortInfo] = {}
        self.optionals: dict[str, OptionalSortInfo] = {}
        self.records: dict[str, RecordSortInfo] = {}
        self.seqs: dict[str, SeqSortInfo] = {}
        self.sets: dict[str, SetSortInfo] = {}
        self._fresh_counter = 0

        self.x_type = RecordType(tuple(sorted(model.inputs.items())), nominal_id="root.x")
        self.b_type = RecordType(tuple(sorted(model.behavior.items())), nominal_id="root.b")
        # Eagerly register all declared input/behavior/named types.
        for t in model.types.values():
            self.smt_sort(t)
        self.x_sort = self.smt_sort(self.x_type)
        self.b_sort = self.smt_sort(self.b_type)

    def fresh_name(self, tag: str = "t") -> str:
        self._fresh_counter += 1
        return f"__{tag}_{self._fresh_counter}"

    def _erased_sort_key(self, typ: TypeDef) -> str:
        """Canonical SMT sort key erasing integer finite bounds (all ints share SMT `Int`)."""
        if isinstance(typ, BoolType):
            return "bool"
        if isinstance(typ, IntType):
            return "int"
        if isinstance(typ, EnumType):
            return f"enum:{typ.nominal_id}"
        if isinstance(typ, OptionalType):
            return f"opt({self._erased_sort_key(typ.of)})"
        if isinstance(typ, RecordType):
            if typ.nominal_id is not None:
                return f"rec:{typ.nominal_id}"
            fields = ",".join(f"{k}:{self._erased_sort_key(ft)}" for k, ft in typ.fields)
            return f"tup({fields})"
        if isinstance(typ, SeqType):
            return f"seq({self._erased_sort_key(typ.of)},{typ.max_len})"
        if isinstance(typ, SetType):
            return f"set({self._erased_sort_key(typ.of)},{typ.max_len})"
        return repr(typ.to_ast_dict())

    def _type_key(self, typ: TypeDef) -> str:
        return _short_hash(self._erased_sort_key(typ))

    def smt_sort(self, typ: TypeDef) -> str:
        if isinstance(typ, BoolType):
            return "Bool"
        if isinstance(typ, IntType):
            return "Int"
        if isinstance(typ, EnumType):
            return self._register_enum(typ).sort_name
        if isinstance(typ, OptionalType):
            return self._register_optional(typ).sort_name
        if isinstance(typ, RecordType):
            return self._register_record(typ).sort_name
        if isinstance(typ, SeqType):
            return self._register_seq(typ).sort_name
        if isinstance(typ, SetType):
            return self._register_set(typ).sort_name
        raise SmtLoweringError("unsupported_type", f"unsupported type {type(typ).__name__}")

    def _register_enum(self, typ: EnumType) -> EnumSortInfo:
        key = typ.nominal_id
        if key in self.enums:
            return self.enums[key]
        sort_name = f"E_{self.prefix}_{_short_hash(key)}"
        ctors = {val: f"{sort_name}_c{idx}" for idx, val in enumerate(typ.values)}
        ctor_decls = " ".join(f"({ctors[v]})" for v in typ.values)
        self.declarations.append(f"(declare-datatype {sort_name} ({ctor_decls}))")
        self._declared_sorts.add(sort_name)
        info = EnumSortInfo(sort_name=sort_name, values=typ.values, ctors=ctors)
        self.enums[key] = info
        return info

    def _register_optional(self, typ: OptionalType) -> OptionalSortInfo:
        key = self._type_key(typ)
        if key in self.optionals:
            return self.optionals[key]
        inner_sort = self.smt_sort(typ.of)
        sort_name = f"Opt_{self.prefix}_{key}"
        none_ctor = f"{sort_name}_none"
        some_ctor = f"{sort_name}_some"
        val_sel = f"{sort_name}_val"
        self.declarations.append(
            f"(declare-datatype {sort_name} (({none_ctor}) ({some_ctor} ({val_sel} {inner_sort}))))"
        )
        self._declared_sorts.add(sort_name)
        info = OptionalSortInfo(
            sort_name=sort_name,
            none_ctor=none_ctor,
            some_ctor=some_ctor,
            val_sel=val_sel,
            inner_type=typ.of,
        )
        self.optionals[key] = info
        return info

    def _register_record(self, typ: RecordType) -> RecordSortInfo:
        key = typ.nominal_id if typ.nominal_id is not None else f"anon_{self._type_key(typ)}"
        if key in self.records:
            return self.records[key]
        field_sels: list[tuple[str, str, TypeDef]] = []
        sort_name = f"Rec_{self.prefix}_{_short_hash(key)}"
        ctor = f"{sort_name}_mk"
        sel_parts: list[str] = []
        for fname, ftype in typ.fields:
            fsort = self.smt_sort(ftype)
            sel = f"{sort_name}_f_{_sanitize_ident(fname)}"
            field_sels.append((fname, sel, ftype))
            sel_parts.append(f"({sel} {fsort})")
        self.declarations.append(f"(declare-datatype {sort_name} (({ctor} {' '.join(sel_parts)})))")
        self._declared_sorts.add(sort_name)
        info = RecordSortInfo(sort_name=sort_name, ctor=ctor, field_sels=tuple(field_sels))
        self.records[key] = info
        return info

    def _register_seq(self, typ: SeqType) -> SeqSortInfo:
        key = self._type_key(typ)
        if key in self.seqs:
            return self.seqs[key]
        elem_sort = self.smt_sort(typ.of)
        sort_name = f"Seq_{self.prefix}_{key}"
        ctor = f"{sort_name}_mk"
        len_sel = f"{sort_name}_len"
        slot_sels = tuple(f"{sort_name}_s{i}" for i in range(typ.max_len))
        parts = [f"({len_sel} Int)"] + [f"({s} {elem_sort})" for s in slot_sels]
        self.declarations.append(f"(declare-datatype {sort_name} (({ctor} {' '.join(parts)})))")
        self._declared_sorts.add(sort_name)
        info = SeqSortInfo(
            sort_name=sort_name,
            ctor=ctor,
            len_sel=len_sel,
            slot_sels=slot_sels,
            elem_type=typ.of,
            max_len=typ.max_len,
        )
        self.seqs[key] = info
        return info

    def _register_set(self, typ: SetType) -> SetSortInfo:
        key = self._type_key(typ)
        if key in self.sets:
            return self.sets[key]
        elem_sort = self.smt_sort(typ.of)
        sort_name = f"Set_{self.prefix}_{key}"
        ctor = f"{sort_name}_mk"
        len_sel = f"{sort_name}_len"
        slot_sels = tuple(f"{sort_name}_s{i}" for i in range(typ.max_len))
        parts = [f"({len_sel} Int)"] + [f"({s} {elem_sort})" for s in slot_sels]
        self.declarations.append(f"(declare-datatype {sort_name} (({ctor} {' '.join(parts)})))")
        self._declared_sorts.add(sort_name)
        info = SetSortInfo(
            sort_name=sort_name,
            ctor=ctor,
            len_sel=len_sel,
            slot_sels=slot_sels,
            elem_type=typ.of,
            max_len=typ.max_len,
        )
        self.sets[key] = info
        return info

    # -----------------------------------------------------------------------
    # Domain constraints & canonical padding
    # -----------------------------------------------------------------------

    def canonical_default(self, typ: TypeDef) -> str:
        if isinstance(typ, BoolType):
            return "false"
        if isinstance(typ, IntType):
            if typ.values is not None:
                return smt_int(typ.values[0])
            if typ.min_val is not None:
                return smt_int(typ.min_val)
            return "0"
        if isinstance(typ, EnumType):
            info = self._register_enum(typ)
            return info.ctors[typ.values[0]]
        if isinstance(typ, OptionalType):
            return self._register_optional(typ).none_ctor
        if isinstance(typ, RecordType):
            rinfo = self._register_record(typ)
            args = [self.canonical_default(ft) for _, _, ft in rinfo.field_sels]
            return f"({rinfo.ctor} {' '.join(args)})"
        if isinstance(typ, SeqType):
            sinfo = self._register_seq(typ)
            args = ["0"] + [self.canonical_default(typ.of) for _ in range(typ.max_len)]
            return f"({sinfo.ctor} {' '.join(args)})"
        if isinstance(typ, SetType):
            stinfo = self._register_set(typ)
            args = ["0"] + [self.canonical_default(typ.of) for _ in range(typ.max_len)]
            return f"({stinfo.ctor} {' '.join(args)})"
        raise SmtLoweringError("unsupported_type", f"no default for {type(typ).__name__}")

    def type_invariant(self, term: str, typ: TypeDef) -> list[str]:
        """Return SMT-LIB 2 assertions constraining `term` to `typ`'s exact finite domain."""
        if isinstance(typ, (BoolType, EnumType)):
            return []
        if isinstance(typ, IntType):
            if typ.values is not None:
                if len(typ.values) == 1:
                    return [f"(= {term} {smt_int(typ.values[0])})"]
                disj = " ".join(f"(= {term} {smt_int(v)})" for v in typ.values)
                return [f"(or {disj})"]
            if typ.min_val is not None and typ.max_val is not None:
                return [
                    f"(and (<= {smt_int(typ.min_val)} {term}) (<= {term} {smt_int(typ.max_val)}))"
                ]
            return []
        if isinstance(typ, OptionalType):
            oinfo = self._register_optional(typ)
            inner_invs = self.type_invariant(f"({oinfo.val_sel} {term})", typ.of)
            if not inner_invs:
                return []
            conj = _smt_and(inner_invs)
            return [f"(=> ((_ is {oinfo.some_ctor}) {term}) {conj})"]
        if isinstance(typ, RecordType):
            rinfo = self._register_record(typ)
            invs: list[str] = []
            for _, sel, ftype in rinfo.field_sels:
                invs.extend(self.type_invariant(f"({sel} {term})", ftype))
            return invs
        if isinstance(typ, SeqType):
            sinfo = self._register_seq(typ)
            default_val = self.canonical_default(typ.of)
            invs = [
                f"(and (<= 0 ({sinfo.len_sel} {term})) (<= ({sinfo.len_sel} {term}) {typ.max_len}))"
            ]
            for idx, sel in enumerate(sinfo.slot_sels):
                slot_term = f"({sel} {term})"
                elem_invs = self.type_invariant(slot_term, typ.of)
                if elem_invs:
                    invs.append(f"(=> (< {idx} ({sinfo.len_sel} {term})) {_smt_and(elem_invs)})")
                invs.append(
                    f"(=> (<= ({sinfo.len_sel} {term}) {idx}) (= {slot_term} {default_val}))"
                )
            return invs
        if isinstance(typ, SetType):
            stinfo = self._register_set(typ)
            default_val = self.canonical_default(typ.of)
            invs = [
                f"(and (<= 0 ({stinfo.len_sel} {term})) "
                f"(<= ({stinfo.len_sel} {term}) {typ.max_len}))"
            ]
            for idx, sel in enumerate(stinfo.slot_sels):
                slot_term = f"({sel} {term})"
                elem_invs = self.type_invariant(slot_term, typ.of)
                if elem_invs:
                    invs.append(f"(=> (< {idx} ({stinfo.len_sel} {term})) {_smt_and(elem_invs)})")
                invs.append(
                    f"(=> (<= ({stinfo.len_sel} {term}) {idx}) (= {slot_term} {default_val}))"
                )
                if idx > 0:
                    prev_term = f"({stinfo.slot_sels[idx - 1]} {term})"
                    lt_expr = self.strict_lt(prev_term, slot_term, typ.of)
                    invs.append(f"(=> (< {idx} ({stinfo.len_sel} {term})) {lt_expr})")
            return invs
        return []

    def strict_lt(self, a: str, b: str, typ: TypeDef) -> str:
        """Total strict order `<_T` used to enforce canonical ordering on Set slots."""
        if isinstance(typ, BoolType):
            return f"(and (not {a}) {b})"
        if isinstance(typ, IntType):
            return f"(< {a} {b})"
        if isinstance(typ, EnumType):
            info = self._register_enum(typ)
            rank_a = self._enum_rank(a, info)
            rank_b = self._enum_rank(b, info)
            return f"(< {rank_a} {rank_b})"
        if isinstance(typ, OptionalType):
            oinfo = self._register_optional(typ)
            both_none = f"(and ((_ is {oinfo.none_ctor}) {a}) ((_ is {oinfo.none_ctor}) {b}))"
            a_none_b_some = f"(and ((_ is {oinfo.none_ctor}) {a}) ((_ is {oinfo.some_ctor}) {b}))"
            both_some = (
                f"(and ((_ is {oinfo.some_ctor}) {a}) ((_ is {oinfo.some_ctor}) {b}) "
                f"{self.strict_lt(f'({oinfo.val_sel} {a})', f'({oinfo.val_sel} {b})', typ.of)})"
            )
            return f"(or {a_none_b_some} (and (not {both_none}) {both_some}))"
        if isinstance(typ, RecordType):
            rinfo = self._register_record(typ)
            expr = "false"
            for _, sel, ftype in reversed(rinfo.field_sels):
                fa, fb = f"({sel} {a})", f"({sel} {b})"
                lt = self.strict_lt(fa, fb, ftype)
                eq = f"(= {fa} {fb})"
                expr = f"(or {lt} (and {eq} {expr}))"
            return expr
        if isinstance(typ, SeqType):
            sinfo = self._register_seq(typ)
            len_a, len_b = f"({sinfo.len_sel} {a})", f"({sinfo.len_sel} {b})"
            expr = f"(< {len_a} {len_b})"
            for idx in reversed(range(typ.max_len)):
                sel = sinfo.slot_sels[idx]
                fa, fb = f"({sel} {a})", f"({sel} {b})"
                lt = self.strict_lt(fa, fb, typ.of)
                eq = f"(= {fa} {fb})"
                expr = (
                    f"(ite (and (< {idx} {len_a}) (< {idx} {len_b})) "
                    f"(or {lt} (and {eq} {expr})) (< {len_a} {len_b}))"
                )
            return expr
        if isinstance(typ, SetType):
            stinfo = self._register_set(typ)
            len_a, len_b = f"({stinfo.len_sel} {a})", f"({stinfo.len_sel} {b})"
            expr = f"(< {len_a} {len_b})"
            for idx in reversed(range(typ.max_len)):
                sel = stinfo.slot_sels[idx]
                fa, fb = f"({sel} {a})", f"({sel} {b})"
                lt = self.strict_lt(fa, fb, typ.of)
                eq = f"(= {fa} {fb})"
                expr = (
                    f"(ite (and (< {idx} {len_a}) (< {idx} {len_b})) "
                    f"(or {lt} (and {eq} {expr})) (< {len_a} {len_b}))"
                )
            return expr
        raise SmtLoweringError("unsupported_type", f"cannot order type {type(typ).__name__}")

    def _enum_rank(self, term: str, info: EnumSortInfo) -> str:
        expr = str(len(info.values) - 1)
        for idx in range(len(info.values) - 2, -1, -1):
            ctor = info.ctors[info.values[idx]]
            expr = f"(ite (= {term} {ctor}) {idx} {expr})"
        return expr

    # -----------------------------------------------------------------------
    # Term-to-view helpers
    # -----------------------------------------------------------------------

    def as_smt_seq(self, val: SmtValue, typ: SeqType) -> SmtSeq:
        if isinstance(val, SmtSeq):
            return val
        assert isinstance(val, str)
        sinfo = self._register_seq(typ)
        len_t = f"({sinfo.len_sel} {val})"
        entries = tuple(
            (f"(< {i} {len_t})", f"({sel} {val})") for i, sel in enumerate(sinfo.slot_sels)
        )
        return SmtSeq(elem_type=typ.of, entries=entries)

    def as_smt_set(self, val: SmtValue, typ: SetType) -> SmtSet:
        if isinstance(val, SmtSet):
            return val
        assert isinstance(val, str)
        stinfo = self._register_set(typ)
        len_t = f"({stinfo.len_sel} {val})"
        entries = tuple(
            (f"(< {i} {len_t})", f"({sel} {val})") for i, sel in enumerate(stinfo.slot_sels)
        )
        return SmtSet(elem_type=typ.of, entries=entries)

    def _unique_entry_flags(self, smt_set: SmtSet) -> list[tuple[str, str]]:
        """Return (is_first_occurrence_bool, val_smt) for every slot in a set."""
        flags: list[tuple[str, str]] = []
        for i, (ci, vi) in enumerate(smt_set.entries):
            if i == 0:
                flags.append((ci, vi))
            else:
                prior = [
                    f"(and {cj} {self._eq_terms(vj, vi, smt_set.elem_type)})"
                    for cj, vj in smt_set.entries[:i]
                ]
                flags.append((f"(and {ci} (not {_smt_or(prior)}))", vi))
        return flags

    def _eq_terms(self, a: SmtValue, b: SmtValue, typ: TypeDef) -> str:
        if isinstance(typ, SetType):
            sa = self.as_smt_set(a, typ)
            sb = self.as_smt_set(b, typ)
            return f"(and {self._set_subset(sa, sb)} {self._set_subset(sb, sa)})"
        if isinstance(typ, SeqType):
            if isinstance(a, str) and isinstance(b, str):
                return f"(= {a} {b})"
            qa = self.as_smt_seq(a, typ)
            qb = self.as_smt_seq(b, typ)
            return self._seq_equal(qa, qb)
        assert isinstance(a, str) and isinstance(b, str)
        return f"(= {a} {b})"

    def _set_contains(self, s: SmtSet, elem: str) -> str:
        if not s.entries:
            return "false"
        return _smt_or(
            [f"(and {ci} {self._eq_terms(vi, elem, s.elem_type)})" for ci, vi in s.entries]
        )

    def _set_subset(self, a: SmtSet, b: SmtSet) -> str:
        if not a.entries:
            return "true"
        return _smt_and([f"(=> {ci} {self._set_contains(b, vi)})" for ci, vi in a.entries])

    def _seq_equal(self, a: SmtSeq, b: SmtSeq) -> str:
        len_a = _smt_sum([f"(ite {c} 1 0)" for c, _ in a.entries])
        len_b = _smt_sum([f"(ite {c} 1 0)" for c, _ in b.entries])
        conds = [f"(= {len_a} {len_b})"]
        max_n = max(len(a.entries), len(b.entries))
        for i in range(max_n):
            ca, va = (
                a.entries[i]
                if i < len(a.entries)
                else ("false", self.canonical_default(a.elem_type))
            )
            cb, vb = (
                b.entries[i]
                if i < len(b.entries)
                else ("false", self.canonical_default(b.elem_type))
            )
            conds.append(f"(= {ca} {cb})")
            conds.append(f"(=> (and {ca} {cb}) {self._eq_terms(va, vb, a.elem_type)})")
        return _smt_and(conds)

    # -----------------------------------------------------------------------
    # AST lowering
    # -----------------------------------------------------------------------

    def lower(self, ast: dict[str, Any], env: dict[str, tuple[SmtValue, TypeDef]]) -> SmtValue:
        op = ast["op"]
        typ = _ast_type_to_typedef(ast["type"])

        if op == "const":
            val = ast["value"]
            if isinstance(typ, BoolType):
                return "true" if val else "false"
            if isinstance(typ, IntType):
                return smt_int(int(val))
            if isinstance(typ, EnumType):
                return self._register_enum(typ).ctors[val]
            if isinstance(typ, OptionalType) and val is None:
                return self._register_optional(typ).none_ctor
            raise SmtLoweringError("unsupported_const", f"unsupported const {val!r}")

        if op == "var":
            return env[ast["name"]][0]

        if op == "field":
            target_t = _ast_type_to_typedef(ast["target"]["type"])
            assert isinstance(target_t, RecordType)
            target_val = self.lower(ast["target"], env)
            assert isinstance(target_val, str)
            rinfo = self._register_record(target_t)
            for fname, sel, _ in rinfo.field_sels:
                if fname == ast["field"]:
                    return f"({sel} {target_val})"
            raise SmtLoweringError("unknown_field", f"missing field {ast['field']!r}")

        if op == "record":
            assert isinstance(typ, RecordType)
            rinfo = self._register_record(typ)
            args: list[str] = []
            for fname, _, ftype in rinfo.field_sels:
                fv = self.lower(ast["fields"][fname], env)
                args.append(self._materialize(fv, ftype))
            return f"({rinfo.ctor} {' '.join(args)})"

        if op == "seq_lit":
            assert isinstance(typ, SeqType)
            entries: list[tuple[str, str]] = []
            for item_ast in ast["items"]:
                item_t = _ast_type_to_typedef(item_ast["type"])
                iv = self.lower(item_ast, env)
                entries.append(("true", self._materialize(iv, item_t)))
            return SmtSeq(elem_type=typ.of, entries=tuple(entries))

        if op == "set_lit":
            assert isinstance(typ, SetType)
            entries_set: list[tuple[str, str]] = []
            for item_ast in ast["items"]:
                item_t = _ast_type_to_typedef(item_ast["type"])
                iv = self.lower(item_ast, env)
                entries_set.append(("true", self._materialize(iv, item_t)))
            return SmtSet(elem_type=typ.of, entries=tuple(entries_set))

        if op == "if":
            cond_v = self.lower(ast["cond"], env)
            assert isinstance(cond_v, str)
            then_v = self.lower(ast["then"], env)
            else_v = self.lower(ast["else"], env)
            if isinstance(typ, SetType):
                st = self.as_smt_set(then_v, typ)
                se = self.as_smt_set(else_v, typ)
                merged = [(f"(and {cond_v} {c})", v) for c, v in st.entries] + [
                    (f"(and (not {cond_v}) {c})", v) for c, v in se.entries
                ]
                return SmtSet(elem_type=typ.of, entries=tuple(merged))
            if isinstance(typ, SeqType):
                qt = self.as_smt_seq(then_v, typ)
                qe = self.as_smt_seq(else_v, typ)
                max_n = max(len(qt.entries), len(qe.entries))
                default_v = self.canonical_default(typ.of)
                merged_q: list[tuple[str, str]] = []
                for i in range(max_n):
                    ct, vt = qt.entries[i] if i < len(qt.entries) else ("false", default_v)
                    ce, ve = qe.entries[i] if i < len(qe.entries) else ("false", default_v)
                    merged_q.append((f"(ite {cond_v} {ct} {ce})", f"(ite {cond_v} {vt} {ve})"))
                return SmtSeq(elem_type=typ.of, entries=tuple(merged_q))
            assert isinstance(then_v, str) and isinstance(else_v, str)
            return f"(ite {cond_v} {then_v} {else_v})"

        if op == "let":
            val_t = _ast_type_to_typedef(ast["value"]["type"])
            val_v = self.lower(ast["value"], env)
            inner = dict(env)
            inner[ast["name"]] = (val_v, val_t)
            return self.lower(ast["body"], inner)

        if op == "quant":
            return self._lower_quant(ast, env)

        if op == "call":
            return self._lower_call(ast, typ, env)

        raise SmtLoweringError("unsupported_op", f"unsupported AST op {op!r}")

    def _materialize(self, val: SmtValue, typ: TypeDef) -> str:
        if isinstance(val, str):
            return val
        if isinstance(val, SmtSeq):
            assert isinstance(typ, SeqType)
            sinfo = self._register_seq(typ)
            default_v = self.canonical_default(typ.of)
            length = _smt_sum([f"(ite {c} 1 0)" for c, _ in val.entries])
            slots = [
                val.entries[i][1] if i < len(val.entries) else default_v for i in range(typ.max_len)
            ]
            # Pad slots where condition is false.
            padded = [
                f"(ite {val.entries[i][0]} {val.entries[i][1]} {default_v})"
                if i < len(val.entries)
                else default_v
                for i in range(typ.max_len)
            ]
            _ = slots
            return f"({sinfo.ctor} {length} {' '.join(padded)})"
        raise SmtLoweringError(
            "unsupported_expr", "cannot materialize complex set expression as a datatype term"
        )

    def _lower_quant(self, ast: dict[str, Any], env: dict[str, tuple[SmtValue, TypeDef]]) -> str:
        quant = ast["quant"]
        binder = ast["binder"]
        dom = ast["domain"]
        body_ast = ast["body"]

        if dom["kind"] == "range":
            start_v = self.lower(dom["start"], env)
            end_v = self.lower(dom["end"], env)
            assert isinstance(start_v, str) and isinstance(end_v, str)
            s_const = _try_parse_smt_int(start_v)
            e_const = _try_parse_smt_int(end_v)
            if s_const is not None and e_const is not None:
                if e_const - s_const > MAX_RANGE_UNROLL:
                    raise SmtLoweringError("bounds_truncated", "range exceeds static unroll cap")
                items: list[tuple[str, str]] = [
                    ("true", smt_int(k)) for k in range(s_const, e_const)
                ]
                return self._fold_entries(quant, binder, IntType(), items, body_ast, env)
            # Symbolic bounded range via SMT quantifier for forall/exists.
            if quant in {"forall", "exists"}:
                inner = dict(env)
                inner[binder] = (binder, IntType())
                body_s = self.lower(body_ast, inner)
                assert isinstance(body_s, str)
                guard = f"(and (<= {start_v} {binder}) (< {binder} {end_v}))"
                if quant == "forall":
                    return f"(forall (({binder} Int)) (=> {guard} {body_s}))"
                return f"(exists (({binder} Int)) (and {guard} {body_s}))"
            raise SmtLoweringError(
                "bounds_truncated",
                f"non-constant range in {quant} is not supported without constant bounds",
            )

        dom_t = _ast_type_to_typedef(dom["expr"]["type"])
        dom_v = self.lower(dom["expr"], env)
        if isinstance(dom_t, SetType):
            sset = self.as_smt_set(dom_v, dom_t)
            uniq = self._unique_entry_flags(sset)
            return self._fold_entries(quant, binder, dom_t.of, uniq, body_ast, env)
        if isinstance(dom_t, SeqType):
            sseq = self.as_smt_seq(dom_v, dom_t)
            return self._fold_entries(quant, binder, dom_t.of, list(sseq.entries), body_ast, env)
        raise SmtLoweringError(
            "unsupported_domain", f"unsupported quantifier domain {type(dom_t).__name__}"
        )

    def _fold_entries(
        self,
        quant: str,
        binder: str,
        elem_type: TypeDef,
        entries: list[tuple[str, str]],
        body_ast: dict[str, Any],
        env: dict[str, tuple[SmtValue, TypeDef]],
    ) -> str:
        if not entries:
            return "true" if quant == "forall" else ("false" if quant == "exists" else "0")
        parts: list[str] = []
        for cond, val in entries:
            inner = dict(env)
            inner[binder] = (val, elem_type)
            bv = self.lower(body_ast, inner)
            assert isinstance(bv, str)
            if quant == "forall":
                parts.append(f"(=> {cond} {bv})")
            elif quant == "exists":
                parts.append(f"(and {cond} {bv})")
            elif quant == "sum":
                parts.append(f"(ite {cond} {bv} 0)")
            elif quant == "count":
                parts.append(f"(ite (and {cond} {bv}) 1 0)")
            else:
                raise SmtLoweringError("unsupported_quant", f"unknown quantifier {quant!r}")
        if quant == "forall":
            return _smt_and(parts)
        if quant == "exists":
            return _smt_or(parts)
        return _smt_sum(parts)

    def _lower_call(
        self,
        ast: dict[str, Any],
        ret_type: TypeDef,
        env: dict[str, tuple[SmtValue, TypeDef]],
    ) -> SmtValue:
        name = ast["name"]
        args = ast["args"]

        if name == "not":
            return f"(not {self._ls(args[0], env)})"
        if name == "and":
            return f"(and {self._ls(args[0], env)} {self._ls(args[1], env)})"
        if name == "or":
            return f"(or {self._ls(args[0], env)} {self._ls(args[1], env)})"
        if name == "implies":
            return f"(=> {self._ls(args[0], env)} {self._ls(args[1], env)})"
        if name == "iff":
            return f"(= {self._ls(args[0], env)} {self._ls(args[1], env)})"
        if name == "neg":
            return f"(- {self._ls(args[0], env)})"
        if name in {"+", "-", "*", "<", "<=", ">", ">="}:
            return f"({name} {self._ls(args[0], env)} {self._ls(args[1], env)})"
        if name in {"==", "!="}:
            lhs_t = _ast_type_to_typedef(args[0]["type"])
            lhs = self.lower(args[0], env)
            rhs = self.lower(args[1], env)
            eq = self._eq_terms(lhs, rhs, lhs_t)
            return eq if name == "==" else f"(not {eq})"
        if name == "div":
            return f"(div {self._ls(args[0], env)} {self._ls(args[1], env)})"
        if name == "mod":
            return f"(mod {self._ls(args[0], env)} {self._ls(args[1], env)})"
        if name == "div_or":
            a, b, fb = self._ls(args[0], env), self._ls(args[1], env), self._ls(args[2], env)
            return f"(ite (= {b} 0) {fb} (div {a} {b}))"
        if name == "mod_or":
            a, b, fb = self._ls(args[0], env), self._ls(args[1], env), self._ls(args[2], env)
            return f"(ite (= {b} 0) {fb} (mod {a} {b}))"
        if name == "min":
            a, b = self._ls(args[0], env), self._ls(args[1], env)
            return f"(ite (<= {a} {b}) {a} {b})"
        if name == "max":
            a, b = self._ls(args[0], env), self._ls(args[1], env)
            return f"(ite (>= {a} {b}) {a} {b})"
        if name == "abs":
            a = self._ls(args[0], env)
            return f"(ite (< {a} 0) (- {a}) {a})"

        if name == "some":
            assert isinstance(ret_type, OptionalType)
            oinfo = self._register_optional(ret_type)
            return f"({oinfo.some_ctor} {self._ls(args[0], env)})"
        if name == "is_none":
            at = _ast_type_to_typedef(args[0]["type"])
            assert isinstance(at, OptionalType)
            oinfo = self._register_optional(at)
            return f"((_ is {oinfo.none_ctor}) {self._ls(args[0], env)})"
        if name == "is_some":
            at = _ast_type_to_typedef(args[0]["type"])
            assert isinstance(at, OptionalType)
            oinfo = self._register_optional(at)
            return f"((_ is {oinfo.some_ctor}) {self._ls(args[0], env)})"
        if name == "coalesce":
            at = _ast_type_to_typedef(args[0]["type"])
            assert isinstance(at, OptionalType)
            oinfo = self._register_optional(at)
            ov = self._ls(args[0], env)
            dv = self._ls(args[1], env)
            return f"(ite ((_ is {oinfo.none_ctor}) {ov}) {dv} ({oinfo.val_sel} {ov}))"

        if name == "len":
            at = _ast_type_to_typedef(args[0]["type"])
            av = self.lower(args[0], env)
            if isinstance(at, SeqType):
                if isinstance(av, str):
                    return f"({self._register_seq(at).len_sel} {av})"
                assert isinstance(av, SmtSeq)
                return _smt_sum([f"(ite {c} 1 0)" for c, _ in av.entries])
            assert isinstance(at, SetType)
            sset = self.as_smt_set(av, at)
            uniq = self._unique_entry_flags(sset)
            return _smt_sum([f"(ite {c} 1 0)" for c, _ in uniq])

        if name == "get":
            at = _ast_type_to_typedef(args[0]["type"])
            assert isinstance(at, SeqType)
            q = self.as_smt_seq(self.lower(args[0], env), at)
            idx_t = self._ls(args[1], env)
            expr = self._ls(args[2], env)
            for i in range(len(q.entries) - 1, -1, -1):
                ci, vi = q.entries[i]
                expr = f"(ite (and {ci} (= {idx_t} {i})) {vi} {expr})"
            return expr

        if name == "contains":
            at = _ast_type_to_typedef(args[0]["type"])
            av = self.lower(args[0], env)
            elem = self._ls(args[1], env)
            if isinstance(at, SetType):
                return self._set_contains(self.as_smt_set(av, at), elem)
            assert isinstance(at, SeqType)
            q = self.as_smt_seq(av, at)
            if not q.entries:
                return "false"
            return _smt_or(
                [f"(and {ci} {self._eq_terms(vi, elem, q.elem_type)})" for ci, vi in q.entries]
            )

        if name == "distinct":
            at = _ast_type_to_typedef(args[0]["type"])
            assert isinstance(at, SeqType)
            q = self.as_smt_seq(self.lower(args[0], env), at)
            pairs: list[str] = []
            for i in range(len(q.entries)):
                ci, vi = q.entries[i]
                for j in range(i + 1, len(q.entries)):
                    cj, vj = q.entries[j]
                    pairs.append(
                        f"(=> (and {ci} {cj}) (not {self._eq_terms(vi, vj, q.elem_type)}))"
                    )
            return _smt_and(pairs) if pairs else "true"

        if name == "to_set":
            at = _ast_type_to_typedef(args[0]["type"])
            assert isinstance(at, SeqType)
            q = self.as_smt_seq(self.lower(args[0], env), at)
            return SmtSet(elem_type=q.elem_type, entries=q.entries)

        if name == "subset":
            lt = _ast_type_to_typedef(args[0]["type"])
            rt = _ast_type_to_typedef(args[1]["type"])
            assert isinstance(lt, SetType) and isinstance(rt, SetType)
            return self._set_subset(
                self.as_smt_set(self.lower(args[0], env), lt),
                self.as_smt_set(self.lower(args[1], env), rt),
            )

        if name == "union":
            lt = _ast_type_to_typedef(args[0]["type"])
            rt = _ast_type_to_typedef(args[1]["type"])
            assert isinstance(lt, SetType) and isinstance(rt, SetType)
            sa = self.as_smt_set(self.lower(args[0], env), lt)
            sb = self.as_smt_set(self.lower(args[1], env), rt)
            return SmtSet(elem_type=sa.elem_type, entries=sa.entries + sb.entries)

        if name == "inter":
            lt = _ast_type_to_typedef(args[0]["type"])
            rt = _ast_type_to_typedef(args[1]["type"])
            assert isinstance(lt, SetType) and isinstance(rt, SetType)
            sa = self.as_smt_set(self.lower(args[0], env), lt)
            sb = self.as_smt_set(self.lower(args[1], env), rt)
            entries_i = [(f"(and {ci} {self._set_contains(sb, vi)})", vi) for ci, vi in sa.entries]
            return SmtSet(elem_type=sa.elem_type, entries=tuple(entries_i))

        if name == "diff":
            lt = _ast_type_to_typedef(args[0]["type"])
            rt = _ast_type_to_typedef(args[1]["type"])
            assert isinstance(lt, SetType) and isinstance(rt, SetType)
            sa = self.as_smt_set(self.lower(args[0], env), lt)
            sb = self.as_smt_set(self.lower(args[1], env), rt)
            entries_d = [
                (f"(and {ci} (not {self._set_contains(sb, vi)}))", vi) for ci, vi in sa.entries
            ]
            return SmtSet(elem_type=sa.elem_type, entries=tuple(entries_d))

        raise SmtLoweringError("unsupported_call", f"unsupported function {name!r}")

    def _ls(self, ast: dict[str, Any], env: dict[str, tuple[SmtValue, TypeDef]]) -> str:
        val = self.lower(ast, env)
        if not isinstance(val, str):
            t = _ast_type_to_typedef(ast["type"])
            return self._materialize(val, t)
        return val

    # -----------------------------------------------------------------------
    # Z3 model decoding -> JSON matching `underspec.witness/v1`
    # -----------------------------------------------------------------------

    def decode_z3_expr(self, z3_model: Any, term_smt: str, typ: TypeDef) -> Any:
        """Evaluate an SMT-LIB 2 term in a Z3 model and decode into JSON."""
        import z3

        expr = self._parse_z3_term(term_smt)
        val = z3_model.eval(expr, model_completion=True)
        return self._decode_z3_value(val, typ, z3)

    def _parse_z3_term(self, term_smt: str) -> Any:
        import z3

        script = "\n".join(self.declarations) + f"\n(assert (= {term_smt} {term_smt}))"
        solver = z3.Solver()
        solver.from_string(script)
        # Extract the LHS of (= t t) from the parsed assertion.
        assertions = solver.assertions()
        return assertions[0].arg(0)

    def decode_z3_var(
        self, z3_model: Any, var_name: str, var_map: dict[str, TypeDef], nominal_id: str
    ) -> dict[str, Any]:
        """Decode a declared root variable record (e.g., `x`, `b1`, `b2`) into a JSON dict."""
        import z3

        rec_type = RecordType(tuple(sorted(var_map.items())), nominal_id=nominal_id)
        rinfo = self._register_record(rec_type)
        # Locate the matching top-level constant declaration in the Z3 model.
        target_decl = None
        for d in z3_model.decls():
            if d.name() == var_name:
                target_decl = d
                break
        if target_decl is None:
            return {
                fname: self._decode_default_json(ftype) for fname, ftype in sorted(var_map.items())
            }
        rec_val = z3_model.eval(target_decl(), model_completion=True)
        out: dict[str, Any] = {}
        for idx, (fname, _, ftype) in enumerate(rinfo.field_sels):
            field_val = z3_model.eval(rec_val.arg(idx), model_completion=True)
            out[fname] = self._decode_z3_value(field_val, ftype, z3)
        return out

    def _decode_default_json(self, typ: TypeDef) -> Any:
        if isinstance(typ, BoolType):
            return False
        if isinstance(typ, IntType):
            if typ.values is not None:
                return typ.values[0]
            return typ.min_val if typ.min_val is not None else 0
        if isinstance(typ, EnumType):
            return typ.values[0]
        if isinstance(typ, OptionalType):
            return None
        if isinstance(typ, RecordType):
            return {k: self._decode_default_json(v) for k, v in typ.fields}
        if isinstance(typ, (SeqType, SetType)):
            return []
        return None

    def _decode_z3_value(self, val: Any, typ: TypeDef, z3: Any) -> Any:
        if isinstance(typ, BoolType):
            return bool(z3.is_true(val))
        if isinstance(typ, IntType):
            return int(val.as_long())
        if isinstance(typ, EnumType):
            info = self._register_enum(typ)
            ctor_name = val.decl().name()
            for lit, cname in info.ctors.items():
                if cname == ctor_name:
                    return lit
            raise ValueError(f"unknown enum constructor {ctor_name!r} for {typ.nominal_id}")
        if isinstance(typ, OptionalType):
            oinfo = self._register_optional(typ)
            if val.decl().name() == oinfo.none_ctor:
                return None
            inner = self._decode_z3_value(val.arg(0), typ.of, z3)
            if isinstance(typ.of, OptionalType):
                return {"$some": inner}
            return inner
        if isinstance(typ, RecordType):
            rinfo = self._register_record(typ)
            out: dict[str, Any] = {}
            for idx, (fname, _, ftype) in enumerate(rinfo.field_sels):
                out[fname] = self._decode_z3_value(val.arg(idx), ftype, z3)
            return out
        if isinstance(typ, SeqType):
            length = int(val.arg(0).as_long())
            return [self._decode_z3_value(val.arg(i + 1), typ.of, z3) for i in range(length)]
        if isinstance(typ, SetType):
            length = int(val.arg(0).as_long())
            return [self._decode_z3_value(val.arg(i + 1), typ.of, z3) for i in range(length)]
        raise ValueError(f"cannot decode type {type(typ).__name__}")

    def build_script(
        self,
        *,
        const_decls: list[tuple[str, str]],
        assertions: list[str],
        check_sat: bool = True,
    ) -> str:
        lines: list[str] = list(self.declarations)
        for cname, csort in const_decls:
            lines.append(f"(declare-const {cname} {csort})")
        for a in assertions:
            lines.append(f"(assert {a})")
        if check_sat:
            lines.append("(check-sat)")
        return "\n".join(lines) + "\n"

    def smt_eq_json_literal(self, val: Any, typ: TypeDef) -> str:
        """Render a concrete JSON value as an exact SMT-LIB 2 literal of `typ`."""
        if isinstance(typ, BoolType):
            return "true" if val else "false"
        if isinstance(typ, IntType):
            return smt_int(int(val))
        if isinstance(typ, EnumType):
            return self._register_enum(typ).ctors[val]
        if isinstance(typ, OptionalType):
            oinfo = self._register_optional(typ)
            if val is None:
                return oinfo.none_ctor
            if isinstance(typ.of, OptionalType):
                return f"({oinfo.some_ctor} {self.smt_eq_json_literal(val['$some'], typ.of)})"
            return f"({oinfo.some_ctor} {self.smt_eq_json_literal(val, typ.of)})"
        if isinstance(typ, RecordType):
            rinfo = self._register_record(typ)
            args = [
                self.smt_eq_json_literal(val[fname], ftype) for fname, _, ftype in rinfo.field_sels
            ]
            return f"({rinfo.ctor} {' '.join(args)})"
        if isinstance(typ, SeqType):
            sinfo = self._register_seq(typ)
            default_v = self.canonical_default(typ.of)
            items = [self.smt_eq_json_literal(v, typ.of) for v in val]
            items.extend([default_v] * (typ.max_len - len(items)))
            return f"({sinfo.ctor} {len(val)} {' '.join(items)})"
        if isinstance(typ, SetType):
            stinfo = self._register_set(typ)
            default_v = self.canonical_default(typ.of)
            # Sort deterministically using model-defined canonical ordering by python rank key.
            sorted_vals = sorted(val, key=lambda item: _canonical_py_key(item, typ.of))
            items = [self.smt_eq_json_literal(v, typ.of) for v in sorted_vals]
            items.extend([default_v] * (typ.max_len - len(items)))
            return f"({stinfo.ctor} {len(sorted_vals)} {' '.join(items)})"
        raise SmtLoweringError(
            "unsupported_type", f"cannot render literal for {type(typ).__name__}"
        )


def _canonical_py_key(val: Any, typ: TypeDef) -> Any:
    if isinstance(typ, BoolType):
        return int(bool(val))
    if isinstance(typ, IntType):
        return int(val)
    if isinstance(typ, EnumType):
        return typ.values.index(val)
    if isinstance(typ, OptionalType):
        if val is None:
            return (0,)
        inner = val["$some"] if isinstance(typ.of, OptionalType) else val
        return (1, _canonical_py_key(inner, typ.of))
    if isinstance(typ, RecordType):
        return tuple(_canonical_py_key(val[k], ft) for k, ft in typ.fields)
    if isinstance(typ, SeqType):
        return (len(val), tuple(_canonical_py_key(v, typ.of) for v in val))
    if isinstance(typ, SetType):
        return (len(val), tuple(sorted(_canonical_py_key(v, typ.of) for v in val)))
    return val


def _ast_type_to_typedef(raw: dict[str, Any]) -> TypeDef:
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
        return OptionalType(_ast_type_to_typedef(raw["of"]))
    if kind == "record":
        fields = tuple(sorted((k, _ast_type_to_typedef(v)) for k, v in raw["fields"].items()))
        return RecordType(fields, nominal_id=raw.get("nominal_id"))
    if kind == "set":
        return SetType(_ast_type_to_typedef(raw["of"]), raw["max_len"])
    if kind == "seq":
        return SeqType(_ast_type_to_typedef(raw["of"]), raw["max_len"])
    raise SmtLoweringError("unsupported_type", f"unknown AST type {kind!r}")


def _smt_and(parts: list[str]) -> str:
    if not parts:
        return "true"
    if len(parts) == 1:
        return parts[0]
    return f"(and {' '.join(parts)})"


def _smt_or(parts: list[str]) -> str:
    if not parts:
        return "false"
    if len(parts) == 1:
        return parts[0]
    return f"(or {' '.join(parts)})"


def _smt_sum(parts: list[str]) -> str:
    if not parts:
        return "0"
    if len(parts) == 1:
        return parts[0]
    return f"(+ {' '.join(parts)})"


def _try_parse_smt_int(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s.startswith("(- ") and s.endswith(")"):
        inner = s[3:-1].strip()
        if inner.isdigit():
            return -int(inner)
    return None
