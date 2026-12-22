### Changed
- **BREAKING** The finding id `unused-listing` is now `unused-startup-item`, in `drains list`, `drains show`, `--json` and dashboard links. Update scripts and bookmarks: `claude-cost drains show unused-listing` exits 2, and the old `/findings/unused-listing` page is not found; both name the new id.
