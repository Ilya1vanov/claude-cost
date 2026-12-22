### Added
- `claude-cost startup list --by plugin` prints one row per Plugin with everything it loads (skills, agents and MCP servers), so you can weigh turning it off as one decision. Items of no Plugin are the `(none)` row, printed with `--include-none`. Text that a Plugin's hooks add at the start is not counted.
- `claude-cost startup show mcp/<server>` lists each tool's uses in the Period and its last use in all history, so you can find the tools to deny. `startup show --json` and `startup list --json` give them as `uses` and `last_used` in an MCP server's `tools`. Where the transcript of an older call is gone, its tool is unknown, and a tool of that server with no use that can be told shows `—` (`null`) instead of 0. Run `claude-cost ingest` once after the update: it reads your transcripts again to name the stored calls.
- `claude-cost startup show reminders` lists each type of reminder with its tokens and cost, and the deny rules of auto mode as a part of their own, `deny_rules` (`--json`: `parts`). The first `claude-cost ingest` after the update reads every transcript still on disk again, once; where a transcript is gone, its auto mode reminder stays one part.
- `startup show <item> --by DIM` shows the item's tokens in each row (`est_tokens` in `--json`), so you can see where a skill's description is cut short.

### Changed
- `show --by branch` on `startup`, `extensions`, `drains`, `session` and `project` leaves out the `(none)` row (Requests with no branch recorded) by default, in `--json` too. stderr gives its cost and Requests, `--include-none` prints it again, and shares stay shares of the full total.
- `--by` on `extensions list`, `session list`, `project list` and `drains list` still exits 2, and the error now names the `show <item> --by` command to use instead.
- `startup show <item> --by DIM` is much faster on a large store; its cost, Requests and share are unchanged.
