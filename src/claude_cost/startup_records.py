"""Startup records reader (#201): the only place that knows Claude Code's transcript record
formats for the Startup context. It takes one attachment and returns the Startup item parts it
loads. Later kinds (MCP servers, skills, agents, instructions) extend `read`, not the callers."""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    # system | tool | mcp | skill | agent | instructions | reminders, or no item: prompt (the first prompt, for
    # Unaccounted tokens), snapshot (a tools snapshot was read) and boundary (a compaction, stored by ingest)
    kind: str
    name: str
    # what the characters are: text | definition | deferred (a tool's name) | deferred-line (the rest
    # of its line) | instructions | removed | <reminder type>; an MCP server's tool parts are
    # "definition:<tool>" / "deferred:<tool>" / "deferred-line:<tool>"
    part: str
    zone: str      # place in the prompt: "front" (tools, system prompt) or "rest" (the reminders after it)
    chars: int
    at_start: bool  # applies from the start of the Stream, not from the record's own time
    denied: int = 0  # of `chars`, the deny rules' (auto mode reminder): ingest stores them apart


def base_part(part: str) -> str:
    """A stored part without its suffixes (ingest `_store_startup`): "#<time>" tells a part after a
    removal from the one before it, "@<time>" one announced after that compact boundary."""
    return part.partition("@")[0].partition("#")[0]


def boundary_of(part: str) -> float:
    """The compact boundary a stored part was announced after, -infinity when before the first."""
    at = part.partition("@")[2]
    return float(at) if at else float("-inf")


def restarts(kind: str, part: str) -> bool:
    """Whether a compact boundary ends the part until it is announced again: MCP servers' parts and
    deferred tools. Everything else keeps counting (ADR-0015)."""
    return kind == "mcp" or (kind == "tool" and part.startswith("deferred"))


def tool_of(part: str) -> str | None:
    """The tool of an MCP server's part, or None for the server's instructions or whole server."""
    return base_part(part).partition(":")[2] or None


def server_key(name: str) -> str:
    """Normalise an MCP server (display name or the `mcp__<server>__` segment) for matching: the
    same server is written differently in different records."""
    return "".join(c if c.isalnum() else "_" for c in name).lower()


def mcp_name(name: str) -> tuple[str, str]:
    """(server key, tool) of an `mcp__<server>__<tool>` name."""
    _, server, tool = (name.split("__", 2) + ["", ""])[:3]
    return server_key(server), tool


def _compact(value) -> int:
    """Characters of a definition as compact JSON, the form the token rates were fitted on."""
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False))


def _snapshot(att: dict) -> list[Item]:
    items = []
    blocks = [b for b in att.get("systemPrompt") or [] if isinstance(b, str)]
    if blocks:
        items.append(Item("system", "system prompt", "text", "front", sum(map(len, blocks)), True))
    for tool in att.get("tools") or []:
        name = tool.get("name") if isinstance(tool, dict) else None
        if not isinstance(name, str):
            continue
        if name.startswith("mcp__"):  # a tool of an MCP server's Startup item
            server, short = mcp_name(name)
            if server and short:
                items.append(Item("mcp", server, f"definition:{short}", "front",
                                  _compact(tool.get("schema") or {}), True))
            continue
        # `schema` is the whole definition, name and description included: measure it alone
        items.append(Item("tool", name, "definition", "front", _compact(tool.get("schema") or {}), True))
    return items


def _deferred(att: dict) -> list[Item]:
    # a name loaded through tool search (`surfacedNames`) still counts: only its definition, which
    # arrives later and is a cost of use, is left out
    names = att.get("addedNames") or []
    lines = att.get("addedLines") or []  # what was sent: each name, or "name: description"
    if len(lines) != len(names):
        lines = names
    items = []
    for n, line in zip(names, lines):
        if not isinstance(n, str):
            continue
        # the name and the rest of its line break into tokens at different rates: a part each
        more = len(line) - len(n) if isinstance(line, str) and line.startswith(n) else 0
        if n.startswith("mcp__"):
            server, short = mcp_name(n)
            if not server or not short:
                continue
            kind, name, tool = "mcp", server, f":{short}"
        else:
            kind, name, tool = "tool", n, ""
        items.append(Item(kind, name, f"deferred{tool}", "rest", len(n), False))
        if more:
            items.append(Item(kind, name, f"deferred-line{tool}", "rest", more, False))
    # a removal is a part without characters, of one tool: the tool stops counting at the next compaction
    for n in att.get("removedNames") or []:
        if not isinstance(n, str):
            continue
        if n.startswith("mcp__"):
            server, short = mcp_name(n)
            if server and short:
                items.append(Item("mcp", server, f"removed:{short}", "rest", 0, False))
        else:
            items.append(Item("tool", n, "removed", "rest", 0, False))
    return items


def _mcp_instructions(att: dict) -> list[Item]:
    items = [Item("mcp", server_key(n), "instructions", "rest", len(b), False)
             for n, b in zip(att.get("addedNames") or [], att.get("addedBlocks") or [])
             if isinstance(n, str) and isinstance(b, str)]
    # a removal is a part without characters: the server stops counting at the next compaction
    return items + [Item("mcp", server_key(n), "removed", "rest", 0, False)
                    for n in att.get("removedNames") or [] if isinstance(n, str)]


# attachments Claude Code adds at the start that no other Startup item covers: one "reminders" row
REMINDER_TYPES = frozenset({
    "session_context", "date", "environment", "model", "credential_org", "auto_mode", "auto_mode_rules",
    "command_permissions", "advisor_tool", "output_style_instructions", "output_style",
    "remote_session_change", "total_tokens_reminder", "plan_mode", "session_cron_carry"})


def _text_chars(value) -> int:
    """Characters of every string inside a record: its text, without the keys around it."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(_text_chars(v) for v in value.values())
    if isinstance(value, list):
        return sum(_text_chars(v) for v in value)
    return 0


_DENY_HEADING = "Denied tool calls, as tool or tool(pattern):"


def _denied_chars(text: str) -> int:
    """Characters of the deny rules in the auto mode reminder: their heading and the list under it."""
    lines = text.split("\n")
    if _DENY_HEADING not in lines:
        return 0
    start = lines.index(_DENY_HEADING)
    end = start + 1
    while end < len(lines) and lines[end].startswith("- "):
        end += 1
    return len("\n".join(lines[start:end]))


def _reminder(att: dict) -> list[Item]:
    chars = _text_chars({k: v for k, v in att.items() if k != "type"})
    denied = _denied_chars(str(att.get("text") or "")) if att["type"] == "auto_mode_rules" else 0
    return [Item("reminders", "reminders", att["type"], "rest", chars, False, denied)] if chars else []


def _skills(att: dict) -> list[Item]:
    """Each "- name: description" or "- name (label): description" of the listing. A name may hold a colon and a description may run
    over lines that start with a dash too, so only a line that starts with a listed name begins a
    skill. A listing without names ends a name at the first ": "."""
    names = {n for n in att.get("names") or [] if isinstance(n, str)}
    skills: dict[str, int] = {}
    current = None
    for line in str(att.get("content") or "").rstrip().split("\n"):
        name = None
        if line.startswith("- "):
            text = line[2:]
            if names:
                heads = [text] + [text[:i] for i in range(len(text) - 1, 0, -1) if text[i] == ":" or text[i:i + 2] == " ("]
                name = next((h for h in heads if h in names and h not in skills), None)  # the longest
            else:
                name = text.split(": ", 1)[0]
        if name:
            current = name
            skills[name] = len(line)
        elif current:
            skills[current] += 1 + len(line)
    return [Item("skill", n, "text", "rest", chars, False) for n, chars in skills.items()]


def _agents(att: dict) -> list[Item]:
    return [Item("agent", t, "text", "rest", len(l), False)
            for t, l in zip(att.get("addedTypes") or [], att.get("addedLines") or [])
            if isinstance(t, str) and isinstance(l, str)]


def _instructions(att: dict) -> list[Item]:
    return [Item("instructions", f["path"], "text", "rest", len(f.get("content") or ""), False)
            for f in att.get("files") or []
            if isinstance(f, dict) and isinstance(f.get("path"), str)]


def read(att: dict) -> list[Item]:
    kind = att.get("type")
    if kind == "prompt_snapshot":
        return _snapshot(att)
    if kind == "deferred_tools_delta":
        return _deferred(att)
    if kind == "mcp_instructions_delta":
        return _mcp_instructions(att)
    if kind == "skill_listing":
        return _skills(att)
    if kind == "agent_listing_delta":
        return _agents(att)
    if kind == "instructions":
        return _instructions(att)
    if kind in REMINDER_TYPES:
        return _reminder(att)
    return []
