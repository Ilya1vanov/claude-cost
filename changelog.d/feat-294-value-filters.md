### Added
- `session list` and `project list` take value filters: `--min-FIELD N` and `--max-FIELD N` on `cost`, `requests` and `share`, and on `sessions` for Projects, both including the limit (`claude-cost session list --min-cost 5 --max-requests 50`). They choose which rows are listed, before `--sort` and `--top`, and stderr has a `Value filters:` line.

### Changed
- `startup list` names four columns by what they hold: `main cost`, `subagent cost`, `sessions loaded` and `sessions used` (were `main`, `subagent`, `loaded`, `used`), also with `--by plugin` and in `startup show`. `--sort` takes `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`, and `--json` rows have `sessions_loaded` and `sessions_used`.

### Deprecated
- `--sort main`, `--sort subagent`, `--sort loaded` and `--sort used` on `startup list` are deprecated; use `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`. The old keys still work, with a notice on stderr, until the next major release.
- `loaded` and `used` in the `--json` rows of `startup list` and `startup show` are deprecated; use `sessions_loaded` and `sessions_used`. The old fields are removed in the next major release.
