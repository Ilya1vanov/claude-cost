### Added
- `claude-cost startup list` prints the same table as `startup`, and adds `--sort KEY` and `--order asc|desc`. KEY is a column name (`kind`, `name`, `tokens`, `cost`, `main`, `subagent`, `loaded`, `used`, `uses`, `last loaded`); numbers sort high to low and text A to Z unless `--order` says otherwise, and sorting happens before `--top`/`--all`. An unknown key exits 2 and lists the valid ones.
- `startup list` prints its filters on stderr, defaults included: `Period: <start> to <end> (<preset>)`, `Kinds: all`, `Sort: cost desc` and `Data roots: …`. With `--json`, `kinds`, `sort` and `order` sit next to `period`. The cut-list, empty-Period and unaccounted-tokens notes stay on stderr.

### Deprecated
- `claude-cost startup` without `list` still works but prints a note on stderr. Use `claude-cost startup list`; the bare form is removed in the next major release.
