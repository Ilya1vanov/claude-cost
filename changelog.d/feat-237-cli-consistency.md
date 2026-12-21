### Added
- `claude-cost config list` prints every setting, exactly what bare `config` printed; `config list --json` prints the same array as `config --json`.
- `claude-cost config set KEY VALUE --json` prints `{"name", "value", "source"}` (the typed value), the object `config get --json` prints. `claude-cost ingest --json` prints `{"requests": N}`. Without `--json` both print what they did before.

### Deprecated
- `claude-cost config` without a subcommand still works but prints a note on stderr. Use `claude-cost config list`; the bare form is removed in the next major release.

### Changed
- `--kind` can be repeated on `extensions` and `startup` (`--kind skill --kind mcp`), alone or mixed with commas (`--kind skill,mcp`); each kind counts once, before or after `list`. Before, the last `--kind` won. An unknown kind in any repeat exits 2 and lists the valid kinds.
- `spotlight list --dismissed` with `--sort`, `--order` or `--root` now exits 2 and names the flag to drop, instead of ignoring it.
- Every `--root` help reads "use only this Data root", and the top-level help states once that multi-value flags repeat and only `--kind` takes commas.
