# Changelog

What changed in each release of claude-cost, in plain language. Newest first.

<!--
Entry format: `## [X.Y.Z] - YYYY-MM-DD` with Keep a Changelog subsections (Added, Changed, Fixed, ...),
in plain language about what you will notice as a user. Skip internal details. Do not edit by hand:
write a fragment in `changelog.d/` with each change; the release workflow merges the fragments here.
Older entries use `## vX.Y.Z`; they stay as they are.
-->

## [1.2.0] - 2026-12-24

### Added
- `session list` and `session show` give each Session's `main peak context`: the largest context of any one of its own Requests in the Period, without Subagents and Advisor calls (`main_peak_context` in `--json` and `--sort`). `session list` filters on it (`claude-cost session list --min-main-peak-context 200k --sort main_peak_context`); a Session with none passes no limit unless `--include-unknown-main-peak-context` is given.
- `session list`, `project list`, `extensions list`, `drains list` and `spotlight list` take value filters: `--min-FIELD N` and `--max-FIELD N` on their numeric columns, both including the limit (`claude-cost session list --min-cost 5 --max-requests 50`). They choose which rows are listed, before `--sort` and `--top`, and stderr has a `Value filters:` line. `avoidable` is compared by its lower bound.
- `startup list` takes value filters too, also with `--by plugin`: on `tokens` (`1500`, `1.5k`, `1M`), `cost`, `main-cost`, `subagent-cost`, `sessions-loaded`, `sessions-used`, `uses` and, only with `--by plugin`, `items` (`claude-cost startup list --since 30d --min-tokens 100 --max-uses 9 --include-unknown-uses`). `--include-unknown-uses` and `--include-unknown-sessions-used` list the items whose use cannot be seen. `--json` has `value_filters`, and with a filter `items_total` and `plugins_total` count the rows that pass.
- A row whose `avg-per-invocation` (`extensions list`) or `avoidable` (`drains list`) is unknown passes no filter on it, and stderr counts such rows; `--include-unknown-avg-per-invocation` and `--include-unknown-avoidable` list them.

### Changed
- `startup list` names four columns by what they hold: `main cost`, `subagent cost`, `sessions loaded` and `sessions used` (were `main`, `subagent`, `loaded`, `used`), also with `--by plugin` and in `startup show`. `--sort` takes `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`, and `--json` rows have `sessions_loaded` and `sessions_used`. The `Sort:` line and `sort` in `--json` give the new key, also when an old one is passed.

### Deprecated
- `--sort main` on `startup list` is deprecated; use `--sort main_cost`. The old key still works, with a notice on stderr, until the next major release.
- `--sort subagent` on `startup list` is deprecated; use `--sort subagent_cost`. The old key still works, with a notice on stderr, until the next major release.
- `--sort loaded` on `startup list` is deprecated; use `--sort sessions_loaded`. The old key still works, with a notice on stderr, until the next major release.
- `--sort used` on `startup list` is deprecated; use `--sort sessions_used`. The old key still works, with a notice on stderr, until the next major release.
- `loaded` in the `--json` rows of `startup list` and `startup show` is deprecated; use `sessions_loaded`. The old field is removed in the next major release.
- `used` in the `--json` rows of `startup list` and `startup show` is deprecated; use `sessions_used`. The old field is removed in the next major release.

## [1.1.0] - 2026-12-23

### Added
- A shareable skill to shrink what Claude Code loads into every session: paste the line under "Shrink your Startup context" in the README into your agent. It shows the Startup items and Plugins that are large and little used, by limits you can change, each with its estimated tokens, use and a recommendation. It reads only the Data root you pick, and applies only the changes you approve, then measures the difference in a fresh session.

## [1.0.1] - 2026-12-23

### Changed
- Opening a Drain or Opportunity after the Drains list is immediate, and filtering Explore or Sessions by one works out only that one.
- `spotlight list`, `spotlight show`, the Spotlight page and comparing Spotlights are faster on a large store.
- `today`, the daily cost chart and comparing Periods read only the days they show, so they stay quick as your history grows. Their figures are unchanged.
- Pages that show Session names load faster: the names are read once per page, without working out costs.
- `ingest` and `root remove` finish sooner: the first command or page that needs the Compact threshold or the Bare subagent context now works it out, once after each change to the data. `compact` shows its progress on stderr while it does.
- `ingest` finishes sooner when little has changed: it no longer opens transcripts that have not grown or shrunk.
- `root remove` and its preview are much faster on a large Data root.
- Explore by Extension opens sooner on a large store, and Session pages spend less time finding transcripts and Forks. The store is migrated once on update.

### Fixed
- A command or page with a Data root selection no longer fails with "database is locked" while an ingest is running.
- The Bare subagent context is updated when Subagent metadata arrives after its transcript.
- After a transcript shrank to nothing or to a partial line, later runs of `ingest` no longer clear the kept results every time, and no longer skip the start of that transcript if it grows past its old size.
- The preview of `root remove` no longer counts the Advisor calls of Requests that another root keeps.

## [1.0.0] - 2026-12-22

### Added
- `--since` and `--until` take a date or a date with a time (`2026-10-01T21:00`, read in your configured timezone unless it ends in `Z` or an offset), and `--period all` counts your whole history, on every command that has these flags. A date still counts the whole day; an `--until` time is left out.
- `claude-cost session list` and `claude-cost project list` show your Sessions and Projects with their cost, costliest first (last 7 days, 30 rows; `--top`, `--all`, `--sort`, `--json`). A Session is shown under the Project of its first counted Request. `session show <session>` takes the full id of a Session or of any of its transcripts, and `project show <project>` the printed name, the folder's path or the folder name Claude Code encodes it as. `show --by` splits one of them as on the other nouns.
- `--session <id>` on `list` and `show` of `startup` and `extensions` narrows the report to one or more Sessions, given by id or the id of any of their transcripts, with their Subagents but not their Side sessions or Forks. stderr echoes `Session:`, and `startup list --json` gains `sessions`.
- `show` of `startup`, `extensions` and `drains` tells a known item with nothing in the Period or Session from a name it does not know: it exits 0 with an empty result (`--json`: zero figures) and says on stderr when the item was last loaded, used or active. A name used by several kinds anywhere in your history is refused without its `kind/`, also when the Period or filters show only one. On `list`, filters that select nothing together say so on stderr, with when each named Session and Project was last active.
- `--project <project>` on `list` and `show` of `startup` and `extensions`, and on `session list` and `project list`, narrows the report to the Requests filed under one or more Projects, given as to `project show`; a worktree is a Project of its own. stderr echoes `Project:`, and `startup list --json` gains `projects`.
- `--started-since <time>` on `list` and `show` of `startup` and `extensions`, and on `session list` and `project list`, leaves out the Sessions that began before it, such as those still running an old config. It takes the same forms as `--since`, and a Session's Subagents follow it. stderr echoes `Started since:`, and `startup list --json` gains `started_since`.
- `--session`, `--project` and `--started-since` on `drains list` and `drains show` narrow each finding's figures to the Requests they select, while Drains and Opportunities are still judged as without them: the learned figures, such as the Compact threshold, come from your whole history, and which Startup items are unused is judged on every Session of the Project. A finding with nothing selected is left out of the list, and `show` leaves out the detail line and table. stderr echoes `Session:`, `Project:` and `Started since:`.
- Every `list` sorts by up to three keys: repeat `--sort`, the first key ranking first, each with an optional `:asc` or `:desc` (`claude-cost startup list --sort uses:asc --sort cost:desc`). stderr shows every key and direction (`Sort: uses asc, cost desc`). A comma, an unknown key or direction, a fourth key or the same key twice exits 2.
- A removed deferred tool, MCP or built-in, is now charged until the next compaction, like a removed server. It used to be charged to the end of the Session or Subagent.
- After a compaction, an MCP server or deferred tool is charged only if it is in the rebuilt prompt: one that is missing stops there even without a recorded removal, and one that comes back is charged again, tool definitions included. Its tokens stay those of one copy. These costs can fall or rise, for past Periods too.
- The first `claude-cost ingest` after the update reads every transcript still on disk again, once. History from transcripts that are gone keeps its figures, apart from two changes under Fixed that need no transcript: the name rate and a stored server removal.
- `claude-cost startup list --by plugin` prints one row per Plugin with everything it loads (skills, agents and MCP servers), so you can weigh turning it off as one decision. A server whose name fits two Plugins alike (`a-b` and `a_b`) is shown under its whole name. Items of no Plugin are the `(none)` row, printed with `--include-none`. Text that a Plugin's hooks add at the start is not counted.
- `claude-cost startup show mcp/<server>` lists each tool's uses in the Period and its last use in all history, so you can find the tools to deny. `startup show --json` and `startup list --json` give them as `uses` and `last_used` in an MCP server's `tools`. Where the transcript of an older call is gone, its tool is unknown, and a tool of that server with no use that can be told shows `—` (`null`) instead of 0. Run `claude-cost ingest` once after the update: it reads your transcripts again to name the stored calls.
- `claude-cost startup show reminders` lists each type of reminder with its tokens and cost, and the deny rules of auto mode as a part of their own, `deny_rules` (`--json`: `parts`). The first `claude-cost ingest` after the update reads every transcript still on disk again, once; where a transcript is gone, its auto mode reminder stays one part.
- `startup show <item> --by DIM` shows the item's tokens in each row (`est_tokens` in `--json`), so you can see where a skill's description is cut short.

### Changed
- `startup list --json` gives `period.start` and `period.end` as a time with its offset when you give one, and as null with `--period all`.
- The Explore page over a short date range and `show --by` over a short Period no longer load every Request in the store, so they stay quick as your history grows. Their figures are unchanged.
- Project names are unique everywhere they are shown: two worktrees with the same repo and worktree name are told apart by the parent folder (`work/repo (fix)`), and a folder inside a worktree is shown as `repo (fix)`, with `/folder` added only to tell it apart.
- A text table keeps one line per row: any run of whitespace in a cell, line breaks included, prints as one space.
- **BREAKING** `--sort` given more than once now sorts by every key; before, the last one won.
- **BREAKING** `--sort ""`, and `drains list --sort 'detector order'`, now exit 2; both used to give the default order. Leave `--sort` out instead.
- `show --by branch` on `startup`, `extensions`, `drains`, `session` and `project` leaves out the `(none)` row (Requests with no branch recorded) by default, in `--json` too. stderr gives its cost and Requests, `--include-none` prints it again, and shares stay shares of the full total.
- `--by` on `extensions list`, `session list`, `project list` and `drains list` still exits 2, and the error now names the `show <item> --by` command to use instead.
- `startup show <item> --by DIM` is much faster on a large store; its cost, Requests and share are unchanged.
- **BREAKING** Flags go after the subcommand: write `claude-cost startup list --top 3`, not `claude-cost startup --top 3 list`. A flag before it exits 2 and says to put it after.
- **BREAKING** Flags are no longer shortened: write `--since`, not `--sin`. A shortened flag exits 2 and names the full one, or each it could be.
- The help of every noun lists its subcommands one per line.
- **BREAKING** `startup list --json`, with or without `--by plugin`, lists every sort key in `sort`, the default one included, and no longer has `order`. Before: `"sort": "uses", "order": "asc"`. Now: `"sort": [{"key": "uses", "direction": "asc"}]`.
- **BREAKING** `claude-cost drains list` and `drains show` cover the last 7 days by default, like every other command, instead of all time, so Drains you have fixed drop out. Use `--period all` for all time. Over any Period, `drains list` now leaves out a finding that covers no Request; `--period all` without `--session`, `--project` or `--started-since` still lists every finding.
- **BREAKING** `drains list` and `drains show` with `--until` but no `--since` now exit 2, as on other commands. For everything up to a day, give `--since` an early date: `--since 2000-01-01 --until 2026-10-31`.
- An Unused startup item is now one not used in its Project in the Period, nor in the 30 days up to the Period's end when the Period is shorter, on the command line and the dashboard. An item you use every couple of weeks is no longer called unused over 7 days. Its cost is still counted in the Period alone.
- **BREAKING** The finding id `unused-listing` is now `unused-startup-item`, in `drains list`, `drains show`, `--json` and dashboard links. Update scripts and bookmarks: `claude-cost drains show unused-listing` exits 2, and the old `/findings/unused-listing` page is not found; both name the new id.
- **BREAKING** `show --by project` (on `session`, `startup`, `extensions` and `drains`) prints each Project by the name `project list` prints, which `--project` takes, instead of the encoded folder name. In `--json`, `project` is now that name and the new `key` field holds the encoded folder name: scripts that read `project` for the encoded name should read `key`.
- **BREAKING** `claude-cost skills --help` exits 2, like `claude-cost skills`, and names `claude-cost extensions list --kind skill`.

### Removed
- `claude-cost extensions` without `list`: use `claude-cost extensions list`.
- `claude-cost startup` without `list`: use `claude-cost startup list`.
- `claude-cost drains` without a subcommand: use `claude-cost drains list`, or `claude-cost drains show <id>` for a finding's formula, detail and rows.
- `claude-cost prices` without a subcommand: use `claude-cost prices list`.
- `claude-cost config` without a subcommand: use `claude-cost config list`.
- `claude-cost skills`: use `claude-cost extensions list --kind skill`. Its table has a `kind` and a `name` column instead of `skill`, and `--json` gives `kind` and `name` instead of `skill`.
- `--order` on every `list`: write the direction on the key, `--sort KEY:asc` or `--sort KEY:desc`. It exits 2 and says so. `drains list` has no default sort column: drop a bare `--order asc`, which changed nothing. A bare `--order desc` reversed the detector order, which no key reproduces, so drop it or choose a key (`--sort avoidable:desc` ranks by avoidable spend).

### Fixed
- The `--help` examples of `spotlight create`, `add`, `remove` and `restore` use full Session ids, so a copied one has the right shape, and the `restore` example names an Auto-spotlight, the only kind it works on.
- A Project whose transcripts include one that started in another folder (a worktree's that began in the main repo) is named after its own folder.
- A Project no longer takes another Project's folder as its own when one Session is filed under both, so each has its own name and path.
- `startup list --sort last_loaded` sorts by the day it shows, so rows with the same date are ordered by the next key instead of by the hidden time of day.
- `prices list --sort note` puts rows with a blank note last, in either direction, instead of first.
- The estimate for the names of deferred tools is corrected. A name such as `mcp__<server>__<tool>` takes many more tokens than other text of its length, so it is now counted at 1.7 characters per token on Claude 4.7 and later and 2.55 on older models, instead of 2.8 and 3.6. MCP server and built-in tool Startup costs and tokens can rise, and Unaccounted tokens fall, for past Periods too. A description sent after a name is now counted as well, at the usual rate, for transcripts still on disk. Other items keep their token estimates; where names now fill more of the prompt their cost can move slightly. MCP result cost is unchanged.
- An MCP server removed during a Session is now charged until the next compaction, or to the end of the Session or Subagent when there is none. It used to stop at the removal, though its text stays in the prompt and later requests still pay for it. MCP costs can rise, for past Periods too.
- In Explore, the "sessions" link of a date row shows the same cost and requests as the row when a Drain or Opportunity filter is on. The link keeps the dates the row was judged over (`judged=` in its URL) until you choose other dates or remove the Date filter.
- The Unused startup item Drain's "Used elsewhere" column counts uses over the days "unused" is judged by, at least 30 up to the end of the Period. Over a short Period an item another Project used last week showed 0, as if it could be removed everywhere.
- `claude-cost drains list` and `drains show` say on stderr that avoidable figures are not additive, as `drains` alone did before it was removed. stdout and `--json` are unchanged.
- `claude-cost drains show unused-listing` suggests your own command with only the id replaced, so your other flags are not lost.
- With a Date filter, Explore and its Sessions page now find Drains and Opportunities over the filtered days, as `drains show` does for the same Period, instead of over all time. So an item not used in those days, nor in the 30 days up to the last one, is an Unused startup item there too. Dates with gaps between them are judged as one Period, from the first to the last. A Sessions page opened from a date row is judged over the dates of the row's view instead.
- The Timeline of a Session with many Subagents loads in a fraction of the time. It used to look up every Subagent, Side session and Fork again for each Subagent, so the time grew with the square of their number; it now reads them once. The Timeline itself is unchanged.

## [0.12.0] - 2026-12-21

### Changed
- Commands that show figures (`today`, `week`, `drains`, `compact`, `extensions`, `startup`, `prices` and `spotlight`) no longer read transcripts first, so they answer at once. They show the store as the last `claude-cost ingest` left it and print `Last ingest: <date time>` on stderr; run `claude-cost ingest` for fresh figures, also after changing `prices`. On a store that was never ingested, or that needs one re-read after an update, they exit 1 and name `claude-cost ingest`. `serve` and `root add` read transcripts as before. A session id `spotlight add` or `spotlight create --session` doesn't know exits 1, changes nothing and suggests `claude-cost ingest`.
- `claude-cost drains`, `claude-cost startup`, and the Findings, Startup and Explore (grouped by Startup item) pages load faster on a large history, for any Period. Ingest now prices Startup items once and stores the result, and these read it instead of pricing every stored part on each load. Their figures are unchanged, including under a Cost component or Cache event filter. The update migration fills the stored figures for an existing store, so the first load after an update is not the slow one.
- The same question asked a second time is answered at once. The results of `drains`, `startup` and those pages are kept in the store (up to 64 MB, compressed, least recently used first) and dropped whenever an ingest changes the data, or prices, settings or the time zone change.

## [0.11.0] - 2026-12-21

### Added
- `claude-cost extensions list` prints the same table as `extensions`, and adds `--sort KEY` and `--order asc|desc`. KEY is a column name (`kind`, `name`, `cost`, `requests`, `share`, `invocations`, `avg_per_invocation`; the JSON key stands in for a header with a slash); numbers sort high to low and text A to Z unless `--order` says otherwise, and sorting happens before `--top`. An unknown key exits 2 and lists the valid ones.
- `extensions list` prints the filters it used on stderr, defaults included: `Period: <start> to <end> (<preset>)`, `Kinds: all`, `Sort: cost desc` and `Data roots: …` (even with one Data root). stdout and `--json` are unchanged.
- `claude-cost startup list` prints the same table as `startup`, and adds `--sort KEY` and `--order asc|desc`. KEY is a column name (`kind`, `name`, `tokens`, `cost`, `main`, `subagent`, `loaded`, `used`, `uses`, `last_loaded`; the JSON key stands in for a header with a space, so `main_cost` works too); numbers sort high to low and text A to Z unless `--order` says otherwise, and sorting happens before `--top`/`--all`. An unknown key exits 2 and lists the valid ones.
- `startup list` prints its filters on stderr, defaults included: `Period: <start> to <end> (<preset>)`, `Kinds: all`, `Sort: cost desc` and `Data roots: …`. With `--json`, `period_label` (the preset, or `custom`), `kinds`, `sort`, `order` and `data_roots` sit next to `period`. The cut-list, empty-Period and unaccounted-tokens notes stay on stderr.
- `startup list` and `extensions list` take `--since DATE|Nd` and `--until DATE` for a custom Period of whole local days, both ends included: `--since 2026-10-01 --until 2026-10-31`, or `--since 7d` for the last 7 days through today. `--since` alone runs through today. The `Period:` line on stderr ends in `(custom)`. `--until` without `--since`, `--period` next to either, an end before the start, a date after today and an unreadable date all exit 2 with a message (and an example, where one helps).
- `claude-cost extensions show NAME` and `claude-cost startup show ITEM` print one item as a `field: value` block, or one JSON object with `--json` (a `list` row's fields). `--period` and `--root` apply, and stderr echoes the item's `Period:`, `Kinds:` and `Data roots:`. For an MCP server, `startup show` adds a table of its instructions and each tool's tokens and cost.
- `NAME` is matched exactly and case-sensitively. Write `kind/name` (`skill/review`, `mcp/gh`, `instructions//abs/path/CLAUDE.md`) when a name alone is ambiguous; the prefix counts only when it names a known kind, so `plugin:skill` and absolute paths work bare. A bare name used by more than one kind exits 2 and lists the `kind/name` forms; no match exits 1 and lists similar names.
- A slow step with no known share, such as the last step of a read, "Working out costs", shows a spinner and the seconds it has taken on a terminal, after half a second. It keeps moving during one long step, and is erased when done.
- Slow steps now show progress on stderr: `drains` advances once per detector, `startup` and `extensions` show a spinner while they work, and `update` shows its download and install and its data upgrade. `serve` and `root add` already showed the ingest. stdout is unchanged, and a quick run shows nothing.
- `drains list` prints one table of Drains then Opportunities without their details (id, kind, title, attributed, avoidable, requests, sessions), and `drains show <id>` prints one finding with its formula, detail and rows. `list` takes `--sort KEY` (`--sort avoidable` ranks by the lower bound), `--order` and `--top`. Both exit 1 and list similar ids for an unknown id.
- `drains list` takes `--period` and `--until` next to `--since`. It still counts all time by default, and `--until` alone means everything up to that day. stderr now starts with `Period:` (`all time` by default) and `Data roots:`. `--period` together with `--since` or `--until` exits 2. `drains show` takes the same Period flags, and `drains --since 7d show ID` keeps the parent's `--since`. Without `--sort`, `list` keeps detector order and stderr says `Sort: detector order`; `--sort kind` sorts by that column.
- `claude-cost prices list` prints the price table with `--sort KEY` and `--order asc|desc`, keeping the web search fee and unpriced models lines; `--json` keeps its shape. stderr echoes `Sort:` and `Model: all`.
- `claude-cost prices show MODEL` prints every dated price row of that exact model id (`--json` too). An unknown id exits 1 and lists similar ids; a model seen in transcripts but unpriced exits 1 with a note on stderr.
- `claude-cost spotlight list` prints an aligned table (id, name, key, kind, locked, total, sessions, includes), costliest first, with `--sort KEY` and `--order asc|desc`. An unknown key exits 2 and lists the valid ones. stderr echoes `Period: all time`, `Sort: total desc` and `Data roots: …`, even with one Data root.
- `today`, `week` and `compact` print the filters they used on stderr: `Period: <day> (today)`, `Period: <start> to <end> (week) vs Baseline <start> to <end>` or `Period: all time` (`compact`), then `Data roots: …`. stdout and `--json` are unchanged.
- `claude-cost extensions show NAME --by DIM` splits one Extension by `root`, `project`, `date` (per local day), `model`, `subagent`, `branch`, `surface` or `component`: one row per value with cost, requests and share of the Extension's cost, as text or `--json` (a list of `{DIM, cost, requests, share}`). The figures match the dashboard's Explore page for the same filters. An unknown DIM exits 2 and lists the valid ones; `list` has no `--by`.
- `extensions show` and `startup show` take `--since DATE|Nd` and `--until DATE` for a custom Period, with the same rules as on `list`; errors name `show` in their example.
- `claude-cost startup show ITEM --by DIM` splits one Startup item by `root`, `project`, `date`, `model`, `subagent`, `branch`, `surface`, `component` or `session` (the Sessions behind the item, with their names, capped like `extensions show --by session`): one row per value with the item's Startup context cost in that slice (estimated, `~`), requests and share of the item's cost, as text or `--json`. Each slice is priced separately, so a long Breakdown shows progress on stderr.
- `extensions show NAME --by session` lists the top Sessions behind an Extension (id, name, cost, requests, share), taken from the dashboard's Sessions listing; `--json` adds each Session's `name`.
- `drains show ID --by DIM` splits a finding's attributed spend by `root`, `project`, `date`, `model`, `subagent`, `branch`, `surface`, `component` or `session`.
- `drains show` takes `--since DATE|Nd` and `--until DATE` like `drains list`.
- `spotlight` and `root` commands that change something take `--json`: a Spotlight command prints one object (`id`, `name`, `key`, `kind`, `locked`), a `root` command the object `root list --json` prints. With `--dry-run`, the object also has `"dry_run": true`, and `root remove` adds `requests` (null when the store cannot be read to count them).
- `claude-cost config list` prints every setting, exactly what bare `config` printed; `config list --json` prints the same array as `config --json`.
- `claude-cost config set KEY VALUE --json` prints `{"name", "value", "source"}` (the typed value), the object `config get --json` prints. `claude-cost ingest --json` prints `{"requests": N}`. Without `--json` both print what they did before.
- `update --dry-run` shows the latest Release, its notes and the steps, and `uninstall --dry-run` lists what would be removed and kept (both outcomes, or only the one `--purge` or `--keep-data` picks). Both change nothing and win over `--yes`, `--purge` and `--keep-data`.

### Changed
- Reading new usage takes less time on a large history, because learning the Compact threshold is faster: `claude-cost ingest`, starting the dashboard, page loads that find new usage, and Refresh. Every threshold is unchanged.
- Without a terminal, each step that runs past about two seconds prints its own plain line on stderr ("claude-cost: working out costs"), not only the first one.
- `spotlight list` text output is now a table with a header row, not one sentence per Spotlight. `--json` keeps its shape, and `--dismissed` is unchanged.
- The `Data roots:` line is printed on stderr by every command that reads data, even with one Data root; it used to appear only with two or more.
- `drains list` and `drains show` exit 2 when `--until` is a date after today.
- `spotlight create|rename|delete|lock|unlock|add|remove|restore|include|exclude|dismiss-key|restore-key` and `root add|rename|remove` print only the changed id (`auto:<KEY>` for an Auto-spotlight; the including Spotlight for `include` and `exclude`) or Data root name on stdout. The sentence saying what changed, and a cancelled `spotlight delete` or `root remove` ("Nothing was changed", "Nothing removed"), now go to stderr. `--dry-run` without `--json` still prints its preview on stdout.
- A Spotlight name that several Spotlights have now exits 2 and lists their ids (it exited 1); a name that matches nothing still exits 1.
- `spotlight restore` and `spotlight restore-key` do nothing, and exit 0, when there is nothing to undo. `restore-key` still exits 1 for a key no Session carries. The dashboard's repeated restore no longer fails either. A dismissal can always be restored, also when its Session's Data root is gone. `restore` says "Nothing to restore" when it changed nothing.
- `spotlight remove` now exits 1 for a session id that is neither known nor Picked, and changes nothing, also for the other ids in the same call.
- `root add` for a folder that is already a Data root reads it again and exits 0; it exits 1 when `--name` or `--desktop-store` differs from the configured root. The dashboard still refuses to add a Data root twice.
- The `[y/N]` confirmation prompt is written to stderr, so redirecting stdout no longer captures it; `spotlight delete` names the Spotlight (`Delete Spotlight Alpha (id sp-...)`).
- `update` now prints only the installed version on stdout, also when already up to date, and `uninstall` prints nothing there. Release notes, progress and "cancelled" messages moved to stderr.
- `spotlight delete --yes` is described as "don't ask for confirmation", like every other `--yes`.
- The top-level help and the help of every noun (`spotlight`, `root`, `drains`, ...) end with 2 to 4 examples. Usage lines name positionals after what they are (`spotlight`, `session`, `root`, `key`, `model`, `new_name`, `text`, `path`); every command line that worked before still works.
- `spotlight search` and `spotlight add` help show how to pipe ids from `search --json` through `jq` and `xargs` into `add`; `spotlight remove` and `spotlight delete` point at each other.
- `--kind` can be repeated on `extensions` and `startup` (`--kind skill --kind mcp`), alone or mixed with commas (`--kind skill,mcp`); each kind counts once, before or after `list`. Before, the last `--kind` won. An unknown kind in any repeat exits 2 and lists the valid kinds.
- `spotlight list --dismissed` with `--sort`, `--order` or `--root` now exits 2 and names the flag to drop, instead of ignoring it.
- Every `--root` help reads "use only this Data root", and the top-level help states once that multi-value flags repeat and only `--kind` takes commas.
- An unknown Data root (`--root nope` on any command, `ingest --root nope`, `root remove nope`, `root rename nope x`) now exits 1 instead of 2 and still lists the configured roots. A name that matches nothing always exits 1; 2 stays for usage errors and refusals that need a flag.
- The deprecated `skills` now points at `extensions list --kind skill`, and prints `Period:`, `Kinds: skill` and `Data roots:` on stderr like the other reads.

### Deprecated
- `claude-cost extensions` without `list` still works but prints a note on stderr, then its `Period:`, `Kinds:` and `Data roots:` lines like `list`. Use `claude-cost extensions list`; the bare form is removed in the next major release.
- `claude-cost startup` without `list` still works but prints a note on stderr, then its `Period:`, `Kinds:` and `Data roots:` lines like `list`. Use `claude-cost startup list`; the bare form is removed in the next major release.
- `claude-cost drains` with no subcommand: use `drains list` or `drains show <id>`. It prints a note on stderr, then `Period:` and `Data roots:` like `list`, and is removed in the next major release.
- `claude-cost prices` without a subcommand: use `prices list`. It still works, prints a note on stderr, and is removed in the next major release.
- `claude-cost config` without a subcommand still works but prints a note on stderr. Use `claude-cost config list`; the bare form is removed in the next major release.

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
