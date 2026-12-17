# confload

Loads INI-style config files with includes and interpolation.

## File format

```
# comments start with '#'; blank lines are ignored
top = value            # keys before any section go in the "default" section
[db]
host = localhost
url = postgres://${db.host}/app
@include common.conf
```

- `[name]` starts a section. `key = value` sets a key; whitespace around the key and
  value is stripped. Inline `#` is *not* a comment; it's part of the value.
- `@include <path>` loads another file at that point. A relative path is resolved
  relative to the directory of the file containing the `@include`, not the current
  working directory. Including a file that is already being loaded (directly or
  indirectly) raises `ConfigError`.
- A line that is none of the above raises `ConfigError`.

## Merging

Entries are applied in file order, with included files expanded in place. A later
assignment to the same `section.key` replaces an earlier one, so keys set after an
`@include` override the included values, and included values override keys set before
the `@include`. After an include, the current section is again whatever it was before
the `@include` line.

## Interpolation

Interpolation happens **once, after all files are merged**, so references always see
final values (an included file may refer to keys that the including file sets).

- `${section.key}` is replaced by that key's final (interpolated) value.
- `${env:NAME}` is replaced by `env[NAME]` from the `env` mapping passed to `load`.
- `$$` is a literal `$` and is never treated as the start of a reference.
- A reference to a missing key or env var raises `ConfigError`, and so does a
  reference cycle (for example `a = ${s.b}`, `b = ${s.a}`).

## API

`load(path, env=None) -> dict[str, dict[str, str]]` returns the merged, interpolated
config as `{section: {key: value}}`. `ConfigError` is in `confload.errors`.
