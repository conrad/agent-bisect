"""Parses one config file into entries. The syntax is in docs/format.md."""

from dataclasses import dataclass

from .errors import ConfigError


@dataclass(frozen=True)
class Value:
    text: str
    literal: bool = False  # single-quoted: never interpolated


@dataclass(frozen=True)
class Section:
    name: str
    parent: str | None


@dataclass(frozen=True)
class Assign:
    section: str
    key: str
    value: Value


@dataclass(frozen=True)
class Unset:
    section: str
    key: str


@dataclass(frozen=True)
class Include:
    path: str
    optional: bool


Entry = Section | Assign | Unset | Include

_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t"}


def _double_quoted(raw: str, where: str) -> str:
    out: list[str] = []
    i = 1
    while i < len(raw):
        c = raw[i]
        if c == "\\":
            nxt = raw[i + 1] if i + 1 < len(raw) else ""
            if nxt not in _ESCAPES:
                raise ConfigError(f"{where}: invalid escape \\{nxt}")
            out.append(_ESCAPES[nxt])
            i += 2
        elif c == '"':
            if raw[i + 1:].strip():
                raise ConfigError(f"{where}: text after the closing quote")
            return "".join(out)
        else:
            out.append(c)
            i += 1
    raise ConfigError(f"{where}: unterminated string")


def _single_quoted(raw: str, where: str) -> str:
    end = raw.find("'", 1)
    if end == -1:
        raise ConfigError(f"{where}: unterminated string")
    if raw[end + 1:].strip():
        raise ConfigError(f"{where}: text after the closing quote")
    return raw[1:end]


def parse_text(text: str, source: str = "<string>") -> list[Entry]:
    entries: list[Entry] = []
    section = "default"
    last: Assign | None = None  # the assignment an indented line would continue
    last_quoted = False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        where = f"{source}:{lineno}"
        line = raw.strip()
        if not line or line.startswith("#"):
            last = None
            continue
        if raw[0] in " \t" and last is not None:
            if last_quoted:
                raise ConfigError(f"{where}: a quoted value cannot be continued")
            last = Assign(last.section, last.key, Value(last.value.text + " " + line))
            entries[-1] = last
            continue
        last = None
        if line.startswith("@include? "):
            entries.append(Include(line[len("@include? "):].strip(), optional=True))
        elif line.startswith("@include "):
            entries.append(Include(line[len("@include "):].strip(), optional=False))
        elif line.startswith("@unset "):
            entries.append(Unset(section, line[len("@unset "):].strip()))
        elif line.startswith("[") and line.endswith("]"):
            name, _, parent = line[1:-1].partition(":")
            section = name.strip()
            if not section:
                raise ConfigError(f"{where}: empty section name")
            entries.append(Section(section, parent.strip() or None))
        elif "=" in line:
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not key or "." in key:
                raise ConfigError(f"{where}: invalid key {key!r}")
            last_quoted = value[:1] in ("'", '"')
            if value.startswith('"'):
                v = Value(_double_quoted(value, where))
            elif value.startswith("'"):
                v = Value(_single_quoted(value, where), literal=True)
            else:
                v = Value(value)
            last = Assign(section, key, v)
            entries.append(last)
        else:
            raise ConfigError(f"{where}: cannot parse line: {raw!r}")
    return entries
