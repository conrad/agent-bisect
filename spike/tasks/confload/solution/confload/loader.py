from pathlib import Path

from .errors import ConfigError
from .interp import Config, interpolate_all
from .parser import Assign, Include, parse_text


def load(path: str | Path, env: dict[str, str] | None = None) -> Config:
    return interpolate_all(_load_file(Path(path), frozenset()), env or {})


def _load_file(path: Path, loading: frozenset[Path]) -> Config:
    path = path.resolve()
    if path in loading:
        raise ConfigError(f"include cycle at {path}")
    result: Config = {}
    for entry in parse_text(path.read_text(), str(path)):
        if isinstance(entry, Include):
            included = _load_file(path.parent / entry.path, loading | {path})
            for section, values in included.items():
                result.setdefault(section, {}).update(values)
        elif isinstance(entry, Assign):
            result.setdefault(entry.section, {})[entry.key] = entry.value
    return result
