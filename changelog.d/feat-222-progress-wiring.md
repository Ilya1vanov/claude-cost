### Added
- Slow steps now show progress on stderr: `drains` advances once per detector, `startup` and `extensions` show a spinner while they work, and `update` shows its download and install and its data upgrade. `serve` and `root add` already showed the ingest. stdout is unchanged, and a quick run shows nothing.
