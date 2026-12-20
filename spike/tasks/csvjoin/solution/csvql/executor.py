"""Runs a parsed Select against loaded tables."""

from collections.abc import Mapping
from dataclasses import dataclass

from .aggregates import compute, find_aggregates
from .errors import QueryError
from .evaluator import column_key, evaluate
from .nodes import (Aggregate, Binary, Column, Expr, IsNull, Literal, OrderItem, Select,
                    SelectItem, Star, Unary)
from .table import Table


@dataclass
class Result:
    columns: list[str]
    rows: list[tuple[object, ...]]


@dataclass
class _OutRow:
    values: tuple[object, ...]
    env: Mapping[str, object]
    aggregates: Mapping[Aggregate, object]


Scope = list[tuple[str, Table]]  # (binding name, table), in FROM/JOIN order


def output_name(item: SelectItem, position: int) -> str:
    if item.alias:
        return item.alias
    e = item.expr
    if isinstance(e, Column):
        return e.name
    if isinstance(e, Aggregate):
        if e.arg is None:
            return "COUNT(*)"
        inner = e.arg.name if isinstance(e.arg, Column) else "..."
        return f"{e.func}({inner})"
    return f"column{position}"


def resolve(expr: Expr, scope: Scope) -> Expr:
    """Qualify every column with the binding it belongs to, checking that it exists and is
    not ambiguous."""
    if isinstance(expr, Column):
        if expr.table is not None:
            tables = [t for b, t in scope if b == expr.table]
            if not tables:
                raise QueryError(f"unknown table {expr.table}")
            if expr.name not in tables[0].columns:
                raise QueryError(f"unknown column {expr.table}.{expr.name}")
            return expr
        owners = [b for b, t in scope if expr.name in t.columns]
        if not owners:
            raise QueryError(f"unknown column {expr.name}")
        if len(owners) > 1:
            raise QueryError(f"ambiguous column {expr.name}: in {', '.join(owners)}")
        return Column(expr.name, owners[0])
    if isinstance(expr, Unary):
        return Unary(expr.op, resolve(expr.operand, scope))
    if isinstance(expr, IsNull):
        return IsNull(resolve(expr.operand, scope), expr.negated)
    if isinstance(expr, Binary):
        return Binary(expr.op, resolve(expr.left, scope), resolve(expr.right, scope))
    if isinstance(expr, Aggregate):
        return Aggregate(expr.func, None if expr.arg is None else resolve(expr.arg, scope))
    return expr


def _columns_outside_aggregates(expr: Expr) -> list[str]:
    if isinstance(expr, Column):
        return [column_key(expr)]
    if isinstance(expr, Unary) or isinstance(expr, IsNull):
        return _columns_outside_aggregates(expr.operand)
    if isinstance(expr, Binary):
        return _columns_outside_aggregates(expr.left) + _columns_outside_aggregates(expr.right)
    return []  # Literal, Aggregate


def _condition(expr: Expr, row: Mapping[str, object], values: Mapping[Aggregate, object], what: str) -> bool:
    v = evaluate(expr, row, values)
    if v is not None and not isinstance(v, bool):
        raise QueryError(f"{what} needs a condition")
    return v is True


def _rows_of(binding: str, table: Table) -> list[dict[str, object]]:
    return [{f"{binding}.{c}": v for c, v in zip(table.columns, r)} for r in table.rows]


def _from(stmt: Select, tables: Mapping[str, Table]) -> tuple[Scope, list[dict[str, object]]]:
    scope: Scope = []
    rows: list[dict[str, object]] = []
    for n, ref in enumerate([stmt.source, *(j.table for j in stmt.joins)]):
        if ref.name not in tables:
            raise QueryError(f"no such table: {ref.name}")
        if any(b == ref.binding for b, _ in scope):
            raise QueryError(f"table name {ref.binding} used twice; give one an alias")
        table = tables[ref.name]
        scope.append((ref.binding, table))
        right = _rows_of(ref.binding, table)
        if n == 0:
            rows = right
            continue
        join = stmt.joins[n - 1]
        on = resolve(join.on, scope)
        nulls = {f"{ref.binding}.{c}": None for c in table.columns}
        joined = []
        for left in rows:
            matched = False
            for r in right:
                combined = {**left, **r}
                if _condition(on, combined, {}, "ON"):
                    joined.append(combined)
                    matched = True
            if join.kind == "LEFT" and not matched:
                joined.append({**left, **nulls})
        rows = joined
    return scope, rows


def _expand(items: tuple[SelectItem, ...], scope: Scope) -> tuple[list[Expr], list[str]]:
    exprs: list[Expr] = []
    names: list[str] = []
    for item in items:
        if isinstance(item.expr, Star):
            chosen = [(b, t) for b, t in scope if item.expr.table in (None, b)]
            if not chosen:
                raise QueryError(f"unknown table {item.expr.table}")
            for b, t in chosen:
                for c in t.columns:
                    exprs.append(Column(c, b))
                    names.append(c)
        else:
            exprs.append(resolve(item.expr, scope))
            names.append(output_name(item, len(names) + 1))
    return exprs, names


def execute(stmt: Select, tables: Mapping[str, Table]) -> Result:
    scope, rows = _from(stmt, tables)
    exprs, names = _expand(stmt.items, scope)
    aliases = {i.alias: n for n, i in enumerate(stmt.items) if i.alias}
    # An ORDER BY item that is an alias or a position refers to an output column; anything
    # else is an expression over the row (or group).
    order: list[tuple[OrderItem, Expr | None]] = []
    for o in stmt.order_by:
        e = o.expr
        is_alias = isinstance(e, Column) and e.table is None and e.name in aliases
        is_pos = isinstance(e, Literal) and isinstance(e.value, int) and not isinstance(e.value, bool)
        order.append((o, None if is_alias or is_pos else resolve(e, scope)))
    where = resolve(stmt.where, scope) if stmt.where is not None else None
    group_by = [resolve(c, scope) for c in stmt.group_by]
    having = resolve(stmt.having, scope) if stmt.having is not None else None

    if where is not None:
        rows = [r for r in rows if _condition(where, r, {}, "WHERE")]

    aggs: list[Aggregate] = []
    for e in exprs + [r for _, r in order if r is not None] + ([having] if having else []):
        aggs.extend(find_aggregates(e))
    if not group_by and not aggs and having is None:
        out = [_OutRow(tuple(evaluate(e, r, {}) for e in exprs), r, {}) for r in rows]
    else:
        group_keys = [column_key(c) for c in group_by if isinstance(c, Column)]
        for e in exprs + [r for _, r in order if r is not None] + ([having] if having else []):
            for key in _columns_outside_aggregates(e):
                if key not in group_keys:
                    raise QueryError(f"column {key} must be in GROUP BY or inside an aggregate")
        groups: dict[tuple[object, ...], list[dict[str, object]]] = {}
        if not group_keys:
            groups[()] = []  # aggregates without GROUP BY: one group, even with no rows
        for r in rows:
            groups.setdefault(tuple(r[k] for k in group_keys), []).append(r)
        out = []
        for key, members in groups.items():
            env = dict(zip(group_keys, key))
            values = {a: compute(a, members) for a in aggs}
            if having is not None and not _condition(having, env, values, "HAVING"):
                continue
            out.append(_OutRow(tuple(evaluate(e, env, values) for e in exprs), env, values))

    if order:
        def value(o: OrderItem, resolved: Expr | None, row: _OutRow) -> object:
            if resolved is not None:
                return evaluate(resolved, row.env, row.aggregates)
            e = o.expr
            if isinstance(e, Column):
                return row.values[aliases[e.name]]
            pos = e.value  # type: ignore[union-attr]
            if not 1 <= pos <= len(row.values):  # type: ignore[operator]
                raise QueryError(f"ORDER BY position {pos} is out of range")
            return row.values[pos - 1]  # type: ignore[operator]

        keyed = [([value(o, r, row) for o, r in order], row) for row in out]
        # Stable sorts, least significant key first, so the first ORDER BY key wins.
        for k in reversed(range(len(order))):
            keyed.sort(key=lambda kr: (1, 0) if kr[0][k] is None else (0, kr[0][k]),
                       reverse=order[k][0].descending)
        out = [row for _, row in keyed]
    out = out[stmt.offset:]
    if stmt.limit is not None:
        out = out[:stmt.limit]
    return Result(names, [r.values for r in out])
