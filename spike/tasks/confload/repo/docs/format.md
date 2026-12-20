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

A line `[name]` starts a section and `[name : parent]` starts a section with a parent
(see Inheritance); whitespace around the names and the colon doesn't matter. Starting a
section again adds to it. Keys before the first header belong to the `default` section.

A line `key = value` sets a key in the current section, with the key and value
stripped. A key containing `.` is a `ConfigError`. Unquoted values are taken as written,
`#` characters included.

An indented line (leading space or tab) directly after an unquoted `key = value` line,
or after another such continuation, extends that value: its stripped text is joined on
with one space. Blank and comment lines end a continuation. Indented lines in any other
position are ordinary lines. Quoted values have no continuations; an indented line after
one is a `ConfigError`.

`@include <path>`, `@include? <path>` and `@unset <key>` are described below. Any other
line is a `ConfigError` whose message gives the file name and line number.

## Quoted values

A value beginning with `"` runs to the closing `"` and supports the escapes `\"`,
`\\`, `\n` and `\t`; other backslash sequences are errors. It is interpolated like an
unquoted value.

A value beginning with `'` runs to the next `'` and is taken literally: no escapes, and
no interpolation either in the value itself or where another value refers to it.

A quoted value must have its closing quote and nothing but whitespace after it;
otherwise it is a `ConfigError`.

## Includes

`@include <path>` reads another file in place of the line. Relative paths are relative
to the directory of the file that has the `@include` line. The included file's lines
start in the `default` section, and the including file continues in the section it was
in.

A missing file is a `ConfigError` for `@include` and is ignored for `@include?`. A file
that includes itself, directly or through other files, is a `ConfigError`.

## Merging and @unset

The files are applied as one sequence of lines, includes expanded in place. Setting a
section.key that is already set replaces the earlier value. `@unset <key>` removes the
key from the current section at that point in the sequence, if it is set.

## Inheritance

A section with a parent has, in addition to its own keys, every key of the parent
(after the parent's own inheritance) that it doesn't set itself. This is resolved on the
fully merged config. An `@unset` in the child affects only the child's own keys.

Naming a parent that never appears in the files is a `ConfigError`, as is a chain of
parents that loops back on itself.
