"""Column types and conversion of raw CSV text into values."""

import re
from enum import Enum

from .errors import QueryError

_INT = re.compile(r"[+-]?\d+")
_FLOAT = re.compile(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")


class ColType(Enum):
    INT = "INT"
    FLOAT = "FLOAT"
    TEXT = "TEXT"


def infer_type(values: list[str]) -> ColType:
    """Infer a column's type from all of its raw cells. Empty cells are NULL and ignored."""
    present = [v for v in values if v != ""]
    if not present:
        return ColType.TEXT
    if all(_INT.fullmatch(v) for v in present):
        return ColType.INT
    if all(_FLOAT.fullmatch(v) for v in present):
        return ColType.FLOAT
    return ColType.TEXT


def convert(raw: str, col_type: ColType) -> object:
    if raw == "":
        return None
    try:
        if col_type is ColType.INT:
            return int(raw)
        if col_type is ColType.FLOAT:
            return float(raw)
    except ValueError as e:
        raise QueryError(f"cannot read {raw!r} as {col_type.value}") from e
    return raw


def is_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_name(v: object) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "BOOLEAN"
    if is_number(v):
        return "NUMBER"
    return "TEXT"
