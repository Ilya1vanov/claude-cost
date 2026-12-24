# CLI nouns list, show one item, and echo their filters

`startup`, `extensions`, `drains`, `prices` and `spotlight` each grew their own way of printing a table, showing one row and choosing a Period. An agent could not tell which Period, kinds or Data roots a result covered without re-reading its own command line. So every reporting noun now has the same shape:

- `claude-cost <noun> list [OPTIONS]` prints the table. `claude-cost <noun> show <item>` prints one item. `show` is used everywhere, including nouns that have no other verbs, so the surface stays the same as nouns gain verbs. `spotlight` already has `rename`, `create` and others, which a bare positional would collide with.
- An item whose name is used by more than one kind is written `kind/name` (`mcp/claude_artifacts`). The part before the first `/` counts as a kind only when it names one. `:` cannot be the separator, because plugin skill and agent names contain it. An absolute file path starts with `/`, so it is never read as a kind. A bare name that matches more than one kind exits 2 and lists the qualified names. A name that matches nothing exits 1 and lists similar names; a finding id that was renamed is not such a name, and exits 2 like a removed command, naming the new id. Names are looked up in the whole store, not in the filtered rows: a known name with nothing under the filters exits 0 with an empty result, and stderr says so and when it was last active. This holds for every noun, and for Data roots.
- `list` takes `--sort KEY[:asc|:desc]`, repeated for up to three keys, the first one ranking first; a fourth is a usage error. KEY is a column header, or its JSON key when the header has a space or slash (`last_loaded`), and the default direction is the column's natural one: numbers high to low, text A to Z. Sorting happens before `--top`. `--json` objects that carry `sort` list every key in effect, the default one included, as `{key, direction}`.
- `session list`, `project list`, `startup list`, `extensions list`, `drains list` and `spotlight list` take value filters: `--min-{field} N` and `--max-{field} N` on their numeric columns (table below), where the field is the `--sort` key with dashes. Both limits are included and a row must pass every filter. They choose which rows are listed, after the rows are computed and before `--sort` and `--top`, so `share` and the totals do not change. A column states its value type, and the flags, the accepted form and the unit on stderr follow from it: money and counts are plain numbers, a token count may end in `k` or `M` (`1.5k`), a share is a percentage (`5` for 5%). The stored value is compared, not the rounded one on screen. A bad value or a minimum above its maximum exits 2 before the store is read. When no row passes, `list` exits 0 and says so. stderr always has one `Value filters:` line, `none` included. Dates, `locked` and `show` take none. `avoidable` is a range and is compared by its lower bound, as `--sort` does; the echo says `(lower bound)`.
- A row with no value in a filtered column passes neither a minimum nor a maximum. stderr counts the rows left out only for that, each once, and names the flags that list them (`Not shown: 12 rows with unknown uses (add --include-unknown-uses to include them)`). `--include-unknown-{field}` lets such rows pass the filters on that one field, and the echo says `(unknown included)`; without a limit on the field it exits 2. Only a column that can be unknown has it: `uses` and `sessions-used` (`startup list`), `avg-per-invocation` (`extensions list`), `avoidable` (`drains list`) and `main-peak-context` (`session list`). `uses` and `sessions-used` differ at zero: a Session can run under a skill it never invoked, so "never used" is `--max-sessions-used 0`.
- With `startup list --by plugin` the value filters compare the Plugin's own row, `items` included, which `--min-items` and `--max-items` take only there. They apply before the `(none)` row is left out, so a `(none)` row that fails them is not mentioned, and when it alone passes, stderr says that instead of "every row is (none)". `startup list --json` has the filters as `value_filters`, a list of `{key, min, max, include_unknown}`; `items_total` and `plugins_total` count the rows that pass, and `totals` do not change.
- `show` takes `--by DIM` where the item has spend to split, and splits it into a Breakdown, using the dimensions Explore uses. `--by project` prints the Project name, not the encoded folder name, so a row's value goes into `--project`; `--json` has the encoded one as `key`. It takes a Period where the figures belong to one. The table below says which noun takes what.
- A Period is chosen with `--period` (presets) or with `--since/--until` (a Custom period), never both. Both take a date or a date with a time: a date counts whole local days, both ends included, and a time is an exact moment, left out at the end. A time without an offset is in the configured timezone. The forms are `YYYY-MM-DD`, `YYYY-MM-DDTHH:MM[:SS]` with an optional `Z` or `±HH:MM`, and `Nd` (days back) for `--since`; an error lists them. A Period always selects Requests by their own time, in every noun. The default is the last 7 days in every noun that takes a Period, so a Drain that was fixed drops out of the default list; `--period all` counts all time.
- `--session`, `--project` and `--started-since` narrow the Requests further, and each combines with the others and with the Period. `--session` takes the full id of a Session or of any of its transcripts, and covers its Subagents but not its Side sessions or Forks. `--project` takes, in this order, the Project name every command prints, a folder path (absolute, `~` or `./`) or the folder name Claude Code encodes it as, and counts the Requests filed under that Project; a worktree is a Project of its own. Both can be repeated. `--started-since` takes what `--since` takes and keeps the Sessions whose first Request is not earlier; Subagents follow their Session. What Drains learned from history is not narrowed (ADR-0021).
- `startup list --by plugin` prints one row per Plugin instead of one per item. It is the only `--by` on a `list`, because a Plugin is a group of items and has no row to `show`. Any other `--by` on the `list` of a noun whose `show` takes `--by` exits 2 and names a `show <item> --by` command, and only `startup list --help` offers the flag.
- `drains show` with one of these filters leaves out the finding's detail line and table, which describe the whole finding, and says so on stderr.
- A Breakdown leaves out its `(none)` row, in `--json` too. `--include-none` brings it back, on `startup list --by plugin` and on `show --by` with a dimension that can have one; elsewhere it is a usage error. When a row is left out, stderr says so with its cost and Requests (`Not shown: (none) $1.20, 34 requests`; for Plugins, its number of items), and shares stay shares of the full total. A row that names something real, such as `(main)` for a Session's own Requests, is always shown.
- Every command prints one `Label: value` line on stderr for each filter it accepts, with the value in effect, defaults included: `Period`, `Session`, `Project`, `Started since`, `Kinds`, `Sort`, `Value filters`, `Model`, `Data roots` (even with one root). Commands that accept no filter print none. stdout stays only data, so scripts and `--json` parse the same as before.
- Any step that can take more than half a second shows progress on stderr: a bar or spinner on a terminal, and one plain line per slow step without one.

What each noun accepts, besides `--json`, which all of them take:

| Noun | `list` | `show` |
| --- | --- | --- |
| `session` | Period, Session filters, value filters, `--sort`, `--top`, `--all`, `--root` | Period, `--by`, `--root` |
| `project` | Period, Session filters, value filters, `--sort`, `--top`, `--all`, `--root` | Period, `--by`, `--root` |
| `startup` | Period, Session filters, `--kind`, `--by plugin`, value filters, `--sort`, `--top`, `--all`, `--root` | Period, Session filters, `--by`, `--root` |
| `extensions` | Period, Session filters, `--kind`, value filters, `--sort`, `--top`, `--root` | Period, Session filters, `--by`, `--root` |
| `drains` | Period, Session filters, value filters, `--sort`, `--top`, `--root` | Period, Session filters, `--by`, `--root` |
| `prices` | `--sort` | nothing: a price has no spend to split |
| `spotlight` | value filters, `--sort`, `--root`; `--dismissed` with none of them | `--root`: a Spotlight's total is lifetime |
| `root`, `config` | nothing: short lists of settings | no `show`; `config get` reads one setting |

Session filters are `--session`, `--project` and `--started-since`; `session list` and `project list` take only the last two.

Fields with value filters:

| Command | Fields |
| --- | --- |
| `session list` | `cost`, `requests`, `share`, `main-peak-context` |
| `project list` | `sessions`, `cost`, `requests`, `share` |
| `startup list` | `tokens`, `cost`, `main-cost`, `subagent-cost`, `sessions-loaded`, `sessions-used`, `uses`; with `--by plugin` also `items` |
| `extensions list` | `cost`, `requests`, `share`, `invocations`, `avg-per-invocation` |
| `drains list` | `attributed`, `avoidable`, `requests`, `sessions` |
| `spotlight list` | `total`, `sessions`, `includes` |

A flag that would have no effect is a usage error, not ignored: `spotlight list --dismissed` with `--sort`, `--root` or a value filter exits 2. `today`, `week` and `compact` are single reports with no items, so they have neither `list` nor `show`.

A noun with no subcommand prints its help on stderr and exits 2. For `startup`, `extensions`, `drains`, `prices` and `config`, which once ran without one, the last line names the replacement. A noun takes no flags of its own, so flags go after the subcommand, and every flag is written in full: an earlier or shortened flag exits 2 and says what to write. Each command has one form; the older ones, `skills` among them, were removed in 1.0. The exception, until the next major version: `startup list --sort` still takes `main`, `subagent`, `loaded` and `used` beside `main_cost`, `subagent_cost`, `sessions_loaded` and `sessions_used`, with a notice on stderr that names the new key.

The same rules hold for every command, reporting or not:

- The thing a command acts on is a positional, named after what it is (`spotlight`, `session`, `root`, `key`, `model`; `item` only where several kinds are possible). A flag narrows what a command covers, so `--root` means "use only this Data root" on reports and on `ingest` alike.
- A flag that takes several values can be repeated. Only a flag with a fixed list of values, such as `--kind`, also accepts them separated by commas, because Spotlight names, Data root names and paths can contain commas.
- A command that changes an item prints only that item's id or name on stdout, one line, so the next command can use it. Sentences, progress and "cancelled" go to stderr. `ingest`, `migrate` and `config set` print their result line instead, and a `--dry-run` preview is data, so it stays on stdout.
- `spotlight` and `root` commands that change something, `config set` and `ingest` take `--json` and print one object with the field names `list --json` or `config get --json` uses. With `--dry-run` it also has `"dry_run": true`.
- Repeating a change that is already made exits 0 with the same stdout. A name that does not exist exits 1, so a typo is never taken for success.
- `remove` takes something out of a set and `delete` destroys it. `root remove` is the exception: it also deletes the root's requests from the store, so it confirms first (ADR-0013).

## Considered Options

- One generic `--min KEY:N` for value filters: fewer flags, but harder to guess, and `--help` could not say which keys or forms each takes. A pair of flags per field is found by name and rejects a field the command does not have.
- An expression such as `--where 'cost>=5'`: an unquoted `>` redirects the output to a file.
- `<noun> <item>` with no `show`: shorter, but it collides with the verbs of nouns like `spotlight`, so the CLI would have two shapes.
- `kind:name`: the dashboard uses it internally, but it is ambiguous with plugin names such as `plugin:skill`.
- Echo only filters the user set: shorter output, but a reader cannot see the defaults that shaped the result.
- Put the filters in the `--json` output instead of on stderr: it would change JSON shapes that scripts rely on.
- `--sort uses,asc`: a comma means "another value" in `--kind skill,mcp`, so `--sort uses,cost` would look valid and fail.
- Prefixes of Session ids: `session list` prints full ids to copy, so a prefix would only add an ambiguous case.
- `--session` and `--project` on `today` and `week`: they are fixed reports, and `session show` answers it for one Session.
- A `plugin/<name>` row among the Startup items: it would count its items twice.
- All time as the default of `drains`: it kept showing Drains that were already fixed.
- Several items in one `show`: asked for because `--by` was slow, which is fixed at its cause instead.
- Commas in every multi-value flag: one rule, but a Spotlight or Data root with a comma in its name could not be named.
- One `<verb> <kind>/<id>` line for every change: readable, but it breaks `id=$(claude-cost spotlight create X)`.
- Silence on success: the next command would have to look the id up.
- Reading ids from stdin (`-`) or an ids-only output: `search --json | jq -r '.[].id' | xargs claude-cost spotlight add X` already does it, with no new flags.
- Rename `spotlight add` and `remove` to `pick` and `unpick`, after Picked session: clearer, but not worth another round of deprecations.
