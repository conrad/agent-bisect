import re

from .errors import ConfigError

Config = dict[str, dict[str, str]]

_TOKEN = re.compile(r"\$\$|\$\{([^}]+)\}")


def interpolate_all(cfg: Config, env: dict[str, str]) -> Config:
    return {
        section: {key: _resolve(cfg, env, value, ()) for key, value in values.items()}
        for section, values in cfg.items()
    }


def _resolve(cfg: Config, env: dict[str, str], value: str, stack: tuple[str, ...]) -> str:
    def replace(match: re.Match[str]) -> str:
        ref = match.group(1)
        if ref is None:
            return "$"
        if ref.startswith("env:"):
            name = ref[len("env:"):]
            if name not in env:
                raise ConfigError(f"undefined environment variable: {name}")
            return env[name]
        if ref in stack:
            raise ConfigError(f"reference cycle: {' -> '.join((*stack, ref))}")
        section, _, key = ref.partition(".")
        try:
            raw = cfg[section][key]
        except KeyError:
            raise ConfigError(f"undefined reference: {ref}") from None
        return _resolve(cfg, env, raw, (*stack, ref))

    return _TOKEN.sub(replace, value)
