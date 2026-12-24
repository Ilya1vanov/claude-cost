### Added
- `session list`, `project list`, `extensions list`, `drains list` and `spotlight list` take value filters: `--min-FIELD N` and `--max-FIELD N` on their numeric columns, both including the limit (`claude-cost session list --min-cost 5 --max-requests 50`). They choose which rows are listed, before `--sort` and `--top`, and stderr has a `Value filters:` line. `avoidable` is compared by its lower bound.
- A row whose `avg-per-invocation` (`extensions list`) or `avoidable` (`drains list`) is unknown passes no filter on it, and stderr counts such rows; `--include-unknown-avg-per-invocation` and `--include-unknown-avoidable` list them.

### Changed
- `startup list` names four columns by what they hold: `main cost`, `subagent cost`, `sessions loaded` and `sessions used` (were `main`, `subagent`, `loaded`, `used`), also with `--by plugin` and in `startup show`. `--sort` takes `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`, and `--json` rows have `sessions_loaded` and `sessions_used`.

### Deprecated
- `--sort main`, `--sort subagent`, `--sort loaded` and `--sort used` on `startup list` are deprecated; use `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`. The old keys still work, with a notice on stderr, until the next major release.
- `loaded` and `used` in the `--json` rows of `startup list` and `startup show` are deprecated; use `sessions_loaded` and `sessions_used`. The old fields are removed in the next major release.
