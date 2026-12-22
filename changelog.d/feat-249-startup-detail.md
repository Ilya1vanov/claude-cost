### Added
- `claude-cost startup show mcp/<server>` lists each tool's uses in the Period and its last use in all history, so you can find the tools to deny. `startup show --json` and `startup list --json` give them as `uses` and `last_used` in an MCP server's `tools`. Where the transcript of an older call is gone, its tool is unknown, and a tool of that server with no use that can be told shows `—` (`null`) instead of 0. Run `claude-cost ingest` once after the update: it reads your transcripts again to name the stored calls.

### Changed
- `show --by branch` on `startup`, `extensions`, `drains`, `session` and `project` leaves out the `(none)` row (Requests with no branch recorded) by default, in `--json` too. stderr gives its cost and Requests, `--include-none` prints it again, and shares stay shares of the full total.
