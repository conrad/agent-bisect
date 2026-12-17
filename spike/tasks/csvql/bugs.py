"""Builds repo/csvql (the agent's starting code) from solution/csvql by applying bugs.

Each bug is independent, so difficulty can be tuned by choosing which ones to apply:
    uv run spike/tasks/csvql/bugs.py            # all bugs
    uv run spike/tasks/csvql/bugs.py --skip B7 B12
The agent never sees this file: its workspace is a copy of repo/ only.
"""

import argparse
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent

# id: (file, old text, new text, which tests catch it)
BUGS: dict[str, tuple[str, str, str, str]] = {
    "B1": ("types.py", '''    """Infer a column's type from all of its raw cells. Empty cells are NULL and ignored."""
    present = [v for v in values if v != ""]
    if not present:
        return ColType.TEXT
    if all(_INT.fullmatch(v) for v in present):
        return ColType.INT
    if all(_FLOAT.fullmatch(v) for v in present):
        return ColType.FLOAT
    return ColType.TEXT''', '''    """Infer a column's type from its cells. Empty cells are NULL and ignored."""
    present = [v for v in values if v != ""]
    if not present:
        return ColType.TEXT
    if _INT.fullmatch(present[0]):
        return ColType.INT
    if _FLOAT.fullmatch(present[0]):
        return ColType.FLOAT
    return ColType.TEXT''', "visible: mixed whole and decimal"),
    "B2": ("aggregates.py", '''        if agg.func == "SUM":
            return total
        return total / len(present)''', '''        if agg.func == "SUM":
            return total
        if all(isinstance(v, int) for v in present):
            return total // len(present)
        return total / len(present)''', "visible: AVG is a float"),
    "B3": ("tokenizer.py", '''    out: list[str] = []
    j = start + 1
    while True:
        if j >= len(sql):
            raise QueryError(f"unterminated string starting at position {start}")
        if sql[j] == "'":
            if j + 1 < len(sql) and sql[j + 1] == "'":
                out.append("'")
                j += 2
                continue
            return "".join(out), j + 1
        out.append(sql[j])
        j += 1''', '''    end = sql.find("'", start + 1)
    if end == -1:
        raise QueryError(f"unterminated string starting at position {start}")
    return sql[start + 1:end], end + 1''', "hidden: doubled quote"),
    "B4": ("parser.py", '''    # -- expressions, lowest precedence first: OR < AND < NOT < comparison < unary minus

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
        return left''', '''    # -- expressions

    def expr(self) -> Expr:
        return self.bool_expr()

    def bool_expr(self) -> Expr:
        left = self.not_expr()
        while True:
            tok = self.peek()
            if tok.kind == "KEYWORD" and tok.value in ("AND", "OR"):
                self.advance()
                left = Binary(str(tok.value), left, self.not_expr())
            else:
                return left''', "hidden: AND binds tighter than OR"),
    "B5": ("evaluator.py", '''    _check_condition(a, "NOT")
    return None if a is None else not a''', '''    _check_condition(a, "NOT")
    return not a''', "hidden: NOT of UNKNOWN"),
    "B6": ("evaluator.py", '''    _check_condition(a, "AND")
    _check_condition(b, "AND")
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True''', '''    _check_condition(a, "AND")
    _check_condition(b, "AND")
    return a and b''', "hidden: UNKNOWN in AND/OR results"),
    "B6b": ("evaluator.py", '''    _check_condition(a, "OR")
    _check_condition(b, "OR")
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False''', '''    _check_condition(a, "OR")
    _check_condition(b, "OR")
    return a or b''', "hidden: UNKNOWN in AND/OR results, NOT of OR"),
    "B7": ("evaluator.py", '''    both_numbers = is_number(a) and is_number(b)
    both_text = isinstance(a, str) and isinstance(b, str)
    if not (both_numbers or both_text):
        raise QueryError(f"cannot compare {type_name(a)} with {type_name(b)}")
    x, y = a, b''', '''    x, y = a, b''', "hidden: number vs text is an error"),
    "B8": ("aggregates.py", '''    if agg.func == "COUNT":
        return len(present)''', '''    if agg.func == "COUNT":
        return len(values)''', "hidden: COUNT(col) skips NULLs"),
    "B9": ("executor.py", '''        groups.setdefault(tuple(r[n] for n in group_names), []).append(r)''', '''        key = tuple(r[n] for n in group_names)
        if None in key:
            continue
        groups.setdefault(key, []).append(r)''', "hidden: NULL forms its own group"),
    "B10": ("executor.py", '''    groups: dict[tuple[object, ...], list[dict[str, object]]] = {}
    if not group_names:
        groups[()] = []  # aggregates without GROUP BY: one group, even with no rows
''', '''    groups: dict[tuple[object, ...], list[dict[str, object]]] = {}
''', "hidden: aggregate without GROUP BY returns one row"),
    "B11": ("executor.py", '''    # Stable sorts, least significant key first, so the first ORDER BY key wins.
    for k in reversed(range(len(stmt.order_by))):''', '''    for k in range(len(stmt.order_by)):''', "hidden: several ORDER BY keys"),
    "B12": ("executor.py", '''    if isinstance(expr, Literal) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
        pos = expr.value
        if not 1 <= pos <= len(row.values):
            raise QueryError(f"ORDER BY position {pos} is out of range")
        return row.values[pos - 1]
''', '', "hidden: ORDER BY position"),
    "B13": ("executor.py", '''    out = out[stmt.offset:]
    if stmt.limit is not None:
        out = out[:stmt.limit]''', '''    if stmt.limit is not None:
        out = out[:stmt.limit]
    out = out[stmt.offset:]''', "hidden: LIMIT and OFFSET"),
    "B14": ("executor.py", '''        keyed.sort(key=lambda kr: _null_last(kr[0][k]), reverse=stmt.order_by[k].descending)''', '''        keyed.sort(key=lambda kr: _null_last(kr[0][k]))
        if stmt.order_by[k].descending:
            keyed.reverse()''', "hidden: DESC keeps ties in order (NULLs first in DESC)"),
    "B15": ("parser.py", '''    def not_expr(self) -> Expr:
        if self.accept("KEYWORD", "NOT"):
            return Unary("NOT", self.not_expr())
        return self.comparison()''', '''    def not_expr(self) -> Expr:
        return self.comparison()''', "hidden: NOT binds looser than comparison"),
    "B15b": ("parser.py", '''    def unary(self) -> Expr:
        if self.accept("OP", "-"):
            return Unary("-", self.unary())
        return self.primary()''', '''    def unary(self) -> Expr:
        if self.accept("OP", "-"):
            return Unary("-", self.unary())
        if self.accept("KEYWORD", "NOT"):
            return Unary("NOT", self.unary())
        return self.primary()''', "hidden: NOT binds looser than comparison"),
}


def build(skip: set[str]) -> None:
    src, dst = HERE / "solution" / "csvql", HERE / "repo" / "csvql"
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    for bug_id, (fname, old, new, _) in BUGS.items():
        if bug_id in skip:
            continue
        f = dst / fname
        text = f.read_text()
        assert text.count(old) == 1, f"{bug_id}: anchor not found exactly once in {fname}"
        f.write_text(text.replace(old, new))
    print(f"applied: {sorted(set(BUGS) - skip)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip", nargs="*", default=[])
    build(set(ap.parse_args().skip))
