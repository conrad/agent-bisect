# Interpolation

Interpolation runs on the final merged and inherited config, so a reference sees the
final value of what it names, wherever that value was set. It applies to unquoted and
double-quoted values.

- `${section.key}` is the referenced key's interpolated value, with the path split at its
  final dot as in the getters.
- `${key}` names a key in the section that the value is being resolved for. A value that
  a section inherits is resolved for the inheriting section.
- `${env:NAME}` is `env[NAME]`; an undefined name is a `ConfigError`.
- `${env:NAME:-fallback}` behaves like the shell's `${NAME:-fallback}`; the fallback is
  literal text.
- `$$` is an escaped `$` and doesn't start a reference. Any other `$` is literal.

A reference to a missing section or key is a `ConfigError`, as is any chain of
references that leads back to a value already being resolved.
