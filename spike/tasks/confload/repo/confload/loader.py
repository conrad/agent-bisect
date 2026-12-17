from pathlib import Path

from .errors import ConfigError
from .interp import Config, interpolate_all
from .parser import Assign, Include, parse_text


def load(path: str | Path, env: dict[str, str] | None = None) -> Config:
    return _load_file(Path(path), env or {}, frozenset())


def _load_file(path: Path, env: dict[str, str], loading: frozenset[Path]) -> Config:
    path = path.resolve()
    if path in loading:
        raise ConfigError(f"include cycle at {path}")
    result: Config = {}
    for entry in parse_text(path.read_text(), str(path)):
        if isinstance(entry, Include):
            included = _load_file(Path(entry.path), env, loading | {path})
            for section, values in included.items():
                result.setdefault(section, {}).update(values)
        elif isinstance(entry, Assign):
            result.setdefault(entry.section, {})[entry.key] = entry.value
    return interpolate_all(result, env)
