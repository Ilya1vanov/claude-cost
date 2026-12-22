---
name: startup-optimize
description: Reviews every item of Claude Code's startup context with claude-cost (tokens, cost, use, what to do about it) and applies the changes the user approves. Use when the user wants to shrink what Claude Code loads into every session.
disable-model-invocation: true
---

# Optimize the Startup context

The Startup context is what Claude Code loads into every Session before any use. List every item of it, recommend what to do with each, and let the user decide.

Copy this checklist into your reply and tick each step when it is done. Do the steps in order.

- [ ] 1. Set up
- [ ] 2. Start the "before" Session
- [ ] 3. List every item
- [ ] 4. Find out what each used item was used for
- [ ] 5. Fill in the review and pass the coverage check
- [ ] 6. Present every row; the user decides
- [ ] 7. Show all diffs, then apply the approved ones
- [ ] 8. Start the "after" Session and report the difference

In the commands, `<folder>` stands for the temporary folder of step 1. Write its literal path: shell variables do not survive between your commands. When `claude-cost` or `uv` is not on PATH, use the full path in its place, also as the scripts' argument. Run the scripts only with `uv run --no-project python`: this machine may have no `jq`, and on a fresh Mac `python3` prompts to install the Xcode tools.

## 1. Set up

Run `claude-cost --version`. The version must be later than 0.12.0.

- **Not installed:** ask the user whether to run claude-cost's install script, `https://raw.githubusercontent.com/Ilya1vanov/claude-cost/main/install.sh`. On yes, run it with the command under Install in `https://raw.githubusercontent.com/Ilya1vanov/claude-cost/main/README.md`.
- **0.12.0 or earlier:** ask whether to update. On yes, run `claude-cost update --yes`.

If the user says no, stop and say that the analysis needs a later `claude-cost`. If auto mode blocks the command, stop and ask the user to run it, or to approve it under Recently blocked in `/permissions`; reach the result no other way. Then check `--version` again, and stop if it is still not later than 0.12.0: the newer Release is not out yet.

Then create the temporary folder, outside any repo, since the review holds real usage data. Then read the history into the store (other commands never do) and list the Data roots, the Claude config folders it reads:
```
mktemp -d
claude-cost ingest
claude-cost root list
```

Ask the user, in one message: which Data roots (all of them by default, or one), and when they last changed their Claude Code config, such as skills, Plugins, MCP servers, settings or instruction files (a date or time, or skip).

The Period is the last 30 days. The **filters** are `--root <name>` when the user picked one, and `--started-since <time>` when they gave a time. Add the filters to every `startup` and `extensions` command below.

With `--started-since`, only Sessions started since then count, for use too. Soon after a change, items used now and then look unused: say so, and weigh it before recommending that anything be removed.

Done when `ingest` has exited 0 and you know the folder and the filters.

## 2. Start the "before" Session

Not written yet. Go on to step 3.

## 3. List every item

Save this as `<folder>/rows.py`:
```python
# rows.py
import json, re, subprocess, sys
from datetime import date, timedelta
from pathlib import Path
cost, folder, since, *filters = sys.argv[1:]
folder = Path(folder)
KINDS = ("system", "tool", "mcp", "skill", "agent", "instructions", "reminders", "plugin")

def listing(period, *extra):
    command = [cost, "startup", "list", "--all", "--json", *period, *filters, *extra]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"{' '.join(command)}\n{done.stderr}")
    return json.loads(done.stdout)

def ident(row):
    return f"plugin/{row['plugin']}" if "plugin" in row else f"{row['kind']}/{row['name']}"

def last_uses(found, key, *extra):
    """The last day each used row was used: one listing per day, newest first."""
    pending, days = {ident(r) for r in found[key] if r["uses"]}, {}
    day = date.fromisoformat(found["period"]["end"][:10])
    first = date.fromisoformat(found["period"]["start"][:10])
    while pending and day >= first:
        for row in listing(["--since", str(day), "--until", str(day)], *extra)[key]:
            if row["uses"] and ident(row) in pending:
                days[ident(row)] = str(day)
                pending.remove(ident(row))
        day -= timedelta(days=1)
    return days
items = listing(["--since", since])
plugins = listing(["--since", since], "--by", "plugin")
(folder / "items.json").write_text(json.dumps(items))
(folder / "plugins.json").write_text(json.dumps(plugins))
days = {**last_uses(items, "items"), **last_uses(plugins, "plugins", "--by", "plugin")}
# MCP tools whose use is unknown, per server and per Plugin
unknown = {}
keys = {re.sub(r"\W", "_", p["plugin"]).lower(): p["plugin"] for p in plugins["plugins"]}
for item in items["items"]:
    lost = sum(t["uses"] is None for t in item.get("tools", []))
    if lost:
        unknown[ident(item)] = lost
        owners = [k for k in keys if k == item["name"] or item["name"].startswith(f"plugin_{k}_")]
        if owners:
            owner = f"plugin/{keys[max(owners, key=len)]}"
            unknown[owner] = unknown.get(owner, 0) + lost

def cell(value):
    return " ".join(str(value).split()).replace("|", "\\|")

def use(row):
    """The `uses` and `last use` cells."""
    lost = unknown.get(ident(row), 0)
    if row["uses"] is None:
        return "can't be seen", "can't be seen"
    if row["uses"]:
        uses = f"{row['uses']} (+{lost} tools unknown)" if lost else str(row["uses"])
        return uses, days.get(ident(row), "unknown")
    return ("unknown", "unknown") if lost else ("0", "none in Period")
every = items["items"] + plugins["plugins"]
lines = [f"# Startup items, {items['period']['start'][:10]} to {items['period']['end'][:10]}"]
number = 0
for kind in KINDS:
    group = [r for r in every if ident(r).split("/", 1)[0] == kind]
    if not group:
        continue
    header = "| # | item | est. tokens | uses | last use | used for | description | recommendation |"
    lines += ["", f"## {kind}", "", header, "|" + "---|" * 8]
    print(f"\n{kind}: # | item | est. tokens | uses | last use")
    for row in group:
        number += 1
        shown = [str(number), cell(ident(row)), f"~{row['est_tokens']}", *use(row)]
        lines.append("| " + " | ".join(shown + ["", "", ""]) + " |")
        print(" | ".join(shown))
(folder / "review.md").write_text("\n".join(lines) + "\n")
# MCP tools grouped by name prefix, for wildcard rules; and what the deny rules cost
for item in items["items"]:
    groups = {}
    for tool in item.get("tools", []):
        groups.setdefault(re.match(r"[^_-]*[_-]?", tool["name"])[0], []).append(tool)
    if groups:
        print(f"\ntools of {ident(item)}:")
    for prefix, tools in sorted(groups.items()):
        seen = [f"{t['name']} {'unknown' if t['uses'] is None else t['uses']}" for t in tools if t["uses"] != 0]
        name = f"{prefix}*" if len(tools) > 1 and prefix[-1] in "_-" else ", ".join(t["name"] for t in tools)
        print(f"  {name} ({len(tools)} tools, ~{sum(t['est_tokens'] for t in tools)}): "
              + (f"used or unknown: {', '.join(seen)}" if seen else "all unused"))
    for part in item.get("parts", []):
        if part["name"] == "deny_rules":
            print(f"\nauto mode's deny rules: ~{part['est_tokens']} tokens, ~${part['est_cost']:.2f} in the Period")
print(f"\n{len(items['items'])} items, {len(plugins['plugins'])} Plugins; review file: {folder / 'review.md'}")
```

Run it with the folder, the Period and then the filters. It runs one listing per day to date the last uses, which can take several minutes: give it your longest timeout, or run it in the background.
```
uv run --no-project python <folder>/rows.py claude-cost <folder> 30d
```

It saves both listings as JSON and writes `<folder>/review.md`, one row per Startup item and per Plugin, grouped by kind. Read what it prints; leave the JSON files out of your context. Done when it prints the review file's path.

## 4. Find out what each used item was used for

Not written yet. Leave the "used for" column empty.

## 5. Fill in the review and pass the coverage check

Write `<folder>/cells.json` yourself, in one file, with every row of the review keyed by its item exactly as printed. A cell may also hold `used_for`. For the description, use what you know of the item from your own context, and write `unclear` when you know nothing.
```json
{"skill/<name>": {"description": "one line", "recommendation": "keep"}}
```

### Recommendations

Recommend the cheapest option that keeps the item reachable. An item in use where it loads is `keep`. Unknown use is not zero: never treat an item or tool with unknown use as unused.

- **Skills:** first `"skillOverrides": {"<skill>": "user-invocable-only"}` in a settings file, which keeps `/<skill>` working; `"off"` only when the user would not type it either. A skill's listing size differs by project, because long listings are cut short: check with `claude-cost startup show skill/<name> --since 30d --by project`. `skillOverrides` does not reach a Plugin's skills (named `<plugin>:<skill>`): decide those through the Plugin. `"disableBundledSkills": true` turns off all the skills Claude Code ships with.
- **Agents:** deny an unused one with `"Agent(<name>)"` in `permissions.deny`. A Plugin's agent goes with its Plugin.
- **MCP tools:** deny a whole group at once, `"mcp__<server>__<group>"` in `permissions.deny`, where `<group>` is a name such as `list_*` that `rows.py` printed with `all unused`. Under auto mode every deny rule is repeated in a reminder: a rule for one deferred tool saves about 22 tokens and adds about 17, so recommend none.
- **Server names:** the item name is normalised (lowercase, `_` for other signs). Take the exact spelling for a rule or a command from your tool names (`mcp__<server>__<tool>`) or `claude mcp list`.
- **Existing deny rules:** give their cost, printed above as auto mode's deny rules. Suggest dropping rules that only save context and save less than they cost. A rule that blocks a risky action stays.
- **Where is it used?** For a server, `claude-cost extensions show mcp/<name> --since 30d --by project`. For a Plugin, `claude-cost startup list --by plugin --all --since 30d --project <project> --json` in each Project that loads it, sent to a file. `startup show --by project` shows where an item loads, not where it is used. An empty result does not prove there was no use when some is unknown.
- **Plugin used in one project:** `"enabledPlugins": {"<plugin>@<marketplace>": true}` in that project's `.claude/settings.local.json` and `false` in the user's settings. `claude plugin list` gives the key.
- **MCP server used in one project:** add it there with `claude mcp add --scope local` and remove it from the user scope with `claude mcp remove <name> --scope user`. For a `.mcp.json` server, list it in `"disabledMcpjsonServers"`; any server can be switched off for one project with `/mcp disable <server>`.
- **Plugin or server used nowhere, and no use unknown:** turn the Plugin off (`enabledPlugins` `false`), or remove the server with `claude mcp remove <name> --scope <local|project|user>`. `"disableClaudeAiConnectors": true` turns off all claude.ai connectors.
- **Built-in tools:** use Claude Code's own switch where there is one: `"autoMemoryEnabled": false`, `"disableWorkflows": true`, `"enableArtifact": false`, `"disableRemoteControl": true`, `"env": {"CLAUDE_CODE_DISABLE_CRON": "1"}`. Otherwise deny an unused tool by its bare name in `permissions.deny`, which removes it from context. Under auto mode, only when its definition is larger than the rule's ~17 tokens.
- **Instruction files:** their use cannot be seen, so report size. For a large one, suggest first cutting what Claude can work out from the code, then moving rarely needed parts into a skill or into `.claude/rules/<topic>.md` with `paths:` frontmatter. An `@` import saves nothing.
- **System prompt and reminders:** `nothing to remove directly`. **A Plugin's items:** the Plugin row carries the decision; point their rows to it.

### Merge and check

Save this as `<folder>/merge.py`:
```python
# merge.py
import json, re, sys
from pathlib import Path
folder = Path(sys.argv[1])
COLUMNS = {"used_for": 5, "description": 6, "recommendation": 7}
cells = json.loads((folder / "cells.json").read_text())
lines, unused = [], set(cells)
for line in (folder / "review.md").read_text().splitlines():
    row = [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]
    if row and row[0].isdigit():
        item = row[1].replace("\\|", "|")
        unused.discard(item)
        for name, value in cells.get(item, {}).items():
            row[COLUMNS[name]] = " ".join(str(value).split()).replace("|", "\\|")
        line = "| " + " | ".join(row) + " |"
    lines.append(line)
if unused:
    sys.exit("cells.json names no row of the review: " + ", ".join(sorted(unused)))
(folder / "review.md").write_text("\n".join(lines) + "\n")
print("merged")
```

Save this as `<folder>/check.py`:
```python
# check.py
import json, re, sys
from collections import Counter
from pathlib import Path
folder = Path(sys.argv[1])
# cell -> (its column, whether this listed item or Plugin needs it)
REQUIRED = {"recommendation": (7, lambda item: True)}
problems, expected = [], {}
for key in ("items", "plugins"):
    found = json.loads((folder / f"{key}.json").read_text())
    if len(found[key]) != found[f"{key}_total"]:
        problems.append(f"{key}.json holds {len(found[key])} of {found[f'{key}_total']}: list with --all")
    for item in found[key]:
        expected[f"plugin/{item['plugin']}" if key == "plugins" else f"{item['kind']}/{item['name']}"] = item
rows = []
for line in (folder / "review.md").read_text().splitlines():
    row = [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]
    if row and row[0].isdigit():
        rows.append((row[1].replace("\\|", "|"), row))
count = Counter(item for item, _ in rows)
problems += [f"missing: {item}" for item in expected if item not in count]
problems += [f"duplicate: {item}" for item, n in count.items() if n > 1]
problems += [f"not listed: {item}" for item in count if item not in expected]
for item, row in rows:
    for cell, (column, needed) in REQUIRED.items():
        if item in expected and needed(expected[item]) and not row[column]:
            problems.append(f"no {cell}: {item}")
if problems:
    sys.exit("\n".join(problems))
plugins = sum(item.startswith("plugin/") for item in expected)
items = len(expected) - plugins
print(f"{items} of {items} items reviewed, {plugins} of {plugins} Plugins")
```

Then run both:
```
uv run --no-project python <folder>/merge.py <folder>
uv run --no-project python <folder>/check.py <folder>
```

For each item the check names, fix its entry in `cells.json` and run both again. A `missing`, `duplicate` or `--all` line means the review was damaged: run `rows.py` again, then both.

Done when the check prints `N of N items reviewed`. Present nothing before that.

## 6. Present every row; the user decides

Put the whole review in your reply: one table per kind with every row, however long, so the user never has to ask for the rest. With it, give the check's `N of N items reviewed` line, the path of `review.md`, and the limits of the figures: `~` marks an estimate, text a Plugin's hooks add at the start is not counted, and, when you used `--started-since`, its caveat from step 1.

Ask which recommendations to apply, by row number. Done when the user has answered.

## 7. Show all diffs, then apply the approved ones

Not written yet. Change no settings: stop after step 6.

## 8. Start the "after" Session and report the difference

Not written yet.
