### Changed
- **BREAKING** `show --by project` (on `session`, `startup`, `extensions` and `drains`) prints each Project by the name `project list` prints, which `--project` takes, instead of the encoded folder name. In `--json`, `project` is now that name and the new `key` field holds the encoded folder name: scripts that read `project` for the encoded name should read `key`.
