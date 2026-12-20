"""Tables loaded from CSV text."""

import csv
import io
from dataclasses import dataclass

from .errors import QueryError
from .types import ColType, convert, infer_type


@dataclass
class Table:
    name: str
    columns: list[str]
    types: list[ColType]
    rows: list[tuple[object, ...]]


def load_table(name: str, text: str) -> Table:
    records = [r for r in csv.reader(io.StringIO(text)) if r]  # blank lines are skipped
    if not records:
        raise QueryError(f"{name}: no header row")
    header, body = records[0], records[1:]
    if len(set(header)) != len(header):
        raise QueryError(f"{name}: duplicate column name")
    for n, r in enumerate(body, start=2):
        if len(r) != len(header):
            raise QueryError(f"{name}: line {n} has {len(r)} fields, expected {len(header)}")
    types = [infer_type([r[i] for r in body]) for i in range(len(header))]
    rows = [tuple(convert(r[i], types[i]) for i in range(len(header))) for r in body]
    return Table(name, header, types, rows)
