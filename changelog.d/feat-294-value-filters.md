### Changed
- `startup list` names four columns by what they hold: `main cost`, `subagent cost`, `sessions loaded` and `sessions used` (were `main`, `subagent`, `loaded`, `used`), also with `--by plugin` and in `startup show`. `--sort` takes `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`, and `--json` rows have `sessions_loaded` and `sessions_used`.

### Deprecated
- `--sort main`, `--sort subagent`, `--sort loaded` and `--sort used` on `startup list` are deprecated; use `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`. The old keys still work, with a notice on stderr, until the next major release.
- `loaded` and `used` in the `--json` rows of `startup list` and `startup show` are deprecated; use `sessions_loaded` and `sessions_used`. The old fields are removed in the next major release.
