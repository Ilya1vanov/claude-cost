### Added
- Every `list` sorts by up to three keys: repeat `--sort`, the first key ranking first, each with an optional `:asc` or `:desc` (`claude-cost startup list --sort uses:asc --sort cost:desc`). stderr shows every key and direction (`Sort: uses asc, cost desc`); A comma, an unknown key or direction, a fourth key or the same key twice exits 2.

### Changed
- **BREAKING** `--sort` given more than once now sorts by every key; before, the last one won.
- **BREAKING** `--sort ""`, and `drains list --sort 'detector order'`, now exit 2; both used to give the default order. Leave `--sort` out instead.

### Deprecated
- `--order` on every `list` is deprecated; use `--sort KEY:asc` or `--sort KEY:desc`.

### Fixed
- `startup list --sort last_loaded` sorts by the day it shows, so rows with the same date are ordered by the next key instead of by the hidden time of day.
- `prices list --sort note` puts rows with a blank note last, in either direction, instead of first.
