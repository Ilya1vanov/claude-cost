"""Startup records reader (#201): the only place that knows Claude Code's transcript record
formats for the Startup context. It takes one attachment and returns the Startup item parts it
loads. Later kinds (MCP servers, skills, agents, instructions) extend `read`, not the callers."""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    kind: str      # system | tool (more to come)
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


def read(att: dict) -> list[Item]:
    kind = att.get("type")
    if kind == "prompt_snapshot":
        return _snapshot(att)
    if kind == "deferred_tools_delta":
        return _deferred(att)
    return []
