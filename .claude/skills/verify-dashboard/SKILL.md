---
name: verify-dashboard
description: Launch the claude-cost Dashboard from a worktree against real Claude data, on its own port and store, isolated from the user's own. Use when verifying or running a change in the Dashboard.
---

# Launch the claude-cost Dashboard

Serve the worktree on its own port and store; the Data roots stay the real `~/.claude` (read only). Port 8799 keeps clear of the default 8765, so the user's own Dashboard keeps running.

Ports 8799 and 8798 belong to this skill alone. A listener on either is a leftover run: stop it first, because `serve` on a busy port prints `Already serving` and exits 0, and the old build would answer the checks.

```bash
lsof -tiTCP:8799,8798 -sTCP:LISTEN | xargs kill 2>/dev/null   # leftover runs
S=$(mktemp -d); echo "$S"; mkdir -p $S/cfg $S/data && printf 'port = 8799\n' > $S/cfg/config.toml
src=~/.local/share/claude-cost/store.sqlite
[ -f $src ] && sqlite3 $src ".backup '$S/data/store.sqlite'"   # consistent copy, even mid-ingest
CLAUDE_COST_CONFIG_DIR=$S/cfg CLAUDE_COST_DATA_DIR=$S/data uv run claude-cost serve --browser=none   # run in background
```

Shell variables do not carry between calls: use the printed path for `$S` in later commands.

- The first page load ingests whatever the store lacks before it answers: 1-2 s on a seeded store, ~2-3 minutes on an empty one. On a fresh worktree `uv` installs dependencies first, so the port refuses connections for a few seconds. Wait with `curl -s -o /dev/null --retry 30 --retry-connrefused --retry-delay 2 -m 120 http://127.0.0.1:8799/` and repeat it until it answers, rather than one long wait.
- To compare with `main`, serve the main checkout on another port (8798) with a copy of the same store in a second data dir.
- A custom Period (`/?period=custom&start=YYYY-MM-DD&end=YYYY-MM-DD`) before the earliest request gives the empty case; one starting on the earliest day gives an empty baseline.
- The sticky nav covers a card scrolled to the top, so scroll up a little before taking a screenshot.
- Stop the Dashboards as soon as the last check is done, before reporting back: `lsof -tiTCP:8799,8798 -sTCP:LISTEN | xargs kill; rm -rf <S>`. `-sTCP:LISTEN` spares the browser's open connections; never touch 8765. The `rm` removes the copy of the user's store.
