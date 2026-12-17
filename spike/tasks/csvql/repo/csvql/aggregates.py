"""Aggregate functions over the rows of one group."""

from collections.abc import Mapping

from .errors import QueryError
from .evaluator import evaluate
from .nodes import Aggregate, Binary, Expr, IsNull, Unary
from .types import is_number, type_name


def find_aggregates(expr: Expr) -> list[Aggregate]:
    if isinstance(expr, Aggregate):
        return [expr]
    if isinstance(expr, Unary):
        return find_aggregates(expr.operand)
    if isinstance(expr, IsNull):
        return find_aggregates(expr.operand)
    if isinstance(expr, Binary):
        return find_aggregates(expr.left) + find_aggregates(expr.right)
    return []


def compute(agg: Aggregate, rows: list[Mapping[str, object]]) -> object:
    if agg.arg is None:  # COUNT(*)
        return len(rows)
    values = [evaluate(agg.arg, r, {}) for r in rows]
    present = [v for v in values if v is not None]
    if agg.func == "COUNT":
        return len(values)
    if not present:
        return None
    if agg.func in ("SUM", "AVG"):
        for v in present:
            if not is_number(v):
                raise QueryError(f"{agg.func} needs numbers, got {type_name(v)}")
        total = sum(present)  # type: ignore[arg-type]
        if agg.func == "SUM":
            return total
        if all(isinstance(v, int) for v in present):
            return total // len(present)
        return total / len(present)
    kinds = {type_name(v) for v in present}
    if len(kinds) > 1:
        raise QueryError(f"{agg.func} over mixed types")
    return min(present) if agg.func == "MIN" else max(present)  # type: ignore[type-var]
