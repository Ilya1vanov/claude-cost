### Added
- Every `list` sorts by up to three keys: repeat `--sort`, the first key ranking first, each with an optional `:asc` or `:desc` (`claude-cost startup list --sort uses:asc --sort cost:desc`). stderr shows every key and direction (`Sort: uses asc, cost desc`); `--json` objects with `sort` and `order` describe the first key. A comma, an unknown key or direction, a fourth key or the same key twice exits 2.

### Changed
- **BREAKING** `--order` now works only with a single `--sort` that has no direction, and exits 2 otherwise, including `--order` without `--sort`. Write the direction on the key instead: `--sort cost:asc`. `drains list` has no default sort column: a bare `--order asc` changed nothing, so drop it; a bare `--order desc` reversed the detector order, which no key reproduces, so drop it or choose a key (`--sort avoidable:desc` ranks by avoidable spend).
- **BREAKING** `--sort` given more than once now sorts by every key; before, the last one won.
- **BREAKING** `--sort ""`, and `drains list --sort 'detector order'`, now exit 2; both used to give the default order. Leave `--sort` out instead.

### Deprecated
- `--order` on every `list` is deprecated; use `--sort KEY:asc` or `--sort KEY:desc`.

### Fixed
- `startup list --sort last_loaded` sorts by the day it shows, so rows with the same date are ordered by the next key instead of by the hidden time of day.
- `prices list --sort note` puts rows with a blank note last, in either direction, instead of first.
