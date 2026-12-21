### Added
- `extensions show NAME --by session` lists the top Sessions behind an Extension (id, name, cost, requests, share), taken from the dashboard's Sessions listing; `--json` adds each Session's `name`.
- `drains show ID --by DIM` splits a finding's attributed spend by `root`, `project`, `date`, `model`, `subagent`, `branch`, `surface`, `component` or `session`.
- `drains show` takes `--since DATE|Nd` and `--until DATE` like `drains list`.

### Changed
- `drains list` and `drains show` exit 2 when `--until` is a date after today.
