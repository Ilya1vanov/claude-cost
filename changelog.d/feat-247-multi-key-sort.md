### Added
- Every `list` sorts by up to three keys: repeat `--sort`, the first key ranking first, each with an optional `:asc` or `:desc` (`claude-cost startup list --sort uses:asc --sort cost:desc`). stderr shows every key and direction (`Sort: uses asc, cost desc`); `--json` objects with `sort` and `order` describe the first key. A comma, an unknown key or direction, a fourth key or the same key twice exits 2.

### Changed
- **BREAKING** `--order` now works only with a single `--sort` that has no direction, and exits 2 otherwise, including `--order` without `--sort`. Write the direction on the key instead: `--sort cost:asc`.
- **BREAKING** `--sort` given more than once now sorts by every key; before, the last one won.
