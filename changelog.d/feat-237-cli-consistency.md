### Added
- `claude-cost config list` prints every setting, exactly what bare `config` printed; `config list --json` prints the same array as `config --json`.
- `claude-cost config set KEY VALUE --json` prints `{"name", "value", "source"}` (the typed value), the object `config get --json` prints. `claude-cost ingest --json` prints `{"requests": N}`. Without `--json` both print what they did before.
- `update --dry-run` shows the latest Release, its notes and the steps, and `uninstall --dry-run` lists what would be removed and kept (both outcomes, or only the one `--purge` or `--keep-data` picks). Both change nothing and win over `--yes`, `--purge` and `--keep-data`.

### Changed
- A Spotlight name that several Spotlights have now exits 2 and lists their ids (it exited 1); a name that matches nothing still exits 1.
- `spotlight restore` and `spotlight restore-key` do nothing, and exit 0, when there is nothing to undo. `restore-key` still exits 1 for a key no Session carries. The dashboard's repeated restore no longer fails either.
- `spotlight remove` now exits 1 for a session id that is neither known nor Picked, and changes nothing, also for the other ids in the same call.
- `root add` for a folder that is already a Data root reads it again and exits 0; it exits 1 when `--name` or `--desktop-store` differs from the configured root. The dashboard still refuses to add a Data root twice.
- `update` now prints only the installed version on stdout, also when already up to date, and `uninstall` prints nothing there. Release notes, progress and "cancelled" messages moved to stderr.
- `spotlight delete --yes` is described as "don't ask for confirmation", like every other `--yes`.

### Deprecated
- `claude-cost config` without a subcommand still works but prints a note on stderr. Use `claude-cost config list`; the bare form is removed in the next major release.

### Changed
- `--kind` can be repeated on `extensions` and `startup` (`--kind skill --kind mcp`), alone or mixed with commas (`--kind skill,mcp`); each kind counts once, before or after `list`. Before, the last `--kind` won. An unknown kind in any repeat exits 2 and lists the valid kinds.
- `spotlight list --dismissed` with `--sort`, `--order` or `--root` now exits 2 and names the flag to drop, instead of ignoring it.
- Every `--root` help reads "use only this Data root", and the top-level help states once that multi-value flags repeat and only `--kind` takes commas.
