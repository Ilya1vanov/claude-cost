### Removed
- `--order` on every `list`: write the direction on the key, `--sort KEY:asc` or `--sort KEY:desc`. It exits 2 and says so. `drains list` has no default sort column: drop a bare `--order asc`, which changed nothing. A bare `--order desc` reversed the detector order, which no key reproduces, so drop it or choose a key (`--sort avoidable:desc` ranks by avoidable spend).

### Changed
- **BREAKING** `startup list --json`, with or without `--by plugin`, lists every sort key in `sort`, the default one included, and no longer has `order`. Before: `"sort": "uses", "order": "asc"`. Now: `"sort": [{"key": "uses", "direction": "asc"}]`.
