### Added
- `claude-cost extensions list` prints the same table as `extensions`, and adds `--sort KEY` and `--order asc|desc`. KEY is a column name (`kind`, `name`, `cost`, `requests`, `share`, `invocations`, `avg_per_invocation`; the JSON key stands in for a header with a slash); numbers sort high to low and text A to Z unless `--order` says otherwise, and sorting happens before `--top`. An unknown key exits 2 and lists the valid ones.
- `extensions list` prints the filters it used on stderr, defaults included: `Period: <start> to <end> (<preset>)`, `Kinds: all`, `Sort: cost desc` and `Data roots: …` (even with one Data root). stdout and `--json` are unchanged.

### Deprecated
- `claude-cost extensions` without `list` still works but prints a note on stderr, then its `Period:`, `Kinds:` and `Data roots:` lines like `list`. Use `claude-cost extensions list`; the bare form is removed in the next major release.
