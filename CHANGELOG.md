# Changelog

What changed in each release of claude-cost, in plain language. Newest first.

<!--
Entry format: `## [X.Y.Z] - YYYY-MM-DD` with Keep a Changelog subsections (Added, Changed, Fixed, ...),
in plain language about what you will notice as a user. Skip internal details. Do not edit by hand:
write a fragment in `changelog.d/` with each change; the release workflow merges the fragments here.
Older entries use `## vX.Y.Z`; they stay as they are.
-->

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
