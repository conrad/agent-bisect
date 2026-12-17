from pathlib import Path

from .errors import ConfigError
from .interp import Config, interpolate
from .parser import Assign, Entry, Include, Section, Unset, Value, parse_text

RawConfig = dict[str, dict[str, Value]]


def load(path: str | Path, env: dict[str, str] | None = None) -> Config:
    raw, parents = merge(_expand(Path(path), frozenset()))
    return interpolate(inherit(raw, parents), env or {})


def _expand(path: Path, loading: frozenset[Path]) -> list[Entry]:
    """The file's entries, with includes expanded in place (docs/format.md, "Includes")."""
    path = path.resolve()
    if path in loading:
        raise ConfigError(f"include cycle at {path}")
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(f"no such config file: {path}") from None
    out: list[Entry] = []
    for entry in parse_text(text, str(path)):
        if isinstance(entry, Include):
            target = path.parent / entry.path
            if entry.optional and not target.exists():
                continue
            out.extend(_expand(target, loading | {path}))
        else:
            out.append(entry)
    return out


def merge(entries: list[Entry]) -> tuple[RawConfig, dict[str, str]]:
    """Apply the entries in order. Returns the sections' own keys, and each section's parent."""
    raw: RawConfig = {}
    parents: dict[str, str] = {}
    for e in entries:
        if isinstance(e, Section):
            raw.setdefault(e.name, {})
            if e.parent is not None:
                parents[e.name] = e.parent
        elif isinstance(e, Assign):
            raw.setdefault(e.section, {})[e.key] = e.value
        elif isinstance(e, Unset):
            raw.get(e.section, {}).pop(e.key, None)
    return raw, parents


def inherit(raw: RawConfig, parents: dict[str, str]) -> RawConfig:
    """Each section's keys, including inherited ones (docs/format.md, "Inheritance")."""
    out: RawConfig = {}

    def effective(name: str, chain: tuple[str, ...]) -> dict[str, Value]:
        if name in out:
            return out[name]
        if name in chain:
            raise ConfigError(f"inheritance cycle: {' -> '.join((*chain, name))}")
        if name not in raw:
            raise ConfigError(f"unknown parent section: {name}")
        values: dict[str, Value] = {}
        parent = parents.get(name)
        if parent is not None:
            values.update(effective(parent, (*chain, name)))
        values.update(raw[name])
        out[name] = values
        return values

    for name in raw:
        effective(name, ())
    return out
