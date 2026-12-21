# CLI nouns list, show one item, and echo their filters

`startup`, `extensions`, `drains`, `prices` and `spotlight` each grew their own way of printing a table, showing one row and choosing a Period. An agent could not tell which Period, kinds or Data roots a result covered without re-reading its own command line. So every reporting noun now has the same shape:

- `claude-cost <noun> list [OPTIONS]` prints the table. `claude-cost <noun> show <item>` prints one item. `show` is used everywhere, including nouns that have no other verbs, so the surface stays the same as nouns gain verbs. `spotlight` already has `rename`, `create` and others, which a bare positional would collide with.
- An item whose name is used by more than one kind is written `kind/name` (`mcp/claude_artifacts`). The part before the first `/` counts as a kind only when it names one. `:` cannot be the separator, because plugin skill and agent names contain it. An absolute file path starts with `/`, so it is never read as a kind. A bare name that matches more than one kind exits 2 and lists the qualified names. A name that matches nothing exits 1 and lists similar names. This holds for every noun, and for Data roots.
- `list` takes `--sort KEY --order asc|desc`. KEY is a column header, or its JSON key when the header has a space or slash (`last_loaded`), and the default order is the column's natural one: numbers high to low, text A to Z. Sorting happens before `--top`.
- `show` takes `--by DIM` and splits the item into a Breakdown, using the dimensions Explore uses.
- A Period is chosen with `--period` (presets) or with `--since/--until` (a Custom period, both ends included), never both.
- Every command prints one `Label: value` line on stderr for each filter it accepts, with the value in effect, defaults included: `Period`, `Kinds`, `Sort`, `Model`, `Data roots` (even with one root). Commands that accept no filter print none. stdout stays only data, so scripts and `--json` parse the same as before.
- Any step that can take more than half a second shows progress on stderr: a bar or spinner on a terminal, and one plain line per slow step without one.

The bare forms that came before (`startup`, `extensions`, `drains` and `prices` with no subcommand) still work, print a deprecation note on stderr, and are removed in the next major release.

## Considered Options

- `<noun> <item>` with no `show`: shorter, but it collides with the verbs of nouns like `spotlight`, so the CLI would have two shapes.
- `kind:name`: the dashboard uses it internally, but it is ambiguous with plugin names such as `plugin:skill`.
- Echo only filters the user set: shorter output, but a reader cannot see the defaults that shaped the result.
- Put the filters in the `--json` output instead of on stderr: it would change JSON shapes that scripts rely on.
