"""Interpolation, done once after merging and inheritance. See docs/interpolation.md."""

import re

from .errors import ConfigError
from .parser import Value

Config = dict[str, dict[str, str]]

_TOKEN = re.compile(r"\$\$|\$\{([^}]*)\}")


def split_ref(ref: str) -> tuple[str, str]:
    """'a.b.c' -> ('a.b', 'c'): section names may contain dots, keys may not."""
    section, _, key = ref.rpartition(".")
    return section, key


def interpolate(cfg: dict[str, dict[str, Value]], env: dict[str, str]) -> Config:
    done: dict[tuple[str, str], str] = {}

    def value_of(section: str, key: str, stack: tuple[tuple[str, str], ...]) -> str:
        if (section, key) in done:
            return done[(section, key)]
        try:
            v = cfg[section][key]
        except KeyError:
            raise ConfigError(f"undefined reference: {section}.{key}") from None
        if v.literal:
            result = v.text
        else:
            result = expand(v.text, section, (*stack, (section, key)))
        done[(section, key)] = result
        return result

    def expand(text: str, section: str, stack: tuple[tuple[str, str], ...]) -> str:
        def replace(m: re.Match[str]) -> str:
            ref = m.group(1)
            if ref is None:
                return "$"
            if ref.startswith("env:"):
                return env_value(ref[len("env:"):])
            if "." in ref:
                target = split_ref(ref)
            else:
                target = (section, ref)
            if target in stack:
                names = [f"{s}.{k}" for s, k in (*stack, target)]
                raise ConfigError(f"reference cycle: {' -> '.join(names)}")
            return value_of(*target, stack)

        return _TOKEN.sub(replace, text)

    def env_value(spec: str) -> str:
        name, sep, fallback = spec.partition(":-")
        value = env.get(name, "")
        if value:
            return value
        if sep:
            return fallback
        if name in env:
            return value
        raise ConfigError(f"undefined environment variable: {name}")

    return {s: {k: value_of(s, k, ()) for k in values} for s, values in cfg.items()}
