"""Syntax tree for parsed queries."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Literal:
    value: object  # int, float, str or None (NULL)


@dataclass(frozen=True)
class Column:
    name: str


@dataclass(frozen=True)
class Unary:
    op: str  # "NOT" or "-"
    operand: "Expr"


@dataclass(frozen=True)
class Binary:
    op: str  # "AND", "OR", "=", "!=", "<", "<=", ">", ">="
    left: "Expr"
    right: "Expr"


@dataclass(frozen=True)
class IsNull:
    operand: "Expr"
    negated: bool  # True for IS NOT NULL


@dataclass(frozen=True)
class Aggregate:
    func: str  # COUNT, SUM, AVG, MIN, MAX
    arg: "Expr | None"  # None means COUNT(*)


Expr = Literal | Column | Unary | Binary | IsNull | Aggregate


@dataclass(frozen=True)
class SelectItem:
    expr: Expr
    alias: str | None


@dataclass(frozen=True)
class OrderItem:
    expr: Expr
    descending: bool


@dataclass(frozen=True)
class Select:
    items: tuple[SelectItem, ...] | None  # None means SELECT *
    table: str
    where: Expr | None
    group_by: tuple[Column, ...]
    order_by: tuple[OrderItem, ...]
    limit: int | None
    offset: int
