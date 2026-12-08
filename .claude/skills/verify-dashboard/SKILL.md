---
name: verify-dashboard
description: Launch the claude-cost Dashboard from a worktree against real Claude data, on its own port and store, isolated from the user's own. Use when verifying or running a change in the Dashboard.
---

# Launch the claude-cost Dashboard

Serve the worktree on its own port and store; the Data roots stay the real `~/.claude` (read only). Port 8799 keeps clear of the default 8765, so the user's own Dashboard keeps running.

```bash
S=$(mktemp -d); mkdir -p $S/cfg $S/data && printf 'port = 8799\n' > $S/cfg/config.toml
cp ~/.local/share/claude-cost/store.sqlite $S/data/ 2>/dev/null   # seed from the user's store when it exists
CLAUDE_COST_CONFIG_DIR=$S/cfg CLAUDE_COST_DATA_DIR=$S/data uv run claude-cost serve --browser=none   # run in background
```

- The first page load ingests whatever the store lacks before it answers: 1-2 s on a seeded store, ~2-3 minutes on an empty one. On a fresh worktree `uv` installs dependencies first, so the port refuses connections for a few seconds. Wait with `curl -s -o /dev/null --retry 30 --retry-connrefused --retry-delay 2 -m 120 http://127.0.0.1:8799/` and repeat it until it answers, rather than one long wait.
- To compare with `main`, serve the main checkout on another port (8798) with a copy of the same store in a second data dir.
- A custom Period (`/?period=custom&start=YYYY-MM-DD&end=YYYY-MM-DD`) before the earliest request gives the empty case; one starting on the earliest day gives an empty baseline.
- The sticky nav covers a card scrolled to the top, so scroll up a little before taking a screenshot.
- Stop the Dashboards as soon as the last check is done, before reporting back: `lsof -ti :8799,8798 | xargs kill`. Kill only these ports, never 8765.
