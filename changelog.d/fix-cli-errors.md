### Fixed

- A problem that used to end a `claude-cost` command with a long error trace now prints one line and exits with a status code: a negative or out-of-range `--since`, a missing or broken `$EDITOR` for `config edit`, and an unreadable or unwritable config, store or database.
- Pressing Ctrl-C now exits quietly with status 130, and closing a pipe early (for example `claude-cost today | head`) exits with status 141 and no error trace.
