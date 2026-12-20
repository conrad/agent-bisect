"""Evaluates expressions against one row (or one group) using SQL's three-valued logic.

None stands for both NULL and the logical value UNKNOWN.
"""

from collections.abc import Mapping

from .errors import QueryError
from .nodes import Aggregate, Binary, Column, Expr, IsNull, Literal, Unary
from .types import is_number, type_name


def column_key(col: Column) -> str:
    """Rows are keyed by "binding.column" once names are resolved (see executor.resolve)."""
    return f"{col.table}.{col.name}" if col.table else col.name


def _check_condition(v: object, op: str) -> None:
    if v is not None and not isinstance(v, bool):
        raise QueryError(f"{op} expects a condition, got {type_name(v)}")


def logic_not(a: object) -> object:
    _check_condition(a, "NOT")
    return None if a is None else not a


def logic_and(a: object, b: object) -> object:
    _check_condition(a, "AND")
    _check_condition(b, "AND")
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def logic_or(a: object, b: object) -> object:
    _check_condition(a, "OR")
    _check_condition(b, "OR")
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def compare(op: str, a: object, b: object) -> object:
    if a is None or b is None:
        return None
    both_numbers = is_number(a) and is_number(b)
    both_text = isinstance(a, str) and isinstance(b, str)
    if not (both_numbers or both_text):
        raise QueryError(f"cannot compare {type_name(a)} with {type_name(b)}")
    x, y = a, b
    if op == "=":
        return x == y
    if op == "!=":
        return x != y
    if op == "<":
        return x < y  # type: ignore[operator]
    if op == "<=":
        return x <= y  # type: ignore[operator]
    if op == ">":
        return x > y  # type: ignore[operator]
    if op == ">=":
        return x >= y  # type: ignore[operator]
    raise QueryError(f"unknown operator {op}")


def evaluate(expr: Expr, row: Mapping[str, object], aggregates: Mapping[Aggregate, object]) -> object:
    """row maps column names to values; aggregates holds precomputed aggregate values."""
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, Column):
        key = column_key(expr)
        if key not in row:
            raise QueryError(f"unknown column {key}")
        return row[key]
    if isinstance(expr, Aggregate):
        if expr not in aggregates:
            raise QueryError(f"{expr.func} is not allowed here")
        return aggregates[expr]
    if isinstance(expr, IsNull):
        is_null = evaluate(expr.operand, row, aggregates) is None
        return not is_null if expr.negated else is_null
    if isinstance(expr, Unary):
        v = evaluate(expr.operand, row, aggregates)
        if expr.op == "NOT":
            return logic_not(v)
        if v is None:
            return None
        if not is_number(v):
            raise QueryError(f"cannot negate {type_name(v)}")
        return -v  # type: ignore[operator]
    if isinstance(expr, Binary):
        a = evaluate(expr.left, row, aggregates)
        b = evaluate(expr.right, row, aggregates)
        if expr.op == "AND":
            return logic_and(a, b)
        if expr.op == "OR":
            return logic_or(a, b)
        return compare(expr.op, a, b)
    raise QueryError(f"cannot evaluate {expr!r}")
