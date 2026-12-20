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

The specification is this file plus docs/format.md (syntax, includes, merging, @unset
and inheritance) and docs/interpolation.md (`${...}` references). All three are equally
binding.

## Loading

`load(path, env=None)` returns the config as `{section: {key: value}}` with string values.
Includes and merging come first, then inheritance, then interpolation. env supplies the
`${env:...}` references; when it is None, no environment variables are defined (the
process environment is not consulted). Sections that were declared or given keys are
present in the result even if empty.

Any problem with the configuration, including missing files, cycles and bad references,
is reported by raising `confload.ConfigError`, and load raises nothing else.

## Reading values

The getters take the loaded config, a path of the form section.key, and an optional
default. Section names can contain dots and key names cannot, so the path splits at its
final dot. A missing key gives the default unchanged, or raises `ConfigError` when no
default was passed.

- `get(cfg, path, default)` returns the string.
- `get_bool(cfg, path, default)` accepts true/yes/on/1 and false/no/off/0 in any letter
  case, ignoring surrounding whitespace, and raises `ConfigError` for anything else.
- `get_int(cfg, path, default)` returns `int()` of the stripped value and raises
  `ConfigError` when that conversion fails.
- `get_list(cfg, path, default)` returns the comma-separated items, each stripped, with
  empty items left out.
