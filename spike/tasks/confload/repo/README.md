# confload

Loads INI-style config files with includes, section inheritance and interpolation, and
reads typed values from the result.

```python
from confload import get_bool, get_int, get_list, load

cfg = load("app.conf", env={"HOME": "/home/me"})
cfg["db"]["host"]                      # every value is a str
get_int(cfg, "db.port")                # 5432
get_bool(cfg, "app.debug", False)      # default when the key is missing
get_list(cfg, "app.admins")            # ['ann', 'bob']
```

The specification is this file plus two documents, all equally binding:

- [`docs/format.md`](docs/format.md): the file syntax, includes, how files are merged,
  `@unset`, and section inheritance.
- [`docs/interpolation.md`](docs/interpolation.md): `${...}` references.

## Loading

`load(path, env=None) -> dict[str, dict[str, str]]` returns the final config as
`{section: {key: value}}`, after includes, merging, inheritance and interpolation, in
that order. `env` is the mapping used for `${env:...}` references (an empty mapping if
`None`; the process environment is never read). Every section that was declared or had
a key set appears in the result, even if it ends up empty.

Every problem with the files (syntax, missing files, cycles, bad references) raises
`confload.ConfigError`. No other exception type may escape `load`.

## Reading values

Each getter takes the config returned by `load`, a **path** naming a key, and an
optional `default`. The path is `section.key`. Section names may contain dots and keys
may not, so the key is whatever follows the **last** dot: `db.replica.host` is key
`host` in section `db.replica`. If the key is missing, the getter returns `default` if
one was given and raises `ConfigError` if not. The default is returned as is, without
conversion.

- `get(cfg, path, default)` returns the string.
- `get_bool(cfg, path, default)`: `true`, `yes`, `on` and `1` are `True`; `false`, `no`,
  `off` and `0` are `False`. Case doesn't matter (`TRUE`, `Yes`), and surrounding
  whitespace is ignored. Anything else raises `ConfigError`.
- `get_int(cfg, path, default)` converts with Python's `int()` after stripping
  whitespace. A value `int()` can't convert raises `ConfigError`.
- `get_list(cfg, path, default)` splits the value on commas, strips whitespace from
  each item, and drops empty items: `" a, ,b,"` is `["a", "b"]`.
