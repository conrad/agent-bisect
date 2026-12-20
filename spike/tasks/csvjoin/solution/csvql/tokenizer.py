"""Splits query text into tokens."""

import re
from dataclasses import dataclass

from .errors import QueryError

KEYWORDS = {
    "SELECT", "FROM", "WHERE", "GROUP", "BY", "ORDER", "ASC", "DESC", "LIMIT", "OFFSET",
    "AND", "OR", "NOT", "IS", "NULL", "AS", "JOIN", "INNER", "LEFT", "OUTER", "ON", "HAVING",
}
_NUMBER = re.compile(r"\d+(\.\d+)?")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TWO_CHAR_OPS = ("<=", ">=", "!=", "<>")
_ONE_CHAR = {"=": "OP", "<": "OP", ">": "OP", "-": "OP", ",": "COMMA", "(": "LPAREN",
             ")": "RPAREN", "*": "STAR", ".": "DOT"}


@dataclass(frozen=True)
class Token:
    kind: str  # KEYWORD, IDENT, NUMBER, STRING, OP, COMMA, LPAREN, RPAREN, STAR, DOT, EOF
    value: object
    pos: int


def _read_string(sql: str, start: int) -> tuple[str, int]:
    """Read a quoted string starting at sql[start] == "'". Returns (value, index after it)."""
    out: list[str] = []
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
        j += 1


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    while i < len(sql):
        c = sql[i]
        if c.isspace():
            i += 1
        elif c == "'":
            value, i_next = _read_string(sql, i)
            tokens.append(Token("STRING", value, i))
            i = i_next
        elif c.isdigit():
            m = _NUMBER.match(sql, i)
            assert m
            text = m.group()
            tokens.append(Token("NUMBER", float(text) if "." in text else int(text), i))
            i = m.end()
        elif c.isalpha() or c == "_":
            m = _WORD.match(sql, i)
            assert m
            word = m.group()
            if word.upper() in KEYWORDS:
                tokens.append(Token("KEYWORD", word.upper(), i))
            else:
                tokens.append(Token("IDENT", word, i))
            i = m.end()
        elif sql[i:i + 2] in _TWO_CHAR_OPS:
            op = sql[i:i + 2]
            tokens.append(Token("OP", "!=" if op == "<>" else op, i))
            i += 2
        elif c in _ONE_CHAR:
            tokens.append(Token(_ONE_CHAR[c], c, i))
            i += 1
        else:
            raise QueryError(f"unexpected character {c!r} at position {i}")
    tokens.append(Token("EOF", None, len(sql)))
    return tokens
