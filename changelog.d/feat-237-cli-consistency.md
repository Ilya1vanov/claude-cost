### Added
- `spotlight` and `root` commands that change something take `--json`: a Spotlight command prints one object (`id`, `name`, `key`, `kind`, `locked`), a `root` command the object `root list --json` prints. With `--dry-run`, the object also has `"dry_run": true`, and `root remove` adds `requests` (null when the store cannot be read to count them).
- `claude-cost config list` prints every setting, exactly what bare `config` printed; `config list --json` prints the same array as `config --json`.
- `claude-cost config set KEY VALUE --json` prints `{"name", "value", "source"}` (the typed value), the object `config get --json` prints. `claude-cost ingest --json` prints `{"requests": N}`. Without `--json` both print what they did before.
- `update --dry-run` shows the latest Release, its notes and the steps, and `uninstall --dry-run` lists what would be removed and kept (both outcomes, or only the one `--purge` or `--keep-data` picks). Both change nothing and win over `--yes`, `--purge` and `--keep-data`.

### Changed
- `spotlight create|rename|delete|lock|unlock|add|remove|restore|include|exclude|dismiss-key|restore-key` and `root add|rename|remove` print only the changed id (`auto:<KEY>` for an Auto-spotlight; the including Spotlight for `include` and `exclude`) or Data root name on stdout. The sentence saying what changed, and a cancelled `spotlight delete` or `root remove` ("Nothing was changed", "Nothing removed"), now go to stderr. `--dry-run` without `--json` still prints its preview on stdout.
- A Spotlight name that several Spotlights have now exits 2 and lists their ids (it exited 1); a name that matches nothing still exits 1.
- `spotlight restore` and `spotlight restore-key` do nothing, and exit 0, when there is nothing to undo. `restore-key` still exits 1 for a key no Session carries. The dashboard's repeated restore no longer fails either. A dismissal can always be restored, also when its Session's Data root is gone. `restore` says "Nothing to restore" when it changed nothing.
- `spotlight remove` now exits 1 for a session id that is neither known nor Picked, and changes nothing, also for the other ids in the same call.
- `root add` for a folder that is already a Data root reads it again and exits 0; it exits 1 when `--name` or `--desktop-store` differs from the configured root. The dashboard still refuses to add a Data root twice.
- The `[y/N]` confirmation prompt is written to stderr, so redirecting stdout no longer captures it; `spotlight delete` names the Spotlight (`Delete Spotlight Alpha (id sp-...)`).
- `update` now prints only the installed version on stdout, also when already up to date, and `uninstall` prints nothing there. Release notes, progress and "cancelled" messages moved to stderr.
- `spotlight delete --yes` is described as "don't ask for confirmation", like every other `--yes`.
- The top-level help and the help of every noun (`spotlight`, `root`, `drains`, ...) end with 2 to 4 examples. Usage lines name positionals after what they are (`spotlight`, `session`, `root`, `key`, `model`, `new_name`, `text`, `path`); every command line that worked before still works.
- `spotlight search` and `spotlight add` help show how to pipe ids from `search --json` through `jq` and `xargs` into `add`; `spotlight remove` and `spotlight delete` point at each other.
- `--kind` can be repeated on `extensions` and `startup` (`--kind skill --kind mcp`), alone or mixed with commas (`--kind skill,mcp`); each kind counts once, before or after `list`. Before, the last `--kind` won. An unknown kind in any repeat exits 2 and lists the valid kinds.
- `spotlight list --dismissed` with `--sort`, `--order` or `--root` now exits 2 and names the flag to drop, instead of ignoring it.
- Every `--root` help reads "use only this Data root", and the top-level help states once that multi-value flags repeat and only `--kind` takes commas.

### Deprecated
- `claude-cost config` without a subcommand still works but prints a note on stderr. Use `claude-cost config list`; the bare form is removed in the next major release.
