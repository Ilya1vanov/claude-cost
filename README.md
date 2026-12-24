# claude-cost

Local, AI-free analysis of what Claude Code usage costs. Terms are defined in `GLOSSARY.md`; request ownership in `docs/adr/0001-request-ownership.md`.

## Install

Open Terminal, paste this line and press Enter:

```
curl -fsSL https://raw.githubusercontent.com/Ilya1vanov/claude-cost/main/install.sh | sh
```

It installs `uv` (the tool that installs claude-cost) if you do not have it, then installs the latest release and tells you the installed version. Open the dashboard with `claude-cost serve`. You do not need `git`. Running the line again is safe and leaves you on the latest release.

Works on macOS, and on Linux (best effort). Windows is not supported yet.

**Network and privacy.** Everything claude-cost does stays on your machine, except one thing: at most once a day it asks GitHub for the latest release, so it can tell you when a newer one exists. That request sends no usage data, no prompts and no identifiers about you. To turn it off, run `claude-cost config set update_check false` (or set `CLAUDE_COST_UPDATE_CHECK=0`); then claude-cost makes no network calls at all, and `claude-cost update` is the only time it contacts GitHub.

Technical users can skip the script and install the wheel of the latest [Release](https://github.com/Ilya1vanov/claude-cost/releases/latest) directly:

```
uv tool install --force <wheel URL from the latest Release>
```

## Install with your agent

Paste this line into your coding agent (Claude Code, Codex, Cursor or similar). It installs claude-cost, asks for your ticket keys, checks the install and offers to open the dashboard:

```
Read https://raw.githubusercontent.com/Ilya1vanov/claude-cost/main/docs/agent-setup.md and follow it.
```

The steps live in [`docs/agent-setup.md`](docs/agent-setup.md). It uses the same install script as above, so re-running it is safe.

## Shrink your Startup context

Paste this line into your coding agent. It finds the items Claude Code loads into each session that cost tokens and get little use, shows what each was used for with a recommendation, and you decide what to change:

```
Read https://raw.githubusercontent.com/Ilya1vanov/claude-cost/main/skills/startup-optimize/SKILL.md and follow its instructions.
```

The steps live in [`skills/startup-optimize/SKILL.md`](skills/startup-optimize/SKILL.md). They need a claude-cost newer than 0.12.0, and the agent asks before it installs, updates or changes anything. It first asks which Claude config folder to read, and shows its limits (more than 100 tokens, fewer than 10 uses in 30 days) for you to change. After your changes it starts a fresh session and shows how much smaller the Startup context got.

## Update

Run `claude-cost update`. It shows what changed, asks you to confirm (`--yes` skips the question; without a terminal and without `--yes` it changes nothing, names `--yes` on stderr and exits 2), backs up your data, installs the new version and upgrades your data. If anything fails, your data is left as it was and the previous version is reinstalled. claude-cost also tells you, at most once a day, when a newer release exists. `update --dry-run` shows the latest release, its notes and the steps, and changes nothing. Already on the latest release? `update` says so and does nothing. `update` prints only the installed version on stdout; the notes, progress and a cancellation go to stderr. Re-running the install line also works.

The once-a-day check described under Install is the only network call besides `update` itself; the opt-out is the same.

## Uninstall

Run `claude-cost uninstall`. It removes claude-cost and asks whether to also delete your data (Spotlights, settings); the default keeps it. `--purge` deletes the data without asking, `--keep-data` keeps it without asking (the two cannot be combined). Without a terminal (a script, an agent) and with neither flag, it changes nothing, names both flags on stderr and exits 2. `--dry-run` lists what would be removed and kept (both outcomes, or the one `--purge` or `--keep-data` picks) and changes nothing. `uninstall` prints nothing on stdout; its messages go to stderr. It never removes `uv`.

By hand: `uv tool uninstall claude-cost`. Your data is the claude-cost data folder, `<home>/.local/share/claude-cost/` by default (`store.sqlite`, its backups and the update-check cache; `CLAUDE_COST_DATA_DIR` moves it), and the settings file `<home>/.config/claude-cost/config.toml` by default (`CLAUDE_COST_CONFIG_DIR` moves it; `claude-cost config path` prints where). Delete them to remove everything.

## Usage

The dashboard's **Explore** page (`/explore`, CSV at `/explore.csv`) filters spend and splits it into a Breakdown by any dimension.

Every `list` sorts by up to three keys: repeat `--sort`, the first key ranking first, each with an optional `:asc` or `:desc` (`claude-cost startup list --sort uses:asc --sort cost:desc`). Without a direction, numbers sort high to low and text A to Z; a missing value goes last in either direction. stderr echoes every key (`Sort: uses asc, cost desc`), and `--json` objects with `sort` list every key in effect, the default one included (`"sort": [{"key": "uses", "direction": "asc"}]`). A comma (`--sort uses,cost`), an unknown key or direction, a fourth key or a key given twice exits 2.

`session list`, `project list`, `startup list`, `extensions list`, `drains list` and `spotlight list` keep only the rows in a range with value filters: `--min-FIELD N` and `--max-FIELD N`, both including the limit (`claude-cost session list --min-cost 5 --max-requests 50`). FIELD is `cost`, `requests` or `share` on `session list`; also `sessions` on `project list`; `tokens`, `cost`, `main-cost`, `subagent-cost`, `sessions-loaded`, `sessions-used` or `uses` on `startup list`, and `items` with `--by plugin`; `cost`, `requests`, `share`, `invocations` or `avg-per-invocation` on `extensions list`; `attributed`, `avoidable`, `requests` or `sessions` on `drains list`; `total`, `sessions` or `includes` on `spotlight list`. `avoidable` is compared by its lower bound, which is $0 for some findings, so any minimum above 0 leaves them out. A row whose `uses`, `sessions-used`, `avg-per-invocation` or `avoidable` is unknown passes neither limit; stderr counts such rows (`Not shown:`), and `--include-unknown-uses`, `--include-unknown-sessions-used`, `--include-unknown-avg-per-invocation` or `--include-unknown-avoidable`, beside a limit on that field, lists them. A row must pass every filter. Money is a plain number (`5`, `0.50`), a count a whole number, tokens a whole number or one with `k` or `M` (`1500`, `1.5k`, `1M`), a share a percentage (`5` for 5%; `--json` prints `0.05`). The stored value is compared, so a cost of 4.996, shown as `$5.00`, does not pass `--min-cost 5`. Filters apply before `--sort` and `--top` and change no figure: `share` stays a share of the whole Period. stderr echoes `Value filters:` (`none` without them), says when no row passes (exit 0), and a bad value, a minimum above its maximum or a field the list does not have exits 2.

```
claude-cost ingest [--rebuild]   # read new transcripts into the store; reports and `spotlight` show it as of the last ingest
claude-cost today [--json]  # today's spend
claude-cost week [--json]   # this week against the previous week
claude-cost drains list [--period P | --since TIME|Nd [--until TIME]] [--sort KEY[:asc|:desc]]... [--top N] [--min-FIELD N] [--max-FIELD N] [--include-unknown-avoidable] [--session ID] [--project PROJECT] [--started-since TIME|Nd] [--json]  # one table of Drains then Opportunities (last 7 days by default, so a Drain you fixed drops out: a finding that covers no Request is listed only with `--period all` and no Session filter); --sort avoidable ranks by the lower bound; JSON gives each finding's id and a low-high avoidable range, never totalled; `--session`, `--project` and `--started-since` as on `extensions list`: the findings are still judged as without them (the Compact threshold and the other learned figures come from your whole history, and which Startup items are unused is judged on every Session of the Project), and each one's figures cover only the Requests the filters select. An Unused startup item is one not used in its Project in the Period, nor in the 30 days up to the Period's end when the Period is shorter; only its cost is limited to the Period
claude-cost drains show <item> [--period P | --since TIME|Nd [--until TIME]] [--by root|project|date|model|subagent|branch|surface|component|session] [--session ID] [--project PROJECT] [--started-since TIME|Nd] [--include-none] [--json]  # one finding with its formula, detail and rows, e.g. `drains show cold-resume` (last 7 days by default); `--by DIM` splits its attributed spend instead (one row per value with cost, requests and share; `session` lists the Sessions behind it; `branch` leaves out `(none)` as on `extensions show`); an unknown id exits 1 and lists similar ids; a finding that covers nothing in the Period but did in all time exits 0, prints no text (`--json`: zero figures; with `--by`, `[]`) and says on stderr when it was last active; `--until` after today exits 2; the Session filters narrow it as on `drains list`, leave out its detail and table (they cover every Request) and say so on stderr, and a known finding with nothing under them exits 0 the same way
claude-cost compact [--json]  # the learned Compact threshold per model
claude-cost prices list [--sort KEY[:asc|:desc]]... [--json]   # the price table in effect, web search fee, unpriced models
claude-cost prices show <model> [--json]   # every dated price row of one model id
claude-cost config list [--json]   # every setting; `config get <key> [--json]` one setting (typed JSON values); `config set <key> <value> [--json]` prints the stored setting
claude-cost today --root <name|path>  # use only this Data root (repeat the flag for several; never split on commas); also on week, drains, compact,
                                      # extensions, startup and spotlight list/show/suggestions/search; `today`, `week` and `compact` echo their filters on stderr
                                      # (`Period:`, then `Data roots:` even with one root); stdout is unchanged
                                      # TIME is `YYYY-MM-DD` (the whole day) or `YYYY-MM-DDTHH:MM[:SS]` with an optional `Z` or `±HH:MM`,
                                      # else in your configured timezone (a time that occurs twice means the first); an `--until` time is left
                                      # out. `--period all` counts all time. A start in the future, or an end not after it, exits 2
claude-cost session list [--period last7|week|month|all | --since TIME|Nd [--until TIME]] [--sort KEY[:asc|:desc]]... [--top N | --all] [--min-FIELD N] [--max-FIELD N] [--project PROJECT] [--started-since TIME|Nd] [--root R] [--json]  # one row per Session, costliest first, 30 rows: full id, name, Project (where its first counted Request was filed), started, last activity, cost, Requests, share of the Period's spend. Cost and Requests count the Period and include Subagents, not Side sessions or Forks, which are Sessions of their own; started and last activity are the first and latest Request ever. Times are to the minute; `--json` (id, name, project, started, last_activity, cost, requests, share, parent, link) gives ISO 8601 with an offset; `--project` narrows it as on `extensions list`: cost, Requests and share count that Project's Requests, started and last activity stay those of the whole Session; `--started-since TIME|Nd` keeps only the Sessions whose first Request ever is not before it (same forms as `--since`, a date from local midnight), with their Subagents, while a Period selects Requests by their own time; Side sessions and Forks are judged by their own start, and with `--project` a Session's start is still its first Request in any Project; stderr echoes `Started since:` (`any` without it); `--min-FIELD N` and `--max-FIELD N` are value filters (see above) on `cost`, `requests` and `share`
claude-cost session show <session> [--period last7|week|month|all | --since TIME|Nd [--until TIME]] [--by root|project|date|model|subagent|branch|surface|component] [--root R] [--include-none] [--json]  # one Session as a `field: value` block, by the full id of the Session or of any of its transcripts (no prefixes, no titles). An unknown id exits 1 and points at `claude-cost ingest`; a known one with nothing in the Period exits 0, prints no text (`--json`: zero figures; with `--by`, `[]`) and says on stderr when it was last active; `--by branch` leaves out `(none)` as on `extensions show`
claude-cost project list [same options as session list]  # one row per Project (a worktree is its own): name, path, Sessions, last activity, cost, Requests, share; value filters also on `sessions`; `--json` adds `key`, the folder name Claude Code encodes the Project as. Printed names are unique: `api`, or `work/api` when two folders share a name
claude-cost project show <project> [same options as session show; --by takes `session`, not `project`]  # by the printed name, the folder's path (absolute, `~` or `./`) or the encoded folder name. A name that fits several Projects exits 2 and lists their paths
claude-cost extensions list [--kind skill --kind mcp | --kind skill,mcp] [--period last7|week|month|all] [--since TIME|Nd [--until TIME]] [--sort KEY[:asc|:desc]]... [--top N] [--min-FIELD N] [--max-FIELD N] [--include-unknown-avg-per-invocation] [--session ID] [--project PROJECT] [--started-since TIME|Nd] [--json]  # spend by skill, agent and MCP server (MCP cost is an estimate, shown with a leading `~`): cost, share, invocations, average per invocation. KEY is a column name (kind, name, cost, requests, share, invocations, avg/invocation; default cost); sorting (see above) happens before `--top`. stderr echoes `Period:`, `Kinds:`, `Sort:` and `Data roots:`, defaults included; `--since`/`--until` give a custom Period from a `TIME` as above: a date counts its whole local day, an `--until` time is left out (`--since` alone runs through today; never with `--period`; `Period:` shows `(custom)`); stdout is only the table (or the JSON list); `--session ID` (repeat for several) narrows to Sessions, given by id or the id of any of their transcripts, with their Subagents but not their Side sessions or Forks: stderr echoes `Session:` (`all` without it), an unknown id exits 1, and a known Session with nothing in the Period prints an empty result and says when it was last active; `--project PROJECT` (repeat for several) narrows to the Requests filed under a Project, even when their Session also worked in another: PROJECT is the name `project list` prints, its folder's path (absolute, `~` or `./`) or the folder name Claude Code encodes it as (a leading `-` is fine); a worktree is a Project of its own; stderr echoes `Project:` (`all` without it), an unknown value exits 1, a name of several Projects exits 2 and lists their paths, and a known Project with nothing in the Period prints an empty result and says when it was last active; `--started-since` as on `session list`; filters that are each known but select nothing together (`--session` of one Project with `--project` of another) exit 0 and say so on stderr, with when each was last active, on this `list`, `startup list` and `drains list`
claude-cost extensions show <item> [--period last7|week|month|all | --since TIME|Nd [--until TIME]] [--by root|project|date|model|subagent|branch|surface|component|session] [--root R] [--session ID] [--project PROJECT] [--started-since TIME|Nd] [--include-none] [--json]  # one Extension as a `field: value` block (`--json`: one object, a `list` row's fields). ITEM is `kind/name` (`skill/review`, `agent/review`, `mcp/gh`); the prefix counts only when it names a kind, so `plugin:skill` works bare. Matching is exact and case-sensitive; a bare name used by more than one kind anywhere in the selected Data roots, whatever the Period and filters, exits 2 and lists the `kind/name` forms, no match exits 1 and lists similar names. Names are looked up in the selected Data roots, whatever the Period and filters: a known one with nothing under them exits 0, prints no text (`--json`: zero figures; with `--by`, `[]`) and says on stderr when it was last used. `--by DIM` prints one row per value of DIM instead (cost, requests, share of the Extension's cost, as on the dashboard's Explore page for the same filters; `date` is per local day; `--by branch` leaves out the `(none)` row, the Requests with no branch recorded, in `--json` too, and stderr gives its cost and Requests (`Not shown: (none) $1.20, 34 requests`); `--include-none` prints it, and is a usage error with any other DIM or without `--by`; shares stay shares of the full total, so without it they can add up to less than 100%; `--json`: a list of `{DIM, cost, requests, share}`; `--by project` prints each Project by the name `project list` prints, which `--project` takes, on every `show` that offers it, and `--json` adds the encoded folder name as `key`), `session` lists the top Sessions behind the Extension (id, name, cost; `--json` adds `name`; at most 200 rows), an unknown DIM exits 2 and lists the valid ones, and `list` has no `--by` (there, and on `session list`, `project list` and `drains list`, it exits 2 and names a `show <item> --by` command); `--session` as on `extensions list`; `--project` too; `--started-since` as on `session list`
claude-cost startup list [--kind system --kind tool | --kind system,tool] [--period last7|week|month|all] [--since TIME|Nd [--until TIME]] [--sort KEY[:asc|:desc]]... [--top N | --all] [--min-FIELD N] [--max-FIELD N] [--include-unknown-uses] [--include-unknown-sessions-used] [--session ID] [--project PROJECT] [--started-since TIME|Nd] [--by plugin [--include-none]] [--json]  # what sessions and Subagents start with (the system prompt, built-in tools, skills, agents, instruction files and one row of reminders): estimated tokens per start and Startup context cost, costliest first; estimates carry a leading `~` (JSON: `est_` fields). KEY is a column name (kind, name, tokens, cost, main_cost, subagent_cost, sessions_loaded, sessions_used, uses, last loaded; default cost; the old keys main, subagent, loaded and used still work until the next major release, with a notice on stderr); sorting (see above) happens before `--top`. stderr echoes `Period:`, `Kinds:`, `Sort:` and `Data roots:`; `--since`/`--until` give a custom Period as on `extensions list`; a row's Session counts are `sessions_loaded` and `sessions_used` in `--json` (also `loaded` and `used` until the next major release); `--json` adds `kinds` and `sort` next to `period`, whose `start` and `end` are dates, a time with its offset where you gave one, or null with `--period all`; each tool of an MCP server's `tools` has `uses` and `last_used` as on `startup show`, and the reminders have their types in `parts`; `--session` works as on `extensions list`, and `--json` also adds `sessions` (null without it); `--project` works as on `extensions list`, and `--json` also adds `projects` (names; null without it); `--started-since` as on `session list`, and `--json` also adds `started_since` (null without it). `--by plugin` prints one row per Plugin with everything it loads (its skills, agents and MCP servers): plugin, items, tokens (the median per start of their sum), cost, main cost, subagent cost, sessions loaded and sessions used (distinct Sessions), uses and last loaded, all of which `--sort` takes, by the keys above; `--kind` narrows the items counted. A skill or agent belongs to the Plugin in `<plugin>:<name>` (a first part with a `/` is a skill scoped to a folder, not a Plugin; a folder of one level, `web:deploy`, looks like a Plugin and is shown as one), and a server `plugin_<plugin>_<server>` to the longest Plugin name with a skill or agent in the store that fits; with none, or when two Plugins fit alike (a server's name cannot tell `a-b` from `a_b`), it is shown under its whole name. The items of no Plugin are the `(none)` row, left out by default: stderr gives its cost and number of items, and `--include-none` prints it. Text that a Plugin's hooks add at the start is not counted, as the transcript does not name the Plugin. `--json` has `plugins` and `plugins_total` in place of `items` and `items_total`. Any other `--by` on this list exits 2 and points to `startup show <item> --by`. Value filters (see above) answer which items are large and little used: `claude-cost startup list --since 30d --min-tokens 100 --max-uses 9 --include-unknown-uses`; `uses` and `sessions_used` differ at zero, as a Session can run under a skill it never invoked, so "never used" is `--max-sessions-used 0`; with `--by plugin` the Plugin's own row is compared; `items_total` and `plugins_total` count the rows that pass, `totals` do not change, and `--json` has the filters as `value_filters` (`{key, min, max, include_unknown}`, empty without any)
claude-cost startup show <item> [--period last7|week|month|all | --since TIME|Nd [--until TIME]] [--by root|project|date|model|subagent|branch|surface|component|session] [--root R] [--session ID] [--project PROJECT] [--started-since TIME|Nd] [--include-none] [--json]  # one Startup item as a `field: value` block; an MCP server adds a table of its instructions and each tool's tokens and cost, with each tool's uses in the Period and its last use in all history (`--json`: `uses` and `last_used` in `tools`); the Session filters narrow both, the Period only the uses. A tool never used shows 0 uses. Where the transcript of an older call is gone, the call has no tool name, so a tool of that server with no use that can be told shows `—` (`null`), not 0. A count beside such calls is the least it can be. The reminders add a table of their types, with the deny rules of auto mode apart as `deny_rules` (`--json`: `parts`); their costs add up to the item's, while each one's tokens are a median over the starts that loaded it, so they need not add up over several. ITEM is named as in `extensions show`; an instruction file works by its absolute path (`/abs/path/CLAUDE.md`) or as `instructions//abs/path/CLAUDE.md`, and an item literally named `list` as `skill/list`. A known item with nothing under the Period and filters (one the Session did not load, say) exits 0, prints no text (`--json`: zero figures; with `--by`, `[]`) and says on stderr when it was last loaded; an unknown name exits 1. `--by DIM` prints one row per value of DIM instead, as on `extensions show` but each row has the item's tokens (`~`; `--json`: `est_tokens`; the median over the Streams with a Request in that slice that carried it, so a description cut short in one Project shows as fewer tokens there) and its (estimated, `~`) Startup context cost within that slice, with requests and its share of the item's cost; `--session` as on `extensions list`; `--project` too; `--started-since` as on `session list`; `--by branch` leaves out `(none)` as on `extensions show`
claude-cost serve      # dashboard on http://127.0.0.1:8765/; reuses an open Chrome tab (macOS), else opens one
claude-cost serve --browser=none  # same, without opening a browser (or BROWSER=none)
claude-cost --version  # installed version
claude-cost update [--yes] [--dry-run]  # install the latest release, backing up and upgrading your data
claude-cost uninstall [--purge|--keep-data] [--dry-run]  # remove claude-cost; asks before deleting your data unless a flag answers
claude-cost migrate    # upgrade the data store to this version's format (also done automatically on use)
claude-cost root list [--json]    # every Data root: name, path, account, Desktop session store
claude-cost root add <path> [--name N] [--desktop-store DIR] [--json]   # check, save to config.toml, read it; for a root already added it reads it again (exit 1 if --name or --desktop-store differs)
claude-cost root rename <root> <new_name> [--json]   # <root> is a name or a path
claude-cost root remove <root> [--yes] [--dry-run] [--json]  # also deletes its requests from the store; Spotlights stay
claude-cost ingest --root <root>        # use only this Data root (repeat the flag for several); `--json` prints {"requests": N}

# Spotlights from Bash (any Claude session can drive these; no LLM or Jira inside claude-cost)
claude-cost spotlight list [--sort KEY[:asc|:desc]]... [--min-FIELD N] [--max-FIELD N] [--json]   # aligned table; KEY is a column (id, name, key, kind, locked, total, sessions, includes; default total, high to low); stderr echoes `Period: all time`, `Sort:` and `Data roots:`; `--dismissed` lists Dismissed keys instead and exits 2 with `--sort`, `--root` or a value filter, which it would ignore
claude-cost spotlight show <spotlight> [--json]
claude-cost spotlight rename <spotlight> <new_name>     # any Spotlight; names need not be unique
claude-cost spotlight search <text> [--json]        # same ranking as the web picker; prints full session ids
claude-cost spotlight create <new_name> [--session ID]... [--include SPOTLIGHT]... [--json]   # prints the new id: id=$(claude-cost spotlight create NAME)
claude-cost spotlight add <spotlight> <session>...         # Picked sessions
claude-cost spotlight remove <spotlight> <session>...   # to delete a whole Spotlight, use `delete`
claude-cost spotlight include <spotlight> <spotlight>...   # Included spotlights, one level of nesting
claude-cost spotlight exclude <spotlight> <spotlight>...
claude-cost spotlight delete <spotlight> [--yes] [--dry-run] [--json]   # the whole Spotlight; to unpick sessions, use `remove`
# pick every session a search finds
claude-cost spotlight search PROJ-12 --json | jq -r '.[].id' | xargs -r claude-cost spotlight add "Sprint 5"
claude-cost spotlight lock|unlock|dismiss-key|restore-key|restore ...   # every changing spotlight command takes `--json` and prints the Spotlight id
```

Multi-value flags repeat the flag (`--root a --root b`); only `--kind`, which has a fixed list of values, also takes commas (`--kind skill,mcp`), so a Data root or Spotlight name may contain a comma. Repeats count once.

Destructive commands (`update`, `uninstall`, `root remove`, `spotlight delete`) ask only on a terminal. `--yes` answers for you (`uninstall` takes `--purge` or `--keep-data`), and `--dry-run` (`update`, `uninstall`, `root remove`, `spotlight delete`) prints what would change on stdout and changes nothing. Without a terminal and without such a flag they change nothing, name the flag to add on stderr and exit 2; the same holds for a refused or previewed run, which neither reads transcripts nor writes the store. A `spotlight` or `root` command that changes something prints only the changed id (`auto:<KEY>` for an Auto-spotlight, `include` and `exclude` print the including Spotlight) or Data root name on stdout, so `id=$(claude-cost spotlight create NAME)` works; the sentence saying what changed, and a cancelled `spotlight delete` or `root remove`, go to stderr. With `--json` a Spotlight command prints one object (`id`, `name`, `key`, `kind`, `locked`) and a `root` command the object `root list --json` prints; `--dry-run --json` adds `"dry_run": true` (and `requests` for `root remove`, null when the store cannot be read to count). Repeating a change prints the same as the first time. `--json` prints JSON on stdout (snake_case fields, costs as numbers in dollars, ISO dates, typed setting values) and suppresses the update notice; the `Data roots:` line stays on stderr. Reads never ingest: `today`, `week`, `drains`, `compact`, `extensions`, `startup`, `session`, `project`, `prices` and the read-only `spotlight` commands print `Last ingest: <YYYY-MM-DD HH:MM>` (your configured timezone) on stderr, and on a store that was never ingested, or that needs its one re-read after an update, print one `claude-cost:` line naming `claude-cost ingest`, print nothing on stdout and exit 1. `serve` and `root add` still read transcripts. A new price in `config.toml` reaches the figures at the next `claude-cost ingest` too. A slow step shows its progress on stderr only: after half a second a bar (or a spinner with the seconds so far) on a terminal that is erased when done, and after about two seconds one plain line per step (`claude-cost: finding Drains and Opportunities`, `working out Startup costs`, `ranking Extensions`, `learning Compact thresholds`, `downloading and installing`, `upgrading your data`, `reading transcripts`) otherwise. This covers `drains`, `compact`, `startup`, `extensions`, `update`, `ingest`, `serve` at start and `root add`; a quick run shows nothing.

Every Spotlight command takes a Spotlight by id, key or name (a name only while exactly one Spotlight has it; otherwise it fails listing the ids). Spotlight commands read the store as the last ingest left it (run `claude-cost ingest` first for fresh sessions; a session id the store doesn't know fails with that advice and changes nothing), call the same `QueryService` operations as the web, and on a bad name, session id or nesting print one `claude-cost: ...` line to stderr and exit 1; a name that several Spotlights have exits 2 and lists their ids. Repeating a change already made (`add`, `include`, `exclude`, `lock`, `unlock`, `dismiss-key`, `restore`, `restore-key`) exits 0 with the same output; `remove` rejects a session id that is neither known nor picked and changes nothing, and `delete` of a Spotlight that is gone exits 1. `--json` shapes: `list` is an array of `{id, name, key, kind, total, requests, sessions, includes, first_activity, last_activity}`; `show` is that object plus `picked` (ids), `included` (`{id, name, kind, cost, sessions}`) and `members` (`{id, label, cost, requests, joined_as, picked, key_matched, via}`); `search` is an array of `{id, label, cost, kind}`.

## Limitations

claude-cost counts only what local Claude Code transcripts record, so it can come in below your bill:

- **This machine only.** Sessions on other machines, in the cloud or in CI are not counted.
- **Claude Code only.** Cowork and Chat usage is not counted.
- **Deleted transcripts.** A request counts only if it was ingested before its transcript was removed (for example by Claude Code's `cleanupPeriodDays` or a deleted worktree). `ingest --rebuild` re-reads only the transcripts that still exist, so it drops those requests.
- **Runs that leave no transcript in a Data root.** `claude plugin eval` runs its sessions in a sandbox, so their cost is not counted, whether you start them by hand or from a Claude session.
- **Static prices.** Prices come from a table in `pricing.py` and are not fetched or updated automatically. Each model has a single price with no history, so a price change also reprices past requests. A model missing from the table costs $0 and is listed under "Unpriced models". A price override in `config.toml` replaces the whole entry, including any long-context rate.
- **Cache-write duration.** When a transcript records cache writes without splitting them into 5-minute and 1-hour writes, the unsplit part is priced at the 5-minute rate.
- **Web searches.** A search whose result carries no count is treated as one search, and a search that errored costs nothing. Tokens the search backend may use are not counted. The $0.01 fee assumes Anthropic API billing; Bedrock has no server-side search.
- **Agents started as a main session.** A main session started as an agent (`claude --agent <name>`) is not counted as that agent: only Subagents are, so its spend is not in the agent's row.
- **MCP result cost is an estimate.** Claude Code records no attribution for MCP servers, so a server's cost is its tool results' share of each later request's input cost (input, cache writes and cache reads, never output), from the result's size at about 2.5 characters per token on models from Claude 4.7 on (3.6 on older ones, by each request's own model), until a compact or clear. A result a Subagent summarises still counts at its full size in the Subagent's own stream. Images in a result are sized as about one token, so an image-heavy server's cost is understated.
- **Skills in older transcripts.** Transcripts from older Claude Code versions don't record which skill a request ran under, so those requests have no Skill (Explore shows them as "(none)" under Extension with only Skills selected), while their Skill calls still count as uses for the Unused startup item finding.

## Developer conventions

**Stack:** Python >= 3.11 managed with `uv`, SQLite (stdlib), Flask with server-rendered Jinja pages, Chart.js 4.4.7 vendored at `src/claude_cost/static/vendor/` (no CDN, no Node build), pytest.

**Network:** the only network call is the daily update check: one request to the GitHub Releases API for the latest release, which sends no usage data or identifiers. Turn it off with `update_check = false` in `config.toml` or `CLAUDE_COST_UPDATE_CHECK=0`.

**Run tests:** `uv run pytest -q` (includes a `uv tool install` check that uses temp `UV_TOOL_DIR`/`UV_TOOL_BIN_DIR`).

**Layout** (`src/claude_cost/`):

| Module | Role |
|---|---|
| `config.py` | `load_config(env)`: Data roots, store path, timezone, port from `config.toml` |
| `sources.py` | finds transcripts under a Data root (on-disk shapes live here) |
| `ingest.py` | parses transcripts, writes Requests to the store |
| `ownership.py` | ADR-0001 owner rule |
| `pricing.py` | dated price table, `price_request` |
| `store.py` | SQLite schema, ordered migration steps (`MIGRATIONS`) + `connect` |
| `findings/` | Drains and Opportunities, with their thresholds |
| `spotlights.py` | Spotlight logic (pure): keys, membership, Included spotlights, picker ranking |
| `query.py` | `QueryService`, the only source of numbers for web and CLI |
| `web.py` / `templates/` / `static/` | Flask adapter (`create_app`) |
| `cli.py` | argparse adapter (`main`), including the `spotlight` group and `update`, `uninstall`, `migrate` |
| `releases.py` | the latest GitHub Release, version comparison, the daily update check and its cache |
| `installer.py` | `Installer` and `Dashboard`: the `uv tool` install/uninstall/migrate and dashboard stop/start |

**Rules:** the web and CLI never query SQLite directly; they call `QueryService`. Config, clock, server and browser are injected (`env`, `now`, `run_server`, `open_browser`, `focus_tab`, `probe_server`, `releases`, `installer`, `dashboard`, `ask`) so tests never touch real state. Tests never use real `~/.claude` or user config: an autouse fixture in `tests/conftest.py` points `HOME`, `CLAUDE_COST_CONFIG_DIR` and `CLAUDE_COST_DATA_DIR` at temp dirs. `CLAUDE_COST_CONFIG_DIR` / `CLAUDE_COST_DATA_DIR` also work for real use.

**Add a dimension (group-by/filter):** add the column through a store migration (below) and the insert in `ingest.py`, expose a query method on `QueryService` that groups by it, test it through the service.

**Change the store schema:** append one function to `MIGRATIONS` in `store.py` that takes the store from version N-1 to N (it runs inside the migration transaction: no `commit`, no `executescript`). Never edit `SCHEMA` (the version-1 shape) or an earlier step. The store's `PRAGMA user_version` is the number of steps applied; opening a store runs every pending step in one transaction (a failure rolls all back and leaves the file unchanged), and a store with a newer version than the code knows is refused. `claude-cost migrate` opens the configured store and migrates it; every other command migrates through the same path. Test with a real SQLite file in the previous shape (see `tests/test_store_migrations.py`).

**Add a page:** add a method to `QueryService` for the data, a route in `web.py`, a template in `templates/`, and a line in `tests/test_adapters.py` that loads the page.

**Add a CLI command:** add a `sub.add_parser(...)` and a `cmd_*` function in `cli.py` that calls `QueryService`; add a smoke test calling `cli.main([...], env=..., now=..., out=...)`.

**Add a price/model:** append a `PriceEntry` (with `effective_from`) to `PRICE_TABLE` in `pricing.py`.

**Fixture helpers** (`tests/helpers.py`, fixtures in `tests/conftest.py`):

```python
def test_x(root, service_for):                    # root = synthetic Data root in tmp_path
    root.write_transcript("proj", "sess-1", [req("m1", "2026-10-30T01:00:00Z", output=1_000_000)])
    root.write_subagent_transcript("proj", "sess-1", "a1", [...])
    svc = service_for(root)                       # ingests into a temp store, UTC QueryService
    assert svc.daily_spend(day, day)[0].cost == pytest.approx(20.0)
```

`req(...)` takes `model`, `input`, `output`, `cache_read`, `write_5m`, `write_1h`, `lines` (streamed split), `session_id` (record `sessionId`, for copies). `write_transcript(..., extra_lines=[raw lines])` injects corrupt or other record types. For CLI/web tests use `configure(root)` (writes a temp `config.toml`, returns env) and `NOW` from `conftest`.
