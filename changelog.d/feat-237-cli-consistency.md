### Changed
- A Spotlight name that several Spotlights have now exits 2 and lists their ids (it exited 1); a name that matches nothing still exits 1.
- `spotlight restore` and `spotlight restore-key` do nothing, and exit 0, when there is nothing to undo. `restore-key` still exits 1 for a key no Session carries. The dashboard's repeated restore no longer fails either.
- `spotlight remove` now exits 1 for a session id that is neither known nor Picked, and changes nothing, also for the other ids in the same call.
- `root add` for a folder that is already a Data root reads it again and exits 0; it exits 1 when `--name` or `--desktop-store` differs from the configured root. The dashboard still refuses to add a Data root twice.
