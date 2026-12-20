### Changed

- MCP result cost now rises on newer models (Claude 4.7 and later), by up to about 44%. Tool results hold more code, paths and numbers, which the newer tokenizer splits into more tokens, so a result is now sized at about 2.5 characters per token instead of 3.6. Older models keep 3.6. Each request uses the rate of its own model, so a session that changes model is sized right on both sides. Nothing about your usage changed. MCP result cost amounts are estimates and now show a leading `~` in `claude-cost extensions`, the Top extensions card and Explore; `--json` keeps plain numbers.
- The first run after updating re-reads your transcripts once, by itself.
