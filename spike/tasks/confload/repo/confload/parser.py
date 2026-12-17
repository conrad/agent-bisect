from dataclasses import dataclass

from .errors import ConfigError


@dataclass(frozen=True)
class Include:
    path: str


@dataclass(frozen=True)
class Assign:
    section: str
    key: str
    value: str


@dataclass(frozen=True)
class Section:
    name: str


Entry = Include | Assign | Section


def parse_text(text: str, source: str = "<string>") -> list[Entry]:
    entries: list[Entry] = []
    section = "default"
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("@include "):
            entries.append(Include(line[len("@include "):].strip()))
        elif line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            entries.append(Section(section))
        elif "=" in line:
            key, _, value = line.partition("=")
            entries.append(Assign(section, key.strip(), value.strip()))
        else:
            raise ConfigError(f"{source}:{lineno}: cannot parse line: {raw!r}")
    return entries
