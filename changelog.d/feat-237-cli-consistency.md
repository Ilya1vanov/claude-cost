### Added
- `update --dry-run` shows the latest Release, its notes and the steps, and `uninstall --dry-run` lists what would be removed and kept (both outcomes, or only the one `--purge` or `--keep-data` picks). Both change nothing and win over `--yes`, `--purge` and `--keep-data`.

### Changed
- `update` now prints only the installed version on stdout, also when already up to date, and `uninstall` prints nothing there. Release notes, progress and "cancelled" messages moved to stderr.
- `spotlight delete --yes` is described as "don't ask for confirmation", like every other `--yes`.
