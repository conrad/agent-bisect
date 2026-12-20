"""Syntax tree for parsed queries."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Literal:
    value: object  # int, float, str or None (NULL)


@dataclass(frozen=True)
class Column:
    name: str
    table: str | None = None  # the qualifier in t.col; None when unqualified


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
class Star:
    table: str | None  # None for *, the qualifier for t.*


@dataclass(frozen=True)
class SelectItem:
    expr: "Expr | Star"
    alias: str | None


@dataclass(frozen=True)
class OrderItem:
    expr: Expr
    descending: bool


@dataclass(frozen=True)
class TableRef:
    name: str
    alias: str | None

    @property
    def binding(self) -> str:
        return self.alias or self.name


@dataclass(frozen=True)
class Join:
    kind: str  # "INNER" or "LEFT"
    table: TableRef
    on: Expr


@dataclass(frozen=True)
class Select:
    items: tuple[SelectItem, ...]
    source: TableRef
    joins: tuple[Join, ...]
    where: Expr | None
    group_by: tuple[Column, ...]
    having: Expr | None
    order_by: tuple[OrderItem, ...]
    limit: int | None
    offset: int
