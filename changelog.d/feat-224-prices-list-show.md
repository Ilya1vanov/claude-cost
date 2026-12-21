### Added
- `claude-cost prices list` prints the price table with `--sort KEY` and `--order asc|desc`, keeping the web search fee and unpriced models lines; `--json` keeps its shape. stderr echoes `Sort:` and `Model: all`.
- `claude-cost prices show MODEL` prints every dated price row of that exact model id (`--json` too). An unknown id exits 1 and lists similar ids; a model seen in transcripts but unpriced exits 1 with a note on stderr.

### Deprecated
- `claude-cost prices` without a subcommand: use `prices list`. It still works, prints a note on stderr, and is removed in the next major release.
