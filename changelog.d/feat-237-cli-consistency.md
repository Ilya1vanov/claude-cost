### Added
- `spotlight` and `root` commands that change something take `--json`: a Spotlight command prints one object (`id`, `name`, `key`, `kind`, `locked`), a `root` command the object `root list --json` prints. With `--dry-run`, the object also has `"dry_run": true`, and `root remove` adds `requests` (null when the store cannot be read to count them).
- `claude-cost config list` prints every setting, exactly what bare `config` printed; `config list --json` prints the same array as `config --json`.
- `claude-cost config set KEY VALUE --json` prints `{"name", "value", "source"}` (the typed value), the object `config get --json` prints. `claude-cost ingest --json` prints `{"requests": N}`. Without `--json` both print what they did before.

### Changed
- `spotlight create|rename|delete|lock|unlock|add|remove|restore|include|exclude|dismiss-key|restore-key` and `root add|rename|remove` print only the changed id (`auto:<KEY>` for an Auto-spotlight; the including Spotlight for `include` and `exclude`) or Data root name on stdout. The sentence saying what changed, and a cancelled `spotlight delete` or `root remove` ("Nothing was changed", "Nothing removed"), now go to stderr. `--dry-run` without `--json` still prints its preview on stdout.
- A Spotlight name that several Spotlights have now exits 2 and lists their ids (it exited 1); a name that matches nothing still exits 1.
- `spotlight restore` and `spotlight restore-key` do nothing, and exit 0, when there is nothing to undo. `restore-key` still exits 1 for a key no Session carries. The dashboard's repeated restore no longer fails either.
- `spotlight remove` now exits 1 for a session id that is neither known nor Picked, and changes nothing, also for the other ids in the same call.
- `root add` for a folder that is already a Data root reads it again and exits 0; it exits 1 when `--name` or `--desktop-store` differs from the configured root. The dashboard still refuses to add a Data root twice.

### Deprecated
- `claude-cost config` without a subcommand still works but prints a note on stderr. Use `claude-cost config list`; the bare form is removed in the next major release.
