"""Pure-expression BNF parser, static typechecker, and canonical typed JSON AST."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from underspec.errors import Diagnostic
from underspec.typesys import (
    BOOL_TYPE,
    EXPR_INT_TYPE,
    BoolType,
    EnumType,
    IntType,
    OptionalType,
    RecordType,
    SeqType,
    SetType,
    TypeDef,
    join_collection_types,
    types_compatible,
)

# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

_KEYWORDS = frozenset(
    {
        "let",
        "in",
        "if",
        "then",
        "else",
        "forall",
        "exists",
        "sum",
        "count",
        "iff",
        "implies",
        "or",
        "and",
        "not",
        "true",
        "false",
        "none",
    }
)

_TWO_CHAR_OPS = frozenset({"==", "!=", "<=", ">="})
_ONE_CHAR_OPS = frozenset(
    {"<", ">", "+", "-", "*", "=", ":", ",", ".", "(", ")", "[", "]", "{", "}"}
)


@dataclass(frozen=True, slots=True)
class Token:
    kind: str  # INT, STRING, IDENT, KW, OP, EOF
    value: str
    pos: int


class ExprError(Exception):
    def __init__(self, code: str, message: str, pos: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.pos = pos


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if ch.isspace():
            i += 1
            continue
        if ch.isdigit():
            start = i
            while i < n and source[i].isdigit():
                i += 1
            tokens.append(Token("INT", source[start:i], start))
            continue
        if ch == '"':
            start = i
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    i += 1
                    if i >= n:
                        raise ExprError("parse_error", "unterminated escape in string", start)
                    esc = source[i]
                    escape_map = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r"}
                    if esc not in escape_map:
                        raise ExprError("parse_error", f"invalid string escape '\\{esc}'", i)
                    buf.append(escape_map[esc])
                    i += 1
                elif c == '"':
                    i += 1
                    closed = True
                    break
                else:
                    buf.append(c)
                    i += 1
            if not closed:
                raise ExprError("parse_error", "unterminated string literal", start)
            tokens.append(Token("STRING", "".join(buf), start))
            continue
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (source[i].isalnum() or source[i] == "_"):
                i += 1
            word = source[start:i]
            kind = "KW" if word in _KEYWORDS else "IDENT"
            tokens.append(Token(kind, word, start))
            continue
        two = source[i : i + 2]
        if two in _TWO_CHAR_OPS:
            tokens.append(Token("OP", two, i))
            i += 2
            continue
        if ch in _ONE_CHAR_OPS:
            tokens.append(Token("OP", ch, i))
            i += 1
            continue
        raise ExprError("parse_error", f"unexpected character {ch!r}", i)
    tokens.append(Token("EOF", "", n))
    return tokens


# ---------------------------------------------------------------------------
# Untyped syntax tree
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SInt:
    value: int
    pos: int


@dataclass(frozen=True, slots=True)
class SBool:
    value: bool
    pos: int


@dataclass(frozen=True, slots=True)
class SNone:
    pos: int


@dataclass(frozen=True, slots=True)
class SString:
    value: str
    pos: int


@dataclass(frozen=True, slots=True)
class SVar:
    name: str
    pos: int


@dataclass(frozen=True, slots=True)
class SField:
    target: SExpr
    field: str
    pos: int


@dataclass(frozen=True, slots=True)
class SUnary:
    op: str  # "not" | "-"
    operand: SExpr
    pos: int


@dataclass(frozen=True, slots=True)
class SBinary:
    op: str
    left: SExpr
    right: SExpr
    pos: int


@dataclass(frozen=True, slots=True)
class SCall:
    name: str
    args: tuple[SExpr, ...]
    pos: int


@dataclass(frozen=True, slots=True)
class SIf:
    cond: SExpr
    then_branch: SExpr
    else_branch: SExpr
    pos: int


@dataclass(frozen=True, slots=True)
class SLet:
    name: str
    value: SExpr
    body: SExpr
    pos: int


@dataclass(frozen=True, slots=True)
class SRangeDomain:
    start: SExpr
    end: SExpr
    pos: int


@dataclass(frozen=True, slots=True)
class SQuant:
    quant: str  # "forall" | "exists" | "sum" | "count"
    binder: str
    domain: SRangeDomain | SExpr
    body: SExpr
    pos: int


@dataclass(frozen=True, slots=True)
class STuple:
    items: tuple[SExpr, ...]
    pos: int


@dataclass(frozen=True, slots=True)
class SSeqLit:
    items: tuple[SExpr, ...]
    pos: int


@dataclass(frozen=True, slots=True)
class SSetLit:
    items: tuple[SExpr, ...]
    pos: int


SExpr = (
    SInt
    | SBool
    | SNone
    | SString
    | SVar
    | SField
    | SUnary
    | SBinary
    | SCall
    | SIf
    | SLet
    | SQuant
    | STuple
    | SSeqLit
    | SSetLit
)


# ---------------------------------------------------------------------------
# Recursive-descent parser matching docs/architecture.md BNF
# ---------------------------------------------------------------------------


class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.idx = 0

    def peek(self, offset: int = 0) -> Token:
        pos = self.idx + offset
        if pos >= len(self.tokens):
            return self.tokens[-1]
        return self.tokens[pos]

    def advance(self) -> Token:
        tok = self.tokens[self.idx]
        self.idx += 1
        return tok

    def match_kw(self, kw: str) -> Token | None:
        tok = self.peek()
        if tok.kind == "KW" and tok.value == kw:
            return self.advance()
        return None

    def match_op(self, op: str) -> Token | None:
        tok = self.peek()
        if tok.kind == "OP" and tok.value == op:
            return self.advance()
        return None

    def expect_kw(self, kw: str) -> Token:
        tok = self.match_kw(kw)
        if tok is None:
            cur = self.peek()
            raise ExprError("parse_error", f"expected keyword {kw!r}, got {cur.value!r}", cur.pos)
        return tok

    def expect_op(self, op: str) -> Token:
        tok = self.match_op(op)
        if tok is None:
            cur = self.peek()
            raise ExprError("parse_error", f"expected {op!r}, got {cur.value!r}", cur.pos)
        return tok

    def expect_ident(self) -> Token:
        tok = self.peek()
        if tok.kind == "IDENT":
            return self.advance()
        raise ExprError("parse_error", f"expected identifier, got {tok.value!r}", tok.pos)

    def parse(self) -> SExpr:
        node = self.parse_expr()
        if self.peek().kind != "EOF":
            tok = self.peek()
            raise ExprError("parse_error", f"unexpected token {tok.value!r}", tok.pos)
        return node

    def parse_expr(self) -> SExpr:
        tok = self.peek()
        if tok.kind == "KW" and tok.value == "let":
            return self.parse_let()
        if tok.kind == "KW" and tok.value == "if":
            return self.parse_if()
        if tok.kind == "KW" and tok.value in {"forall", "exists", "sum", "count"}:
            return self.parse_quant()
        return self.parse_iff()

    def parse_let(self) -> SLet:
        start = self.expect_kw("let")
        name = self.expect_ident()
        self.expect_op("=")
        value = self.parse_expr()
        self.expect_kw("in")
        body = self.parse_expr()
        return SLet(name.value, value, body, start.pos)

    def parse_if(self) -> SIf:
        start = self.expect_kw("if")
        cond = self.parse_expr()
        self.expect_kw("then")
        then_b = self.parse_expr()
        self.expect_kw("else")
        else_b = self.parse_expr()
        return SIf(cond, then_b, else_b, start.pos)

    def parse_quant(self) -> SQuant:
        qtok = self.advance()
        binder = self.expect_ident()
        self.expect_kw("in")
        domain = self.parse_domain()
        self.expect_op(":")
        body = self.parse_expr()
        return SQuant(qtok.value, binder.value, domain, body, qtok.pos)

    def parse_domain(self) -> SRangeDomain | SExpr:
        if (
            self.peek().kind == "IDENT"
            and self.peek().value == "range"
            and self.peek(1).kind == "OP"
            and self.peek(1).value == "("
        ):
            rtok = self.advance()
            self.expect_op("(")
            start_expr = self.parse_expr()
            self.expect_op(",")
            end_expr = self.parse_expr()
            self.expect_op(")")
            return SRangeDomain(start_expr, end_expr, rtok.pos)
        return self.parse_expr()

    def parse_iff(self) -> SExpr:
        left = self.parse_impl()
        while self.match_kw("iff") is not None:
            right = self.parse_impl()
            left = SBinary("iff", left, right, left.pos)
        return left

    def parse_impl(self) -> SExpr:
        left = self.parse_or()
        if self.match_kw("implies") is not None:
            right = self.parse_impl()  # right-associative
            return SBinary("implies", left, right, left.pos)
        return left

    def parse_or(self) -> SExpr:
        left = self.parse_and()
        while self.match_kw("or") is not None:
            right = self.parse_and()
            left = SBinary("or", left, right, left.pos)
        return left

    def parse_and(self) -> SExpr:
        left = self.parse_not()
        while self.match_kw("and") is not None:
            right = self.parse_not()
            left = SBinary("and", left, right, left.pos)
        return left

    def parse_not(self) -> SExpr:
        if (tok := self.match_kw("not")) is not None:
            return SUnary("not", self.parse_not(), tok.pos)
        return self.parse_cmp()

    def parse_cmp(self) -> SExpr:
        left = self.parse_add()
        tok = self.peek()
        if tok.kind == "OP" and tok.value in {"==", "!=", "<", "<=", ">", ">="}:
            self.advance()
            right = self.parse_add()
            return SBinary(tok.value, left, right, left.pos)
        return left

    def parse_add(self) -> SExpr:
        left = self.parse_mul()
        while self.peek().kind == "OP" and self.peek().value in {"+", "-"}:
            op = self.advance().value
            right = self.parse_mul()
            left = SBinary(op, left, right, left.pos)
        return left

    def parse_mul(self) -> SExpr:
        left = self.parse_unary()
        while self.peek().kind == "OP" and self.peek().value == "*":
            op = self.advance().value
            right = self.parse_unary()
            left = SBinary(op, left, right, left.pos)
        return left

    def parse_unary(self) -> SExpr:
        if (tok := self.match_op("-")) is not None:
            return SUnary("-", self.parse_unary(), tok.pos)
        return self.parse_postfix()

    def parse_postfix(self) -> SExpr:
        node = self.parse_primary()
        while self.match_op(".") is not None:
            field = self.expect_ident()
            node = SField(node, field.value, node.pos)
        return node

    def parse_primary(self) -> SExpr:
        tok = self.peek()
        if tok.kind == "INT":
            self.advance()
            return SInt(int(tok.value), tok.pos)
        if tok.kind == "KW" and tok.value in {"true", "false"}:
            self.advance()
            return SBool(tok.value == "true", tok.pos)
        if tok.kind == "KW" and tok.value == "none":
            self.advance()
            return SNone(tok.pos)
        if tok.kind == "STRING":
            self.advance()
            return SString(tok.value, tok.pos)
        if tok.kind == "IDENT":
            self.advance()
            if self.match_op("(") is not None:
                args: list[SExpr] = []
                if self.peek().kind != "OP" or self.peek().value != ")":
                    args.append(self.parse_expr())
                    while self.match_op(",") is not None:
                        args.append(self.parse_expr())
                self.expect_op(")")
                return SCall(tok.value, tuple(args), tok.pos)
            return SVar(tok.value, tok.pos)
        if self.match_op("(") is not None:
            first = self.parse_expr()
            if self.match_op(",") is not None:
                items = [first, self.parse_expr()]
                while self.match_op(",") is not None:
                    items.append(self.parse_expr())
                self.expect_op(")")
                return STuple(tuple(items), tok.pos)
            self.expect_op(")")
            return first
        if self.match_op("[") is not None:
            items_seq: list[SExpr] = []
            if self.peek().kind != "OP" or self.peek().value != "]":
                items_seq.append(self.parse_expr())
                while self.match_op(",") is not None:
                    items_seq.append(self.parse_expr())
            self.expect_op("]")
            return SSeqLit(tuple(items_seq), tok.pos)
        if self.match_op("{") is not None:
            items_set: list[SExpr] = []
            if self.peek().kind != "OP" or self.peek().value != "}":
                items_set.append(self.parse_expr())
                while self.match_op(",") is not None:
                    items_set.append(self.parse_expr())
            self.expect_op("}")
            return SSetLit(tuple(items_set), tok.pos)
        raise ExprError("parse_error", f"unexpected token {tok.value!r}", tok.pos)


# ---------------------------------------------------------------------------
# Static typechecker & canonical typed JSON AST emitter
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CheckedExpr:
    ast: dict[str, Any]
    type: TypeDef


class _TypeChecker:
    def __init__(
        self,
        inputs: dict[str, TypeDef],
        behavior: dict[str, TypeDef],
        *,
        allow_behavior: bool,
    ) -> None:
        self.x_record = RecordType(tuple(sorted(inputs.items())), nominal_id="root.x")
        self.b_record = RecordType(tuple(sorted(behavior.items())), nominal_id="root.b")
        self.allow_behavior = allow_behavior
        # Tracks integer literal values for let-bindings to allow constant range/div checks.
        self.const_ints: dict[str, int] = {}

    def check(
        self,
        node: SExpr,
        env: dict[str, TypeDef],
        expected: TypeDef | None = None,
    ) -> CheckedExpr:
        if isinstance(node, SInt):
            return CheckedExpr(
                {"op": "const", "type": EXPR_INT_TYPE.to_ast_dict(), "value": node.value},
                IntType(min_val=node.value, max_val=node.value),
            )

        if isinstance(node, SBool):
            return CheckedExpr(
                {"op": "const", "type": BOOL_TYPE.to_ast_dict(), "value": node.value},
                BOOL_TYPE,
            )

        if isinstance(node, SNone):
            if not isinstance(expected, OptionalType):
                raise ExprError(
                    "type_error",
                    "'none' requires an optional<T> expected type context",
                    node.pos,
                )
            return CheckedExpr(
                {"op": "const", "type": expected.to_ast_dict(), "value": None},
                expected,
            )

        if isinstance(node, SString):
            if not isinstance(expected, EnumType):
                raise ExprError(
                    "type_error",
                    f"string literal {node.value!r} is only valid in an enum-typed context",
                    node.pos,
                )
            if node.value not in expected.values:
                raise ExprError(
                    "type_error",
                    f"enum literal {node.value!r} is not a member of {expected.nominal_id}",
                    node.pos,
                )
            return CheckedExpr(
                {"op": "const", "type": expected.to_ast_dict(), "value": node.value},
                expected,
            )

        if isinstance(node, SVar):
            if node.name == "x":
                return CheckedExpr(
                    {"op": "var", "type": self.x_record.to_ast_dict(), "name": "x"},
                    self.x_record,
                )
            if node.name == "b":
                if not self.allow_behavior:
                    raise ExprError(
                        "scope_error",
                        "behavior variable 'b' is not allowed in this expression slot",
                        node.pos,
                    )
                return CheckedExpr(
                    {"op": "var", "type": self.b_record.to_ast_dict(), "name": "b"},
                    self.b_record,
                )
            if node.name in env:
                vtype = env[node.name]
                return CheckedExpr(
                    {"op": "var", "type": vtype.to_ast_dict(), "name": node.name},
                    vtype,
                )
            raise ExprError("unbound_symbol", f"unknown identifier {node.name!r}", node.pos)

        if isinstance(node, SField):
            target = self.check(node.target, env)
            if not isinstance(target.type, RecordType):
                raise ExprError(
                    "type_error",
                    f"cannot access field '.{node.field}' on non-record type",
                    node.pos,
                )
            fmap = target.type.field_map()
            if node.field not in fmap:
                raise ExprError(
                    "unknown_field",
                    f"record has no field {node.field!r}",
                    node.pos,
                )
            ftype = fmap[node.field]
            return CheckedExpr(
                {
                    "op": "field",
                    "type": ftype.to_ast_dict(),
                    "target": target.ast,
                    "field": node.field,
                },
                ftype,
            )

        if isinstance(node, SUnary):
            if node.op == "not":
                operand = self.check(node.operand, env, BOOL_TYPE)
                self._require_bool(operand.type, node.pos, "not")
                return CheckedExpr(
                    {
                        "op": "call",
                        "type": BOOL_TYPE.to_ast_dict(),
                        "name": "not",
                        "args": [operand.ast],
                    },
                    BOOL_TYPE,
                )
            if node.op == "-":
                operand = self.check(node.operand, env)
                if not isinstance(operand.type, IntType):
                    raise ExprError("type_error", "unary '-' expects integer operand", node.pos)
                if operand.type.is_finite:
                    lo = -operand.type.static_max  # type: ignore[operator]
                    hi = -operand.type.static_min  # type: ignore[operator]
                    rtype = IntType(min_val=lo, max_val=hi)
                else:
                    rtype = EXPR_INT_TYPE
                return CheckedExpr(
                    {
                        "op": "call",
                        "type": EXPR_INT_TYPE.to_ast_dict(),
                        "name": "neg",
                        "args": [operand.ast],
                    },
                    rtype,
                )

        if isinstance(node, SBinary):
            return self._check_binary(node, env)

        if isinstance(node, SCall):
            return self._check_call(node, env, expected)

        if isinstance(node, SIf):
            cond = self.check(node.cond, env, BOOL_TYPE)
            self._require_bool(cond.type, node.pos, "if condition")
            then_e, else_e, joined = self._check_pair_contextual(
                node.then_branch, node.else_branch, env, expected, node.pos, "if branches"
            )
            return CheckedExpr(
                {
                    "op": "if",
                    "type": self._ast_type(joined).to_ast_dict(),
                    "cond": cond.ast,
                    "then": then_e.ast,
                    "else": else_e.ast,
                },
                joined,
            )

        if isinstance(node, SLet):
            if node.name in {"x", "b"} or node.name in env:
                raise ExprError(
                    "shadowing_error",
                    f"binder {node.name!r} must not shadow x, b, or an enclosing binder",
                    node.pos,
                )
            value = self.check(node.value, env)
            new_env = dict(env)
            new_env[node.name] = value.type
            const_val = _eval_static_int(node.value, self.const_ints)
            prev_const = self.const_ints.get(node.name)
            if const_val is not None:
                self.const_ints[node.name] = const_val
            try:
                body = self.check(node.body, new_env, expected)
            finally:
                if const_val is not None:
                    if prev_const is None:
                        self.const_ints.pop(node.name, None)
                    else:
                        self.const_ints[node.name] = prev_const
            return CheckedExpr(
                {
                    "op": "let",
                    "type": self._ast_type(body.type).to_ast_dict(),
                    "name": node.name,
                    "value": value.ast,
                    "body": body.ast,
                },
                body.type,
            )

        if isinstance(node, SQuant):
            return self._check_quant(node, env)

        if isinstance(node, STuple):
            exp_fields: dict[str, TypeDef] | None = None
            if isinstance(expected, RecordType) and expected.nominal_id is None:
                exp_fields = expected.field_map()
            checked_fields: list[tuple[str, TypeDef]] = []
            ast_fields: dict[str, Any] = {}
            for idx, item in enumerate(node.items):
                fname = f"_{idx}"
                fexp = exp_fields.get(fname) if exp_fields is not None else None
                ce = self.check(item, env, fexp)
                checked_fields.append((fname, ce.type))
                ast_fields[fname] = ce.ast
            rec_type = RecordType(tuple(checked_fields), nominal_id=None)
            return CheckedExpr(
                {
                    "op": "record",
                    "type": self._ast_type(rec_type).to_ast_dict(),
                    "fields": ast_fields,
                },
                rec_type,
            )

        if isinstance(node, SSeqLit):
            elem_exp = expected.of if isinstance(expected, SeqType) else None
            items_checked = self._check_collection_items(node.items, env, elem_exp, node.pos, "seq")
            if items_checked:
                elem_type = items_checked[0].type
                for ic in items_checked[1:]:
                    j = join_collection_types(elem_type, ic.type)
                    if j is None:
                        raise ExprError(
                            "type_error", "seq literal elements have incompatible types", node.pos
                        )
                    elem_type = j
            elif elem_exp is not None:
                elem_type = elem_exp
            else:
                raise ExprError(
                    "type_error",
                    "empty seq literal requires an expected seq<T> context",
                    node.pos,
                )
            stype = SeqType(self._ast_type(elem_type), len(items_checked))
            return CheckedExpr(
                {
                    "op": "seq_lit",
                    "type": stype.to_ast_dict(),
                    "items": [ic.ast for ic in items_checked],
                },
                SeqType(elem_type, len(items_checked)),
            )

        if isinstance(node, SSetLit):
            elem_exp = expected.of if isinstance(expected, SetType) else None
            items_checked = self._check_collection_items(node.items, env, elem_exp, node.pos, "set")
            if items_checked:
                elem_type = items_checked[0].type
                for ic in items_checked[1:]:
                    j = join_collection_types(elem_type, ic.type)
                    if j is None:
                        raise ExprError(
                            "type_error", "set literal elements have incompatible types", node.pos
                        )
                    elem_type = j
            elif elem_exp is not None:
                elem_type = elem_exp
            else:
                raise ExprError(
                    "type_error",
                    "empty set literal requires an expected set<T> context",
                    node.pos,
                )
            stype_set = SetType(self._ast_type(elem_type), len(items_checked))
            return CheckedExpr(
                {
                    "op": "set_lit",
                    "type": stype_set.to_ast_dict(),
                    "items": [ic.ast for ic in items_checked],
                },
                SetType(elem_type, len(items_checked)),
            )

        raise ExprError("type_error", f"unsupported expression node {type(node).__name__}", 0)

    def _check_binary(self, node: SBinary, env: dict[str, TypeDef]) -> CheckedExpr:
        if node.op in {"iff", "implies", "or", "and"}:
            left = self.check(node.left, env, BOOL_TYPE)
            right = self.check(node.right, env, BOOL_TYPE)
            self._require_bool(left.type, node.pos, node.op)
            self._require_bool(right.type, node.pos, node.op)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": BOOL_TYPE.to_ast_dict(),
                    "name": node.op,
                    "args": [left.ast, right.ast],
                },
                BOOL_TYPE,
            )

        if node.op in {"==", "!="}:
            left, right, _ = self._check_pair_contextual(
                node.left, node.right, env, None, node.pos, node.op
            )
            return CheckedExpr(
                {
                    "op": "call",
                    "type": BOOL_TYPE.to_ast_dict(),
                    "name": node.op,
                    "args": [left.ast, right.ast],
                },
                BOOL_TYPE,
            )

        if node.op in {"<", "<=", ">", ">="}:
            left = self.check(node.left, env)
            right = self.check(node.right, env)
            if not isinstance(left.type, IntType) or not isinstance(right.type, IntType):
                raise ExprError(
                    "type_error", f"operator {node.op!r} requires integer operands", node.pos
                )
            return CheckedExpr(
                {
                    "op": "call",
                    "type": BOOL_TYPE.to_ast_dict(),
                    "name": node.op,
                    "args": [left.ast, right.ast],
                },
                BOOL_TYPE,
            )

        if node.op in {"+", "-", "*"}:
            left = self.check(node.left, env)
            right = self.check(node.right, env)
            if not isinstance(left.type, IntType) or not isinstance(right.type, IntType):
                raise ExprError(
                    "type_error", f"operator {node.op!r} requires integer operands", node.pos
                )
            rtype = _int_arith_bounds(node.op, left.type, right.type)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": EXPR_INT_TYPE.to_ast_dict(),
                    "name": node.op,
                    "args": [left.ast, right.ast],
                },
                rtype,
            )

        raise ExprError("type_error", f"unknown binary operator {node.op!r}", node.pos)

    def _check_call(
        self, node: SCall, env: dict[str, TypeDef], expected: TypeDef | None
    ) -> CheckedExpr:
        name = node.name
        args = node.args

        if name == "range":
            raise ExprError(
                "type_error",
                "range(start, end) is only valid as a quantifier/fold domain",
                node.pos,
            )

        if name == "some":
            self._expect_arity(name, args, 1, node.pos)
            inner_exp = expected.of if isinstance(expected, OptionalType) else None
            val = self.check(args[0], env, inner_exp)
            opt_type = OptionalType(self._ast_type(val.type))
            return CheckedExpr(
                {"op": "call", "type": opt_type.to_ast_dict(), "name": "some", "args": [val.ast]},
                OptionalType(val.type),
            )

        if name in {"is_none", "is_some"}:
            self._expect_arity(name, args, 1, node.pos)
            val = self.check(args[0], env)
            if not isinstance(val.type, OptionalType):
                raise ExprError("type_error", f"{name}() requires optional<T> argument", node.pos)
            return CheckedExpr(
                {"op": "call", "type": BOOL_TYPE.to_ast_dict(), "name": name, "args": [val.ast]},
                BOOL_TYPE,
            )

        if name == "coalesce":
            self._expect_arity(name, args, 2, node.pos)
            opt_exp = OptionalType(expected) if expected is not None else None
            opt_val = self.check(args[0], env, opt_exp)
            if not isinstance(opt_val.type, OptionalType):
                raise ExprError(
                    "type_error", "coalesce() first argument must be optional<T>", node.pos
                )
            default_val = self.check(args[1], env, opt_val.type.of)
            joined = join_collection_types(opt_val.type.of, default_val.type)
            if joined is None:
                raise ExprError(
                    "type_error",
                    "coalesce() default does not match optional element type",
                    node.pos,
                )
            return CheckedExpr(
                {
                    "op": "call",
                    "type": self._ast_type(joined).to_ast_dict(),
                    "name": "coalesce",
                    "args": [opt_val.ast, default_val.ast],
                },
                joined,
            )

        if name in {"div", "mod"}:
            self._expect_arity(name, args, 2, node.pos)
            lhs = self.check(args[0], env)
            if not isinstance(lhs.type, IntType):
                raise ExprError("type_error", f"{name}() first argument must be integer", node.pos)
            divisor = _extract_positive_int_literal(args[1])
            if divisor is None:
                raise ExprError(
                    "invalid_divisor",
                    f"{name}() requires a positive integer literal divisor k > 0 "
                    f"(use {name}_or(a, b, fallback) for variable divisors)",
                    args[1].pos,
                )
            rhs = self.check(args[1], env)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": EXPR_INT_TYPE.to_ast_dict(),
                    "name": name,
                    "args": [lhs.ast, rhs.ast],
                },
                EXPR_INT_TYPE,
            )

        if name in {"div_or", "mod_or"}:
            self._expect_arity(name, args, 3, node.pos)
            checked = [self.check(a, env) for a in args]
            if not all(isinstance(c.type, IntType) for c in checked):
                raise ExprError("type_error", f"{name}() expects 3 integer arguments", node.pos)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": EXPR_INT_TYPE.to_ast_dict(),
                    "name": name,
                    "args": [c.ast for c in checked],
                },
                EXPR_INT_TYPE,
            )

        if name in {"min", "max"}:
            self._expect_arity(name, args, 2, node.pos)
            lhs = self.check(args[0], env)
            rhs = self.check(args[1], env)
            if not isinstance(lhs.type, IntType) or not isinstance(rhs.type, IntType):
                raise ExprError("type_error", f"{name}() expects 2 integer arguments", node.pos)
            rtype = _int_arith_bounds(name, lhs.type, rhs.type)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": EXPR_INT_TYPE.to_ast_dict(),
                    "name": name,
                    "args": [lhs.ast, rhs.ast],
                },
                rtype,
            )

        if name == "abs":
            self._expect_arity(name, args, 1, node.pos)
            val = self.check(args[0], env)
            if not isinstance(val.type, IntType):
                raise ExprError("type_error", "abs() expects an integer argument", node.pos)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": EXPR_INT_TYPE.to_ast_dict(),
                    "name": "abs",
                    "args": [val.ast],
                },
                EXPR_INT_TYPE,
            )

        if name == "len":
            self._expect_arity(name, args, 1, node.pos)
            col = self.check(args[0], env)
            if not isinstance(col.type, (SetType, SeqType)):
                raise ExprError("type_error", "len() expects a set or seq argument", node.pos)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": EXPR_INT_TYPE.to_ast_dict(),
                    "name": "len",
                    "args": [col.ast],
                },
                IntType(min_val=0, max_val=col.type.max_len),
            )

        if name == "get":
            self._expect_arity(name, args, 3, node.pos)
            col = self.check(args[0], env)
            if not isinstance(col.type, SeqType):
                raise ExprError("type_error", "get() first argument must be a seq<T>", node.pos)
            idx = self.check(args[1], env)
            if not isinstance(idx.type, IntType):
                raise ExprError("type_error", "get() index argument must be integer", node.pos)
            default_val = self.check(args[2], env, col.type.of)
            joined = join_collection_types(col.type.of, default_val.type)
            if joined is None:
                raise ExprError(
                    "type_error", "get() default type does not match seq element type", node.pos
                )
            return CheckedExpr(
                {
                    "op": "call",
                    "type": self._ast_type(joined).to_ast_dict(),
                    "name": "get",
                    "args": [col.ast, idx.ast, default_val.ast],
                },
                joined,
            )

        if name == "contains":
            self._expect_arity(name, args, 2, node.pos)
            col = self.check(args[0], env)
            if not isinstance(col.type, (SetType, SeqType)):
                raise ExprError(
                    "type_error", "contains() first argument must be a set or seq", node.pos
                )
            elem = self.check(args[1], env, col.type.of)
            if not types_compatible(col.type.of, elem.type):
                raise ExprError(
                    "type_error", "contains() element type does not match collection type", node.pos
                )
            return CheckedExpr(
                {
                    "op": "call",
                    "type": BOOL_TYPE.to_ast_dict(),
                    "name": "contains",
                    "args": [col.ast, elem.ast],
                },
                BOOL_TYPE,
            )

        if name == "distinct":
            self._expect_arity(name, args, 1, node.pos)
            col = self.check(args[0], env)
            if not isinstance(col.type, SeqType):
                raise ExprError("type_error", "distinct() expects a seq argument", node.pos)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": BOOL_TYPE.to_ast_dict(),
                    "name": "distinct",
                    "args": [col.ast],
                },
                BOOL_TYPE,
            )

        if name == "to_set":
            self._expect_arity(name, args, 1, node.pos)
            col = self.check(args[0], env)
            if not isinstance(col.type, SeqType):
                raise ExprError("type_error", "to_set() expects a seq argument", node.pos)
            res = SetType(self._ast_type(col.type.of), col.type.max_len)
            return CheckedExpr(
                {"op": "call", "type": res.to_ast_dict(), "name": "to_set", "args": [col.ast]},
                SetType(col.type.of, col.type.max_len),
            )

        if name == "subset":
            self._expect_arity(name, args, 2, node.pos)
            left, right, _ = self._check_set_pair(args[0], args[1], env, expected, node.pos, name)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": BOOL_TYPE.to_ast_dict(),
                    "name": "subset",
                    "args": [left.ast, right.ast],
                },
                BOOL_TYPE,
            )

        if name in {"union", "inter", "diff"}:
            self._expect_arity(name, args, 2, node.pos)
            left, right, joined_elem = self._check_set_pair(
                args[0], args[1], env, expected, node.pos, name
            )
            assert isinstance(left.type, SetType) and isinstance(right.type, SetType)
            max_len = (
                left.type.max_len + right.type.max_len
                if name == "union"
                else (
                    min(left.type.max_len, right.type.max_len)
                    if name == "inter"
                    else left.type.max_len
                )
            )
            res_type = SetType(self._ast_type(joined_elem), max_len)
            return CheckedExpr(
                {
                    "op": "call",
                    "type": res_type.to_ast_dict(),
                    "name": name,
                    "args": [left.ast, right.ast],
                },
                SetType(joined_elem, max_len),
            )

        raise ExprError("unknown_function", f"unknown function {name!r}", node.pos)

    def _check_quant(self, node: SQuant, env: dict[str, TypeDef]) -> CheckedExpr:
        if node.binder in {"x", "b"} or node.binder in env:
            raise ExprError(
                "shadowing_error",
                f"binder {node.binder!r} must not shadow x, b, or an enclosing binder",
                node.pos,
            )
        if isinstance(node.domain, SRangeDomain):
            start_c = self.check(node.domain.start, env)
            end_c = self.check(node.domain.end, env)
            if not isinstance(start_c.type, IntType) or not isinstance(end_c.type, IntType):
                raise ExprError(
                    "type_error", "range(start, end) requires integer bounds", node.domain.pos
                )
            if not start_c.type.is_finite or not end_c.type.is_finite:
                raise ExprError(
                    "unbounded_domain",
                    "range(start, end) requires statically bounded finite start and end",
                    node.domain.pos,
                )
            lo = start_c.type.static_min
            hi = end_c.type.static_max
            assert lo is not None and hi is not None
            binder_type: TypeDef = (
                IntType(min_val=lo, max_val=hi - 1) if hi > lo else IntType(min_val=lo, max_val=lo)
            )
            dom_ast: dict[str, Any] = {
                "kind": "range",
                "start": start_c.ast,
                "end": end_c.ast,
            }
        else:
            dom_c = self.check(node.domain, env)
            if not isinstance(dom_c.type, (SetType, SeqType)):
                raise ExprError(
                    "type_error",
                    "quantifier/fold domain must be range(start, end), set<T>, or seq<T>",
                    node.pos,
                )
            binder_type = dom_c.type.of
            dom_ast = {"kind": "collection", "expr": dom_c.ast}

        inner_env = dict(env)
        inner_env[node.binder] = binder_type
        if node.quant in {"forall", "exists", "count"}:
            body_c = self.check(node.body, inner_env, BOOL_TYPE)
            self._require_bool(body_c.type, node.pos, node.quant)
            res_type: TypeDef = EXPR_INT_TYPE if node.quant == "count" else BOOL_TYPE
        else:  # sum
            body_c = self.check(node.body, inner_env)
            if not isinstance(body_c.type, IntType):
                raise ExprError("type_error", "sum body must have integer type", node.pos)
            res_type = EXPR_INT_TYPE
        return CheckedExpr(
            {
                "op": "quant",
                "type": self._ast_type(res_type).to_ast_dict(),
                "quant": node.quant,
                "binder": node.binder,
                "domain": dom_ast,
                "body": body_c.ast,
            },
            res_type,
        )

    def _check_pair_contextual(
        self,
        left_s: SExpr,
        right_s: SExpr,
        env: dict[str, TypeDef],
        expected: TypeDef | None,
        pos: int,
        context: str,
    ) -> tuple[CheckedExpr, CheckedExpr, TypeDef]:
        if expected is not None:
            left = self.check(left_s, env, expected)
            right = self.check(right_s, env, expected)
        elif _needs_context(left_s) and not _needs_context(right_s):
            right = self.check(right_s, env)
            left = self.check(left_s, env, right.type)
        elif _needs_context(right_s) and not _needs_context(left_s):
            left = self.check(left_s, env)
            right = self.check(right_s, env, left.type)
        else:
            left = self.check(left_s, env)
            right = self.check(right_s, env)
        joined = join_collection_types(left.type, right.type)
        if joined is None:
            raise ExprError("type_error", f"{context} have incompatible types", pos)
        return left, right, joined

    def _check_set_pair(
        self,
        left_s: SExpr,
        right_s: SExpr,
        env: dict[str, TypeDef],
        expected: TypeDef | None,
        pos: int,
        name: str,
    ) -> tuple[CheckedExpr, CheckedExpr, TypeDef]:
        exp_set = expected if isinstance(expected, SetType) else None
        left, right, _ = self._check_pair_contextual(
            left_s, right_s, env, exp_set, pos, f"{name}() arguments"
        )
        if not isinstance(left.type, SetType) or not isinstance(right.type, SetType):
            raise ExprError("type_error", f"{name}() requires two set<T> arguments", pos)
        joined_elem = join_collection_types(left.type.of, right.type.of)
        if joined_elem is None:
            raise ExprError("type_error", f"{name}() sets have incompatible element types", pos)
        return left, right, joined_elem

    def _check_collection_items(
        self,
        items: tuple[SExpr, ...],
        env: dict[str, TypeDef],
        elem_exp: TypeDef | None,
        pos: int,
        kind: str,
    ) -> list[CheckedExpr]:
        if elem_exp is not None:
            return [self.check(item, env, elem_exp) for item in items]
        anchor_type: TypeDef | None = None
        for item in items:
            if not _needs_context(item):
                anchor_type = self.check(item, env).type
                break
        if anchor_type is None and items:
            raise ExprError(
                "type_error",
                f"{kind} literal elements require an explicit expected type context",
                pos,
            )
        return [self.check(item, env, anchor_type) for item in items]

    def _require_bool(self, typ: TypeDef, pos: int, context: str) -> None:
        if not isinstance(typ, BoolType):
            raise ExprError("type_error", f"{context} expects bool operand", pos)

    def _expect_arity(self, name: str, args: tuple[SExpr, ...], n: int, pos: int) -> None:
        if len(args) != n:
            raise ExprError(
                "arity_error", f"{name}() expects {n} argument(s), got {len(args)}", pos
            )

    def _ast_type(self, typ: TypeDef) -> TypeDef:
        """Erase expression-computed int bounds so equivalent exprs hash identically."""
        if isinstance(typ, IntType):
            return EXPR_INT_TYPE
        if isinstance(typ, OptionalType):
            return OptionalType(self._ast_type(typ.of))
        if isinstance(typ, SetType):
            return SetType(self._ast_type(typ.of), typ.max_len)
        if isinstance(typ, SeqType):
            return SeqType(self._ast_type(typ.of), typ.max_len)
        if isinstance(typ, RecordType):
            return RecordType(
                tuple((k, self._ast_type(v)) for k, v in typ.fields),
                nominal_id=typ.nominal_id,
            )
        return typ


def _needs_context(node: SExpr) -> bool:
    if isinstance(node, (SString, SNone)):
        return True
    if isinstance(node, (SSeqLit, SSetLit)):
        return not node.items or all(_needs_context(item) for item in node.items)
    if isinstance(node, STuple):
        return any(_needs_context(item) for item in node.items)
    if isinstance(node, SIf):
        return _needs_context(node.then_branch) and _needs_context(node.else_branch)
    return False


def _extract_positive_int_literal(node: SExpr) -> int | None:
    if isinstance(node, SInt) and node.value > 0:
        return node.value
    return None


def _eval_static_int(node: SExpr, const_ints: dict[str, int]) -> int | None:
    if isinstance(node, SInt):
        return node.value
    if isinstance(node, SVar):
        return const_ints.get(node.name)
    if isinstance(node, SUnary) and node.op == "-":
        inner = _eval_static_int(node.operand, const_ints)
        return -inner if inner is not None else None
    if isinstance(node, SBinary) and node.op in {"+", "-", "*"}:
        lv = _eval_static_int(node.left, const_ints)
        rv = _eval_static_int(node.right, const_ints)
        if lv is not None and rv is not None:
            if node.op == "+":
                return lv + rv
            if node.op == "-":
                return lv - rv
            return lv * rv
    return None


def _int_arith_bounds(op: str, left: IntType, right: IntType) -> IntType:
    if not left.is_finite or not right.is_finite:
        return EXPR_INT_TYPE
    lmin, lmax = left.static_min, left.static_max
    rmin, rmax = right.static_min, right.static_max
    assert lmin is not None and lmax is not None and rmin is not None and rmax is not None
    if op == "+":
        return IntType(min_val=lmin + rmin, max_val=lmax + rmax)
    if op == "-":
        return IntType(min_val=lmin - rmax, max_val=lmax - rmin)
    if op == "*":
        products = (lmin * rmin, lmin * rmax, lmax * rmin, lmax * rmax)
        return IntType(min_val=min(products), max_val=max(products))
    if op == "min":
        return IntType(min_val=min(lmin, rmin), max_val=min(lmax, rmax))
    if op == "max":
        return IntType(min_val=max(lmin, rmin), max_val=max(lmax, rmax))
    return EXPR_INT_TYPE


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def parse_and_typecheck(
    expr_text: Any,
    *,
    path: str,
    inputs: dict[str, TypeDef],
    behavior: dict[str, TypeDef],
    allow_behavior: bool,
    require_bool: bool,
    diagnostics: list[Diagnostic],
    clause_ids: tuple[str, ...] = (),
) -> CheckedExpr | None:
    """Parse and typecheck a pure expression string into a canonical typed AST."""
    if not isinstance(expr_text, str) or not expr_text.strip():
        diagnostics.append(
            Diagnostic("invalid_expr", path, "expression must be a non-empty string", clause_ids)
        )
        return None
    try:
        tokens = tokenize(expr_text)
        syntax = Parser(tokens).parse()
        checker = _TypeChecker(inputs, behavior, allow_behavior=allow_behavior)
        expected = BOOL_TYPE if require_bool else None
        checked = checker.check(syntax, {}, expected=expected)
        if require_bool and not isinstance(checked.type, BoolType):
            raise ExprError("type_error", "expression must have type bool", 0)
        return checked
    except ExprError as exc:
        loc = f" (offset {exc.pos})" if exc.pos is not None else ""
        diagnostics.append(Diagnostic(exc.code, path, f"{exc.message}{loc}", clause_ids))
        return None
