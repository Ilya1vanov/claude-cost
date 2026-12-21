# Changelog

What changed in each release of claude-cost, in plain language. Newest first.

<!--
Entry format: `## [X.Y.Z] - YYYY-MM-DD` with Keep a Changelog subsections (Added, Changed, Fixed, ...),
in plain language about what you will notice as a user. Skip internal details. Do not edit by hand:
write a fragment in `changelog.d/` with each change; the release workflow merges the fragments here.
Older entries use `## vX.Y.Z`; they stay as they are.
-->

## [0.10.0] - 2026-12-21

### Changed
- A finding's own page opens faster: it now works out only that finding, not all of them.
- A finding's own page shows at most the top 100 sessions, subagents and requests, and says so above a table that is cut, such as "Top 100 of 2,431 by avoidable spend". The totals at the top still cover everything. Pages of findings that cover much of your history are far smaller.
- Every table on a finding's page is now sorted by avoidable spend, highest first (the lower figure of a range, then the upper one), then by attributed spend. Before, sessions and subagents were sorted by attributed spend and requests by time.
- "Subagents covered" has an Avoidable column when the finding has an estimate.
- The Unused startup item finding takes less time to compute, and so do the pages and commands that wait for it: the findings page, `claude-cost drains`, the dashboard's top findings and the finding's own page. `claude-cost startup` and Explore by Startup item are a little faster too. Every figure is unchanged.

### Fixed
- The Wide subagent page no longer fails with a server error when one of the subagents is a fork. On every finding's page, a request or session whose avoidable spend cannot be estimated now says "not estimated" instead of $0.00.
- A finding's total avoidable spend is no longer shown as $0.00 when none of the requests it covers can be estimated, such as a Wide subagent finding that covers only forks. The Findings pages say "not estimated"; the dashboard and `claude-cost drains` say "n/a", and `drains --json` has `null` for `avoidable_low` and `avoidable_high`. A finding that covers nothing still shows $0.00.

## [0.9.0] - 2026-12-21

### Added
- Commands show a progress bar while they read your transcripts, when that takes more than half a second, such as on the first run and the first run after updating. The bar goes to stderr and is erased when done, so output stays clean. Without a terminal (a pipe, a script, an agent) a slow read prints one plain line to stderr instead.
- Each finding in `drains --json` has an `estimated` field: true when its avoidable amount depends on token estimates, the ones shown with a leading `~` in text.
- `claude-cost startup` lists what each session and Subagent starts with, so far the system prompt, each built-in tool, each MCP server as one row (its instructions, the tool definitions loaded at startup and the names of its deferred tools; `--json` lists its tools), each skill and agent in the listings, each instruction or memory file, and the remaining reminders as one row, with estimated tokens per start and what having them loaded cost in a Period. It shows 30 rows by default (`--top N`, `--all`), narrows with `--kind`, and has `--json`. Figures that depend on a token estimate show a leading `~`. On stderr it reports the Unaccounted tokens: what a start's first request billed that no item or prompt explains (a start whose first request called the advisor, and a Fork, resumed session or fork Subagent, whose first request holds copied history, are left out).
- `claude-cost startup` now shows whether each item is used: the sessions that loaded it, the sessions that used it and its uses in the Period (`loaded`, `used`, `uses` in `--json`). A use is a Skill tool call or a typed slash command for a skill, a started Subagent of that type for an agent, a call to any of an MCP server's tools, or a call for a built-in tool; every call of a built-in tool counts, even several in one request, and a call copied into another transcript counts once. Uses in Subagents count toward their session, a skill matches with or without its plugin prefix, and a request that only ran under a skill marks it used without adding a use. The system prompt, reminders and instruction files show a dash (null in JSON), never 0, because their use cannot be seen.
- The first run after updating re-reads your transcripts once more, by itself, to count built-in tool calls.
- Explore can group spend by Startup item, under any filters. Each row is `kind:name` (two items of different kinds with the same name stay apart) and is shown with a leading `~`; a row "(not startup context)" holds all other spend, so the rows add up to the total. With no filters an item's cost equals its cost in `claude-cost startup` for the same Period. Startup item is a group-by only, not a filter. CSV export has a Kind and a Startup item column.
- The dashboard has a Startup context page, with the same figures as `claude-cost startup` for the Period and Data roots you pick. Cards show the median tokens per start, the Startup context cost and its share of spend, for main sessions and for Subagents. A table below lists every item and sorts on every column. Hovering over an item's tokens, or focusing them with the keyboard, shows the minimum and maximum. An MCP server's row expands to its tools, and the last row is the Unaccounted tokens. Estimates show a leading `~`, and a tooltip says what that means.

### Changed
- MCP result cost now rises on newer models (Claude 4.7 and later), by up to about 44%. Tool results hold more code, paths and numbers, which the newer tokenizer splits into more tokens, so a result is now sized at about 2.5 characters per token instead of 3.6. Older models keep 3.6. Each request uses the rate of its own model, so a session that changes model is sized right on both sides. Nothing about your usage changed. MCP result cost amounts are estimates and now show a leading `~` in `claude-cost extensions`, the Top extensions card and Explore; `--json` keeps plain numbers.
- The Unused listing finding is now called Unused startup item (its id `unused-listing` in `--json` and links is unchanged). It covers skills, agents, MCP servers and built-in tools that were loaded in a project's sessions but never used in that project in the Period, and shows one amount with a leading `~` instead of a range. In `drains --json`, `avoidable_low` and `avoidable_high` are now equal.
- Unused startup item amounts for past Periods are different from what Unused listing showed. Nothing about your usage changed: the amount is now the item's Startup context cost, the same figure `claude-cost startup` gives it, sized at the newer token rates and charged by what each request did with its tokens, plus the Prompt tier surcharge its removal would have saved. It now includes the write that stored the item, so it is larger than the old lower bound.
- The first run after updating re-reads your transcripts once, by itself. A full re-read is also faster, by about a third on a large history.

## [0.8.0] - 2026-12-11

### Fixed
- A problem that used to end a `claude-cost` command with a long error trace now prints one line and exits with a status code: a negative or out-of-range `--since`, a missing or broken `$EDITOR` for `config edit`, and an unreadable or unwritable config, store or database.
- Pressing Ctrl-C now exits quietly with status 130, and closing a pipe early (for example `claude-cost today | head`) exits with status 141 and no error trace.
- A Spotlight's total in `claude-cost spotlight list` no longer shows a plus sign, so an empty one reads `$0.00` and not `+$0.00`.
- `spotlight include`, `exclude`, `remove` and `restore` with several arguments now change all of them or none: if one argument fails, the earlier ones are no longer left changed.

## v0.7.0 - 2026-12-09

A CLI that scripts and agents can drive.

- Every `claude-cost` subcommand's `--help` now starts with a description, explains each argument and flag, and ends with runnable `Examples:`. The top-level `--help` stays a short index.
- Running `claude-cost`, `claude-cost spotlight` or `claude-cost root` with no subcommand now prints that command's full help on stderr and exits 2, instead of a one-line error naming internal fields.
- `claude-cost -V` prints the version, like `--version`. `--top abc` now says `invalid integer: 'abc'`.
- `claude-cost update` and `claude-cost uninstall` now ask only when run in a terminal. Without one (a script, an agent) and without a flag that answers the question, they change nothing, name the flag to add on stderr and exit 2; before, they said "cancelled" and exited 0. `update` takes `--yes`; `uninstall` takes `--purge` (also delete your data) or the new `--keep-data` (remove the tool, keep your data), and the two cannot be combined.
- `claude-cost spotlight delete NAME` now asks first on a terminal. Without one it changes nothing, names `--yes` and `--dry-run` on stderr and exits 2. `--yes` deletes without asking; `--dry-run` prints `would delete Spotlight NAME (id ID)` and changes nothing.
- `claude-cost root remove` now asks first in a terminal, naming the Data root and how many requests it will delete from the store. `--yes` skips the question; without a terminal and without `--yes` it changes nothing, names `--yes` and `--dry-run` on stderr and exits 2. The new `--dry-run` prints `would remove Data root NAME (PATH) and N requests` and changes nothing.
- `claude-cost today`, `week`, `drains`, `compact`, `prices`, `config` and `config get KEY` take `--json`, which prints JSON on stdout (snake_case fields, costs as numbers in dollars, ISO dates, settings as typed values) and hides the update notice. In `drains --json` each finding has its stable `id`, and avoidable stays a low-high range per finding, never totalled. `config --json get KEY` and `config get KEY --json` both work.
- `claude-cost spotlight create NAME` now prints the new Spotlight's id on stdout.
- A refused, declined or previewed `spotlight delete` or `root remove` no longer reads your transcripts or writes the store, and the request count `root remove` shows is what it deletes (Advisor calls included), or "an unknown number of" when the store cannot be read to count.

## v0.6.0 - 2026-12-06

Several Data roots, named, with a selection.

- Name your Data roots and manage them from the dashboard header (+ Add Data root..., Rename, Remove) or the CLI: `claude-cost root list`, `root add <path>`, `root rename`, `root remove`, and `ingest --root`. Removing a root also deletes its requests from the store; Spotlights stay.
- A multi-select in the header picks which roots the dashboard counts. Findings, Spotlights and learned baselines follow it. On the CLI, `--root` does the same for `today`, `week`, `drains`, `compact` and `spotlight`; with two or more roots, a `Data roots:` line on stderr names the roots counted.
- A request that appears under several roots counts once.
- Explore no longer has a separate Skill grouping or filter: use Extension with only the Skills toggle on. Old links open that view, and requests outside any skill show as "(none)".

## v0.5.0 - 2026-12-06

See skills, agents and MCP servers side by side.

- The Dashboard's Top skills card is now Top extensions: your 10 costliest skills, agents and MCP servers, each with a kind badge. One request can count toward a skill, an agent and an MCP server, so rows can add up to more than total spend. Pages are now up to 1450px wide.
- Explore can group and filter by Extension, with Skills, Agents and MCP servers toggles. The Skill and Subagent type groupings are unchanged.
- The first start after upgrading re-reads all your transcripts once, which takes a few minutes.
- New `claude-cost extensions` command ranks skills, agents and MCP servers together by cost, with `--kind skill,agent,mcp`, `--period`, `--top N` and `--json`. An agent is a Subagent type such as `code-reviewer` or Explore; its cost is its Subagents' requests and its invocations are their runs. An MCP server's cost is an estimate from the size of its tool results; see the README's Limitations.

### Deprecated

- `claude-cost skills` is deprecated; use `claude-cost extensions --kind skill`. It prints a notice to stderr and will be removed in the next major release.

## v0.4.0 - 2026-12-05

See which skills cost the most.

- A new Top skills card on the Dashboard lists your 10 costliest skills in the Period, with each one's share of spend, how often it ran and its average cost per run. "All skills" opens the full list.
- Each request now counts toward one skill at most, the one Claude Code recorded it running under, so spend grouped by skill adds up to your total. Requests without one show as "(no skill)". Older Claude Code versions didn't record this, so older Periods show less skill spend.
- Skill runs are counted, whether Claude called the skill or you typed `/<skill-name>`. Built-in commands such as `/model` and `/compact` are not counted.
- The Breakdowns page is now called Explore and lives at `/explore`. Grouped by skill, it shows each skill's runs and average cost per run. The old `/breakdowns` address no longer works.
- New `claude-cost skills` command prints the same list in the terminal, with `--period`, `--top N` and `--json`.
- The Dashboard cards are reordered: Top skills and Top findings come first, and Top Spotlights moves to the last row.
- The first start after upgrading re-reads all your transcripts once, which takes a few minutes.

## v0.3.0 - 2026-11-26

Long sessions are easier to find your way around, and the Parallel sessions card shows how you use Subagents.

- A Timeline map beside a session's Timeline marks where its prompts, compactions, Setting changes, idle gaps, cold writes and Advisor calls fall. Hover a mark to see what it is, click or drag to jump there, and see the Timeline search's matches in their own strip. It also appears on a Subagent's own page.
- The Parallel sessions card shows Subagents per session and the share of Sessions that use Subagents.
- `claude-cost serve` prints the address it serves on even when its output goes to a file or another program.
- The install script tells a used-up GitHub rate limit apart from a network problem.
- Setting up with a coding agent no longer needs python3 or jq to read your settings, and the command that keeps a year of transcripts is no longer skipped.

## v0.2.1 - 2026-11-25

Advisor calls and web searches now count towards your spend, and setting up with a coding agent is supported.

- Advisor calls show up as their own entries in a session's timeline and are included in the cost.
- Web searches Claude made are charged to the request that made them, and show as their own cost component.
- Set up claude-cost by pasting one line into your coding agent: it installs claude-cost, keeps a year of Claude Code transcripts, sets your ticket-key pattern, checks the install and offers to start the dashboard. See "Install with your agent" in the README.
- The install script reports the version it just installed and reminds new users to open a new Terminal before running `claude-cost serve`.

## v0.2.0 - 2026-11-25

claude-cost now installs, updates and uninstalls with one command each.

- Install by pasting one line into Terminal; it sets up everything it needs.
- Run `claude-cost update` to move to the newest version. It shows what changed, backs up your data first, and puts the old version back if anything goes wrong.
- Run `claude-cost uninstall` to remove it. You choose whether to keep your Spotlights and settings.
- claude-cost tells you, at most once a day, when a newer version exists. This is the only time it goes online, and you can turn it off in `config.toml` or with `CLAUDE_COST_UPDATE_CHECK=0`.
- Your data is upgraded safely when a new version needs a different layout, and an older version refuses to open data from a newer one.
- Prices now cover Fable 5.2, Mythos 5.2 and Opus 4.5.
