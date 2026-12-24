### Added
- `session list` and `session show` give each Session's `main peak context`: the largest context of any one of its own Requests in the Period, without Subagents and Advisor calls (`main_peak_context` in `--json` and `--sort`). `session list` filters on it (`claude-cost session list --min-main-peak-context 200k --sort main_peak_context`); a Session with none passes no limit unless `--include-unknown-main-peak-context` is given.
- `session list`, `project list`, `extensions list`, `drains list` and `spotlight list` take value filters: `--min-FIELD N` and `--max-FIELD N` on their numeric columns, both including the limit (`claude-cost session list --min-cost 5 --max-requests 50`). They choose which rows are listed, before `--sort` and `--top`, and stderr has a `Value filters:` line. `avoidable` is compared by its lower bound.
- `startup list` takes value filters too, also with `--by plugin`: on `tokens` (`1500`, `1.5k`, `1M`), `cost`, `main-cost`, `subagent-cost`, `sessions-loaded`, `sessions-used`, `uses` and, only with `--by plugin`, `items` (`claude-cost startup list --since 30d --min-tokens 100 --max-uses 9 --include-unknown-uses`). `--include-unknown-uses` and `--include-unknown-sessions-used` list the items whose use cannot be seen. `--json` has `value_filters`, and with a filter `items_total` and `plugins_total` count the rows that pass.
- A row whose `avg-per-invocation` (`extensions list`) or `avoidable` (`drains list`) is unknown passes no filter on it, and stderr counts such rows; `--include-unknown-avg-per-invocation` and `--include-unknown-avoidable` list them.

### Changed
- `startup list` names four columns by what they hold: `main cost`, `subagent cost`, `sessions loaded` and `sessions used` (were `main`, `subagent`, `loaded`, `used`), also with `--by plugin` and in `startup show`. `--sort` takes `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`, and `--json` rows have `sessions_loaded` and `sessions_used`. The `Sort:` line and `sort` in `--json` give the new key, also when an old one is passed.

### Deprecated
- `--sort main` on `startup list` is deprecated; use `--sort main_cost`. The old key still works, with a notice on stderr, until the next major release.
- `--sort subagent` on `startup list` is deprecated; use `--sort subagent_cost`. The old key still works, with a notice on stderr, until the next major release.
- `--sort loaded` on `startup list` is deprecated; use `--sort sessions_loaded`. The old key still works, with a notice on stderr, until the next major release.
- `--sort used` on `startup list` is deprecated; use `--sort sessions_used`. The old key still works, with a notice on stderr, until the next major release.
- `loaded` in the `--json` rows of `startup list` and `startup show` is deprecated; use `sessions_loaded`. The old field is removed in the next major release.
- `used` in the `--json` rows of `startup list` and `startup show` is deprecated; use `sessions_used`. The old field is removed in the next major release.
