"""Startup records reader (#201): the only place that knows Claude Code's transcript record
formats for the Startup context. It takes one attachment and returns the Startup item parts it
loads. Later kinds (MCP servers, skills, agents, instructions) extend `read`, not the callers."""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    kind: str      # system | tool | skill | agent | instructions | reminders (mcp to come)
    name: str
    part: str      # what the characters are: text | definition | deferred
    zone: str      # place in the prompt: "front" (tools, system prompt) or "rest" (the reminders after it)
    chars: int
    at_start: bool  # applies from the start of the Stream, not from the record's own time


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
        if not isinstance(name, str) or tool.get("server") or name.startswith("mcp__"):
            continue  # an MCP server's tools are its own Startup item
        # `schema` is the whole definition, name and description included: measure it alone
        items.append(Item("tool", name, "definition", "front", _compact(tool.get("schema") or {}), True))
    return items


def _deferred(att: dict) -> list[Item]:
    surfaced = set(att.get("surfacedNames") or [])  # loaded through tool search: a cost of use
    return [Item("tool", n, "deferred", "rest", len(n), False)
            for n in att.get("addedNames") or []
            if isinstance(n, str) and not n.startswith("mcp__") and n not in surfaced]


# attachments Claude Code adds at the start that no other Startup item covers: one "reminders" row
REMINDER_TYPES = frozenset({
    "session_context", "date", "environment", "model", "credential_org", "auto_mode", "auto_mode_rules",
    "command_permissions", "advisor_tool", "output_style_instructions", "output_style",
    "remote_session_change"})


def _text_chars(value) -> int:
    """Characters of every string inside a record: its text, without the keys around it."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(_text_chars(v) for v in value.values())
    if isinstance(value, list):
        return sum(_text_chars(v) for v in value)
    return 0


def _reminder(att: dict) -> list[Item]:
    chars = _text_chars({k: v for k, v in att.items() if k != "type"})
    return [Item("reminders", "reminders", att["type"], "rest", chars, False)] if chars else []


def _skills(att: dict) -> list[Item]:
    names = [n for n in att.get("names") or [] if isinstance(n, str)]
    lines = [l for l in str(att.get("content") or "").split("\n") if l.startswith("- ")]
    if len(lines) != len(names):  # take the name from the line itself
        names = [l[2:].split(":", 1)[0] for l in lines]
    return [Item("skill", n, "listing", "rest", len(l), False) for n, l in zip(names, lines)]


def _agents(att: dict) -> list[Item]:
    return [Item("agent", t, "listing", "rest", len(l), False)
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
    if kind == "skill_listing":
        return _skills(att)
    if kind == "agent_listing_delta":
        return _agents(att)
    if kind == "instructions":
        return _instructions(att)
    if kind in REMINDER_TYPES:
        return _reminder(att)
    return []
