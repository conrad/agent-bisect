"""Typed access to a loaded config. See README.md, "Reading values"."""

from typing import Any

from .errors import ConfigError
from .interp import Config, split_ref

_MISSING: Any = object()
_TRUE = {"true", "yes", "on", "1"}
_FALSE = {"false", "no", "off", "0"}


def _lookup(cfg: Config, path: str) -> str | None:
    section, key = split_ref(path)
    return cfg.get(section, {}).get(key)


def get(cfg: Config, path: str, default: Any = _MISSING) -> Any:
    value = _lookup(cfg, path)
    if value is None:
        if default is _MISSING:
            raise ConfigError(f"missing key: {path}")
        return default
    return value


def get_bool(cfg: Config, path: str, default: Any = _MISSING) -> Any:
    value = _lookup(cfg, path)
    if value is None:
        return get(cfg, path, default)
    word = value.strip().lower()
    if word in _TRUE:
        return True
    if word in _FALSE:
        return False
    raise ConfigError(f"{path}: not a boolean: {value!r}")


def get_int(cfg: Config, path: str, default: Any = _MISSING) -> Any:
    value = _lookup(cfg, path)
    if value is None:
        return get(cfg, path, default)
    try:
        return int(value.strip())
    except ValueError:
        raise ConfigError(f"{path}: not an integer: {value!r}") from None


def get_list(cfg: Config, path: str, default: Any = _MISSING) -> Any:
    value = _lookup(cfg, path)
    if value is None:
        return get(cfg, path, default)
    return [item.strip() for item in value.split(",") if item.strip()]
