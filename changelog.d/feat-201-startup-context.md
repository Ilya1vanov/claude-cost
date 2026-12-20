### Changed

- MCP result cost now rises on newer models (Claude 4.7 and later), by up to about 44%. Tool results hold more code, paths and numbers, which the newer tokenizer splits into more tokens, so a result is now sized at about 2.5 characters per token instead of 3.6. Older models keep 3.6. Each request uses the rate of its own model, so a session that changes model is sized right on both sides. Nothing about your usage changed. MCP result cost amounts are estimates and now show a leading `~` in `claude-cost extensions`, the Top extensions card and Explore; `--json` keeps plain numbers.
- The first run after updating re-reads your transcripts once, by itself.

### Added

- `claude-cost startup` lists what each session and Subagent starts with, so far the system prompt, each built-in tool, each MCP server as one row (its instructions, the tool definitions loaded at startup and the names of its deferred tools; `--json` lists its tools), each skill and agent in the listings, each instruction or memory file, and the remaining reminders as one row, with estimated tokens per start and what having them loaded cost in a Period. It shows 30 rows by default (`--top N`, `--all`), narrows with `--kind`, and has `--json`. Figures that depend on a token estimate show a leading `~`. After the rows it shows the Unaccounted tokens: what a start's first request billed that no item or prompt explains (a start whose first request called the advisor is left out).
