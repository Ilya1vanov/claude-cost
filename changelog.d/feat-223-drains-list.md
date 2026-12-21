### Added
- `drains list` prints one table of Drains then Opportunities without their details (id, kind, title, attributed, avoidable, requests, sessions), and `drains show <id>` prints one finding with its formula, detail and rows. `list` takes `--sort KEY` (`--sort avoidable` ranks by the lower bound), `--order` and `--top`. Both exit 1 and list similar ids for an unknown id.
- `drains list` takes `--period` and `--until` next to `--since`. It still counts all time by default, and `--until` alone means everything up to that day. stderr now starts with `Period:` (`all time` by default) and `Data roots:`. `--period` together with `--since` or `--until` exits 2. `drains show` takes the same Period flags, and `drains --since 7d show ID` keeps the parent's `--since`. Without `--sort`, `list` keeps detector order and stderr says `Sort: detector order`; `--sort kind` sorts by that column.

### Deprecated
- `claude-cost drains` with no subcommand: use `drains list` or `drains show <id>`. It prints a note on stderr, then `Period:` and `Data roots:` like `list`, and is removed in the next major release.
