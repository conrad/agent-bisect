"""Recursive-descent parser: tokens -> Select."""

from .errors import QueryError
from .nodes import (Aggregate, Binary, Column, Expr, IsNull, Join, Literal, OrderItem, Select,
                    SelectItem, Star, TableRef, Unary)
from .tokenizer import Token, tokenize

AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
COMPARISONS = {"=", "!=", "<", "<=", ">", ">="}


class Parser:
    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.i = 0

    # -- token helpers

    def peek(self, offset: int = 0) -> Token:
        return self.tokens[min(self.i + offset, len(self.tokens) - 1)]

    def advance(self) -> Token:
        tok = self.peek()
        self.i += 1
        return tok

    def accept(self, kind: str, value: object = None) -> Token | None:
        tok = self.peek()
        if tok.kind == kind and (value is None or tok.value == value):
            return self.advance()
        return None

    def expect(self, kind: str, value: object = None) -> Token:
        tok = self.accept(kind, value)
        if tok is None:
            got = self.peek()
            want = value if value is not None else kind
            shown = "end of query" if got.kind == "EOF" else repr(got.value)
            raise QueryError(f"expected {want} at position {got.pos}, got {shown}")
        return tok

    # -- statement

    def select(self) -> Select:
        self.expect("KEYWORD", "SELECT")
        if self.accept("STAR"):
            items: tuple[SelectItem, ...] = (SelectItem(Star(None), None),)
        else:
            lst = [self.select_item()]
            while self.accept("COMMA"):
                lst.append(self.select_item())
            items = tuple(lst)
        self.expect("KEYWORD", "FROM")
        source = self.table_ref()
        joins: list[Join] = []
        while True:
            if self.accept("KEYWORD", "JOIN"):
                kind = "INNER"
            elif self.accept("KEYWORD", "INNER"):
                self.expect("KEYWORD", "JOIN")
                kind = "INNER"
            elif self.accept("KEYWORD", "LEFT"):
                self.accept("KEYWORD", "OUTER")
                self.expect("KEYWORD", "JOIN")
                kind = "LEFT"
            else:
                break
            table = self.table_ref()
            self.expect("KEYWORD", "ON")
            joins.append(Join(kind, table, self.expr()))
        where = self.expr() if self.accept("KEYWORD", "WHERE") else None
        group_by: list[Column] = []
        if self.accept("KEYWORD", "GROUP"):
            self.expect("KEYWORD", "BY")
            group_by.append(self.column_ref())
            while self.accept("COMMA"):
                group_by.append(self.column_ref())
        having = self.expr() if self.accept("KEYWORD", "HAVING") else None
        order_by: list[OrderItem] = []
        if self.accept("KEYWORD", "ORDER"):
            self.expect("KEYWORD", "BY")
            order_by.append(self.order_item())
            while self.accept("COMMA"):
                order_by.append(self.order_item())
        limit, offset = None, 0
        if self.accept("KEYWORD", "LIMIT"):
            limit = self.count()
            if self.accept("KEYWORD", "OFFSET"):
                offset = self.count()
        self.expect("EOF")
        return Select(items, source, tuple(joins), where, tuple(group_by), having,
                      tuple(order_by), limit, offset)

    def table_ref(self) -> TableRef:
        name = str(self.expect("IDENT").value)
        if self.accept("KEYWORD", "AS"):
            return TableRef(name, str(self.expect("IDENT").value))
        tok = self.accept("IDENT")
        return TableRef(name, str(tok.value) if tok else None)

    def column_ref(self) -> Column:
        name = str(self.expect("IDENT").value)
        if self.accept("DOT"):
            return Column(str(self.expect("IDENT").value), name)
        return Column(name)

    def select_item(self) -> SelectItem:
        if self.peek().kind == "IDENT" and self.peek(1).kind == "DOT" and self.peek(2).kind == "STAR":
            table = str(self.advance().value)
            self.advance()
            self.advance()
            return SelectItem(Star(table), None)
        expr = self.expr()
        alias = str(self.expect("IDENT").value) if self.accept("KEYWORD", "AS") else None
        return SelectItem(expr, alias)

    def order_item(self) -> OrderItem:
        expr = self.expr()
        if self.accept("KEYWORD", "DESC"):
            return OrderItem(expr, True)
        self.accept("KEYWORD", "ASC")
        return OrderItem(expr, False)

    def count(self) -> int:
        tok = self.expect("NUMBER")
        if not isinstance(tok.value, int):
            raise QueryError(f"expected a whole number at position {tok.pos}")
        return tok.value

    # -- expressions, lowest precedence first: OR < AND < NOT < comparison < unary minus

    def expr(self) -> Expr:
        return self.or_expr()

    def or_expr(self) -> Expr:
        left = self.and_expr()
        while self.accept("KEYWORD", "OR"):
            left = Binary("OR", left, self.and_expr())
        return left

    def and_expr(self) -> Expr:
        left = self.not_expr()
        while self.accept("KEYWORD", "AND"):
            left = Binary("AND", left, self.not_expr())
        return left

    def not_expr(self) -> Expr:
        if self.accept("KEYWORD", "NOT"):
            return Unary("NOT", self.not_expr())
        return self.comparison()

    def comparison(self) -> Expr:
        left = self.unary()
        tok = self.peek()
        if tok.kind == "OP" and tok.value in COMPARISONS:
            self.advance()
            return Binary(str(tok.value), left, self.unary())
        if self.accept("KEYWORD", "IS"):
            negated = self.accept("KEYWORD", "NOT") is not None
            self.expect("KEYWORD", "NULL")
            return IsNull(left, negated)
        return left

    def unary(self) -> Expr:
        if self.accept("OP", "-"):
            return Unary("-", self.unary())
        return self.primary()

    def primary(self) -> Expr:
        tok = self.peek()
        if tok.kind in ("NUMBER", "STRING"):
            self.advance()
            return Literal(tok.value)
        if self.accept("KEYWORD", "NULL"):
            return Literal(None)
        if self.accept("LPAREN"):
            inner = self.expr()
            self.expect("RPAREN")
            return inner
        if tok.kind == "IDENT":
            self.advance()
            name = str(tok.value)
            if name.upper() in AGGREGATES and self.peek().kind == "LPAREN":
                return self.aggregate(name.upper())
            if self.accept("DOT"):
                return Column(str(self.expect("IDENT").value), name)
            return Column(name)
        shown = "end of query" if tok.kind == "EOF" else repr(tok.value)
        raise QueryError(f"unexpected {shown} at position {tok.pos}")

    def aggregate(self, func: str) -> Aggregate:
        self.expect("LPAREN")
        if func == "COUNT" and self.accept("STAR"):
            arg = None
        else:
            arg = self.expr()
        self.expect("RPAREN")
        return Aggregate(func, arg)


def parse(sql: str) -> Select:
    return Parser(tokenize(sql)).select()
