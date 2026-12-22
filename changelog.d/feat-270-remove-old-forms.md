### Removed
- `claude-cost extensions` without `list`: use `claude-cost extensions list`.
- `claude-cost startup` without `list`: use `claude-cost startup list`.
- `claude-cost drains` without a subcommand: use `claude-cost drains list`, or `claude-cost drains show <id>` for a finding's formula, detail and rows.
- `claude-cost prices` without a subcommand: use `claude-cost prices list`.
- `claude-cost config` without a subcommand: use `claude-cost config list`.
- `claude-cost skills`: use `claude-cost extensions list --kind skill`. Its table has a `kind` and a `name` column instead of `skill`, and `--json` gives `kind` and `name` instead of `skill`.

### Changed
- **BREAKING** Flags go after the subcommand: write `claude-cost startup list --top 3`, not `claude-cost startup --top 3 list`. A flag before it exits 2 and shows the command to run.
- **BREAKING** Flags are no longer shortened: write `--since`, not `--sin`. A shortened flag exits 2 and names the full one, or each it could be.
- A noun run without a subcommand, such as `claude-cost session` or `claude-cost startup`, prints its help on stderr and exits 2. The help of every noun lists its subcommands one per line.
