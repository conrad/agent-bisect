# Interpolation

Interpolation happens **once, after all files are merged and inheritance is
resolved**, so references always see final values: an included file may refer to keys
the including file sets, and a later override is seen by every reference to it.

Inside an unquoted or double-quoted value:

- `${section.key}` is replaced by that key's final, interpolated value. As in
  `get`, the key is whatever follows the **last** dot.
- `${key}`, with no dot, refers to `key` in the **section the value belongs to**. For an
  inherited value, that is the section that inherits it, not the section it came from:

  ```
  [base]
  host = base.local
  url = http://${host}/
  [prod : base]
  host = prod.local
  ```

  gives `prod.url == "http://prod.local/"` and `base.url == "http://base.local/"`.
- `${env:NAME}` is replaced by `env[NAME]`. A name that isn't in `env` raises
  `ConfigError`.
- `${env:NAME:-fallback}` is replaced by `env[NAME]` if it is set **and not empty**,
  and by `fallback` otherwise (like the shell's `:-`). The fallback is literal text.
- `$$` is a literal `$`, and is never the start of a reference: `$${a}` gives `${a}`.
- A `$` followed by anything else is kept as is.

Errors, all `ConfigError`:

- a reference to a section or key that doesn't exist,
- a reference cycle, such as `a = ${b}` and `b = ${a}`, or a key that refers to
  itself.
