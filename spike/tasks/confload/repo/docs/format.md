# File format

```
# comment lines start with '#'; blank lines are ignored
top = value
[db]
host = localhost
url = postgres://${db.host}/app
motd = "Welcome!\n"
pattern = '${not interpolated}'
long = first part
    second part
@include common.conf
@include? local.conf
[db.replica : db]
host = replica.local
@unset motd
```

## Lines

- `[name]` starts a section; `[name : parent]` starts a section that inherits from
  `parent` (see "Inheritance"). Whitespace around the name and the colon is ignored.
  A section may be started more than once; its keys accumulate. Keys that come before
  any section header go in the `default` section.
- `key = value` sets a key in the current section. Whitespace around the key and the
  value is stripped. Keys may not contain `.` (a key with a dot raises `ConfigError`).
  An inline `#` in an unquoted value is **not** a comment; it's part of the value.
- **Continuation.** A line that begins with a space or tab and directly follows a
  `key = value` line (or another continuation line) continues that value: its
  stripped text is appended to the value with a single space between. A blank line or
  comment line ends the value. An indented line that follows anything else is parsed
  as an ordinary line.
- `@include <path>` and `@include? <path>`: see "Includes".
- `@unset <key>` removes `key` from the current section, at that point in the merge
  order. Unsetting a key that isn't set does nothing.
- Any other line raises `ConfigError`, with the file name and line number in the
  message.

## Quoted values

- A value that starts with `"` is **double-quoted**. The value is the text up to the
  closing `"`, with these escapes: `\"` (quote), `\\` (backslash), `\n` (newline) and
  `\t` (tab). Any other backslash sequence raises `ConfigError`. Double-quoted values
  are interpolated like unquoted ones.
- A value that starts with `'` is **single-quoted** and literal: the text up to the
  next `'`, with no escapes and **no interpolation**, ever. When another key
  references it, the reference is replaced by the literal text unchanged.
- For both, anything other than whitespace after the closing quote, or a missing
  closing quote, raises `ConfigError`.
- A quoted value can't be continued: an indented line right after one raises
  `ConfigError`.

## Includes

- `@include <path>` loads another file as if its lines were at that point. A relative
  path is resolved from the **directory of the file containing the `@include`**, not
  the current working directory.
- The included file starts in the `default` section. After the include, the current
  section is again whatever it was before the `@include` line.
- If the file doesn't exist, `@include` raises `ConfigError`. `@include?` is the same,
  except that a missing file is silently skipped.
- Including a file that is already being loaded (directly or indirectly) raises
  `ConfigError`.

## Merging

Everything is applied in file order, with included files expanded in place. A later
assignment to the same `section.key` replaces an earlier one, so keys set after an
`@include` override the included values, and included values override keys set before
the `@include`.

## Inheritance

`[child : parent]` makes `child` inherit every key of `parent` that `child` doesn't set
itself. Inheritance is resolved **after** all files are merged, so `child` also
inherits keys that `parent` gets later in the files. It is transitive: if `parent`
inherits from `grandparent`, `child` gets `grandparent`'s keys too (nearest section
wins). `@unset` removes only a key the section sets itself; an inherited key is still
inherited.

A parent that is never declared or given a key raises `ConfigError`, and so does an
inheritance cycle (`[a : b]` and `[b : a]`).
