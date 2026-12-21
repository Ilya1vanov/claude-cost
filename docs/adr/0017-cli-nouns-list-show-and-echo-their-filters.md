# CLI nouns list, show one item, and echo their filters

`startup`, `extensions`, `drains`, `prices` and `spotlight` each grew their own way of printing a table, showing one row and choosing a Period. An agent could not tell which Period, kinds or Data roots a result covered without re-reading its own command line. So every reporting noun now has the same shape:

- `claude-cost <noun> list [OPTIONS]` prints the table. `claude-cost <noun> show <item>` prints one item. `show` is used everywhere, including nouns that have no other verbs, so the surface stays the same as nouns gain verbs. `spotlight` already has `rename`, `create` and others, which a bare positional would collide with.
- An item whose name is used by more than one kind is written `kind/name` (`mcp/claude_artifacts`). The part before the first `/` counts as a kind only when it names one. `:` cannot be the separator, because plugin skill and agent names contain it. An absolute file path starts with `/`, so it is never read as a kind. A bare name that matches more than one kind exits 2 and lists the qualified names. A name that matches nothing exits 1 and lists similar names. This holds for every noun, and for Data roots.
- `list` takes `--sort KEY --order asc|desc`. KEY is a column header, or its JSON key when the header has a space or slash (`last_loaded`), and the default order is the column's natural one: numbers high to low, text A to Z. Sorting happens before `--top`.
- `show` takes `--by DIM` where the item has spend to split, and splits it into a Breakdown, using the dimensions Explore uses. It takes a Period where the figures belong to one. The table below says which noun takes what.
- A Period is chosen with `--period` (presets) or with `--since/--until` (a Custom period, both ends included), never both.
- Every command prints one `Label: value` line on stderr for each filter it accepts, with the value in effect, defaults included: `Period`, `Kinds`, `Sort`, `Model`, `Data roots` (even with one root). Commands that accept no filter print none. stdout stays only data, so scripts and `--json` parse the same as before.
- Any step that can take more than half a second shows progress on stderr: a bar or spinner on a terminal, and one plain line per slow step without one.

What each noun accepts, besides `--json`, which all of them take:

| Noun | `list` | `show` |
| --- | --- | --- |
| `startup` | Period, `--kind`, `--sort`, `--top`, `--all`, `--root` | Period, `--by`, `--root` |
| `extensions` | Period, `--kind`, `--sort`, `--top`, `--root` | Period, `--by`, `--root` |
| `drains` | Period, `--sort`, `--top`, `--root` | Period, `--by`, `--root` |
| `prices` | `--sort` | nothing: a price has no spend to split |
| `spotlight` | `--sort`, `--root`; `--dismissed` with neither | `--root`: a Spotlight's total is lifetime |
| `root`, `config` | nothing: short lists of settings | no `show`; `config get` reads one setting |

A flag that would have no effect is a usage error, not ignored: `spotlight list --dismissed` with `--sort`, `--order` or `--root` exits 2. `today`, `week` and `compact` are single reports with no items, so they have neither `list` nor `show`.

A noun with no subcommand prints its help on stderr and exits 2. The bare forms that came before (`startup`, `extensions`, `drains`, `prices` and `config` with no subcommand) still work, print a deprecation note on stderr, and are removed in the next major release.

The same rules hold for every command, reporting or not:

- The thing a command acts on is a positional, named after what it is (`spotlight`, `session`, `root`, `key`, `model`; `item` only where several kinds are possible). A flag narrows what a command covers, so `--root` means "use only this Data root" on reports and on `ingest` alike.
- A flag that takes several values can be repeated. Only a flag with a fixed list of values, such as `--kind`, also accepts them separated by commas, because Spotlight names, Data root names and paths can contain commas.
- A command that changes an item prints only that item's id or name on stdout, one line, so the next command can use it. Sentences, progress and "cancelled" go to stderr. `ingest`, `migrate` and `config set` print their result line instead, and a `--dry-run` preview is data, so it stays on stdout.
- `spotlight` and `root` commands that change something, `config set` and `ingest` take `--json` and print one object with the field names `list --json` or `config get --json` uses. With `--dry-run` it also has `"dry_run": true`.
- Repeating a change that is already made exits 0 with the same stdout. A name that does not exist exits 1, so a typo is never taken for success.
- `remove` takes something out of a set and `delete` destroys it. `root remove` is the exception: it also deletes the root's requests from the store, so it confirms first (ADR-0013).

## Considered Options

- `<noun> <item>` with no `show`: shorter, but it collides with the verbs of nouns like `spotlight`, so the CLI would have two shapes.
- `kind:name`: the dashboard uses it internally, but it is ambiguous with plugin names such as `plugin:skill`.
- Echo only filters the user set: shorter output, but a reader cannot see the defaults that shaped the result.
- Put the filters in the `--json` output instead of on stderr: it would change JSON shapes that scripts rely on.
- Commas in every multi-value flag: one rule, but a Spotlight or Data root with a comma in its name could not be named.
- One `<verb> <kind>/<id>` line for every change: readable, but it breaks `id=$(claude-cost spotlight create X)`.
- Silence on success: the next command would have to look the id up.
- Reading ids from stdin (`-`) or an ids-only output: `search --json | jq -r '.[].id' | xargs claude-cost spotlight add X` already does it, with no new flags.
- Rename `spotlight add` and `remove` to `pick` and `unpick`, after Picked session: clearer, but not worth another round of deprecations.
