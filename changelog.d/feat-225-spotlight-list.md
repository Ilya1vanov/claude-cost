### Added
- `claude-cost spotlight list` prints an aligned table (id, name, key, kind, locked, total, sessions, includes), costliest first, with `--sort KEY` and `--order asc|desc`. An unknown key exits 2 and lists the valid ones. stderr echoes `Period: all time`, `Sort: total desc` and `Data roots: …`, even with one Data root.

### Changed
- `spotlight list` text output is now a table with a header row, not one sentence per Spotlight. `--json` keeps its shape, and `--dismissed` is unchanged.
