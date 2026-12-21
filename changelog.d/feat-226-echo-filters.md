### Added
- `today`, `week` and `compact` print the filters they used on stderr: `Period: <day>` (`today`), `Period: <start> to <end> vs Baseline <start> to <end>` (`week`) or `Period: all time` (`compact`), then `Data roots: …`. stdout and `--json` are unchanged.

### Changed
- The `Data roots:` line is printed on stderr by every command that reads data, even with one Data root; it used to appear only with two or more.
