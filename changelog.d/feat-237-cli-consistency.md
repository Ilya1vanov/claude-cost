### Added
- `claude-cost config list` prints every setting, exactly what bare `config` printed; `config list --json` prints the same array as `config --json`.
- `claude-cost config set KEY VALUE --json` prints `{"name", "value", "source"}` (the typed value), the object `config get --json` prints. `claude-cost ingest --json` prints `{"requests": N}`. Without `--json` both print what they did before.

### Deprecated
- `claude-cost config` without a subcommand still works but prints a note on stderr. Use `claude-cost config list`; the bare form is removed in the next major release.
