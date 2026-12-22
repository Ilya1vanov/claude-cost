---
name: verifier-claude-cost
description: Run claude-cost (CLI and dashboard) against an isolated store to check a change at runtime. Use when verifying a change by running the app.
---

# Verify claude-cost

Never run a branch build against the owner's store: it migrates the schema. The default Data root is `~/.claude`; always set `data_roots` to the folder the owner allows.

```bash
V=$(mktemp -d); mkdir -p $V/cfg
printf 'data_roots = ["<allowed root>"]\ndesktop_session_stores = []\nport = <free port>\n' > $V/cfg/config.toml
export CLAUDE_COST_DATA_DIR=$V/data CLAUDE_COST_CONFIG_DIR=$V/cfg CLAUDE_COST_UPDATE_CHECK=0
uv run claude-cost <subcommand>           # the first run ingests everything
uv run claude-cost serve --browser none   # in the background; stop it when done
```

- Browser: `uv run --no-project --with playwright python drive.py` with `chromium.launch(channel="chrome")`; no browser download needed.
- Time a second run too, and compare with `extensions list`: the slow queries only show on a large store.
- In Explore, follow a row's "sessions" link and compare its total with the row.
- The Data roots menu also uses `aria-expanded`; select page buttons by class.
- Output holds real usage data: keep it in `$V`, delete it afterwards, never commit it.
