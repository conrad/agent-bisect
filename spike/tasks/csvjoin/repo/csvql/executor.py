"""Runs a parsed Select against loaded tables."""

from collections.abc import Mapping
from dataclasses import dataclass

from .aggregates import compute, find_aggregates
from .errors import QueryError
from .evaluator import evaluate
from .nodes import Aggregate, Binary, Column, Expr, IsNull, Literal, Select, SelectItem, Unary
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


def _columns_outside_aggregates(expr: Expr) -> list[str]:
    if isinstance(expr, Column):
        return [expr.name]
    if isinstance(expr, Unary) or isinstance(expr, IsNull):
        return _columns_outside_aggregates(expr.operand)
    if isinstance(expr, Binary):
        return _columns_outside_aggregates(expr.left) + _columns_outside_aggregates(expr.right)
    return []  # Literal, Aggregate


def _filter(stmt: Select, rows: list[dict[str, object]]) -> list[dict[str, object]]:
    if stmt.where is None:
        return rows
    kept = []
    for r in rows:
        v = evaluate(stmt.where, r, {})
        if v is not None and not isinstance(v, bool):
            raise QueryError("WHERE needs a condition")
        if v is True:
            kept.append(r)
    return kept


def _project(stmt: Select, items: tuple[SelectItem, ...], rows: list[dict[str, object]]) -> list[_OutRow]:
    aggs: list[Aggregate] = []
    for e in [i.expr for i in items] + [o.expr for o in stmt.order_by]:
        aggs.extend(find_aggregates(e))
    if not stmt.group_by and not aggs:
        return [_OutRow(tuple(evaluate(i.expr, r, {}) for i in items), r, {}) for r in rows]

    group_names = [c.name for c in stmt.group_by]
    aliases = {i.alias for i in items if i.alias}
    order_exprs = [o.expr for o in stmt.order_by
                   if not (isinstance(o.expr, Column) and o.expr.name in aliases)]
    for e in [i.expr for i in items] + order_exprs:
        for name in _columns_outside_aggregates(e):
            if name not in group_names:
                raise QueryError(f"column {name} must be in GROUP BY or inside an aggregate")
    groups: dict[tuple[object, ...], list[dict[str, object]]] = {}
    if not group_names:
        groups[()] = []  # aggregates without GROUP BY: one group, even with no rows
    for r in rows:
        for name in group_names:
            if name not in r:
                raise QueryError(f"unknown column {name}")
        groups.setdefault(tuple(r[n] for n in group_names), []).append(r)
    out = []
    for key, members in groups.items():
        env = dict(zip(group_names, key))
        values = {a: compute(a, members) for a in aggs}
        out.append(_OutRow(tuple(evaluate(i.expr, env, values) for i in items), env, values))
    return out


def _order_value(expr: Expr, row: _OutRow, aliases: dict[str, int]) -> object:
    if isinstance(expr, Literal) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
        pos = expr.value
        if not 1 <= pos <= len(row.values):
            raise QueryError(f"ORDER BY position {pos} is out of range")
        return row.values[pos - 1]
    if isinstance(expr, Column) and expr.name in aliases:
        return row.values[aliases[expr.name]]
    return evaluate(expr, row.env, row.aggregates)


def _null_last(v: object) -> tuple[int, object]:
    return (1, 0) if v is None else (0, v)


def _order(stmt: Select, items: tuple[SelectItem, ...], rows: list[_OutRow]) -> list[_OutRow]:
    if not stmt.order_by:
        return rows
    aliases = {i.alias: n for n, i in enumerate(items) if i.alias}
    keyed = [([_order_value(o.expr, r, aliases) for o in stmt.order_by], r) for r in rows]
    # Stable sorts, least significant key first, so the first ORDER BY key wins.
    for k in reversed(range(len(stmt.order_by))):
        keyed.sort(key=lambda kr: _null_last(kr[0][k]), reverse=stmt.order_by[k].descending)
    return [r for _, r in keyed]


def execute(stmt: Select, tables: Mapping[str, Table]) -> Result:
    if stmt.table not in tables:
        raise QueryError(f"no such table: {stmt.table}")
    table = tables[stmt.table]
    items = stmt.items or tuple(SelectItem(Column(c), None) for c in table.columns)
    rows = [dict(zip(table.columns, r)) for r in table.rows]
    rows = _filter(stmt, rows)
    out = _project(stmt, items, rows)
    out = _order(stmt, items, out)
    out = out[stmt.offset:]
    if stmt.limit is not None:
        out = out[:stmt.limit]
    names = [output_name(i, n + 1) for n, i in enumerate(items)]
    return Result(names, [r.values for r in out])
