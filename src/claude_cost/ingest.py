"""Ingest: reads main and Subagent transcripts of each Data root into the store.

A Subagent transcript is ingested like a main one but belongs to its parent Session
(its `file_stem` is the parent's stem); `subagent_files` marks it and holds its metadata.

Incremental: each transcript is read only from the byte offset where the last run
stopped (complete lines only). Every copy of a Request is kept in `request_copies`, and the
owner of a message id is decided across all copies by `ownership.pick_owner`, so an
appended file never re-adds or doubles a Request. Rows are never deleted when a
transcript disappears; `rebuild=True` re-reads every transcript that still exists and
recomputes all Requests from the kept copies.
"""
from __future__ import annotations

import bisect
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import cache, compact, computed_results, ownership, pricing, sources, spotlight_migration, startup, startup_records
from .localtime import price_day
from .spotlights import PROMPT_LIMIT
from .sql import COMPONENTS, CONTEXT_SQL, NOT_ADVISOR_SQL, compaction_times
from .tokens import estimate_tokens


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


# `meta` rows a store gets once it holds what a newer version records; a store lacking one re-reads
# every transcript once (Explore attributes, Turns, Subagent compactions keyed by stem and agent)
REBUILD_MARKERS = ("explore_dims", "turns", "subagent_compactions_v2", "advisor_calls",
                   "web_searches", "skill_attribution", "skill_invocations", "skill_confirmation",
                   "skill_body_link", "mcp_results", "mcp_result_chars", "startup_items", "tool_calls")
# The number of the latest change that needs transcripts read again, kept in `meta`: raise it for the
# next one, instead of adding a marker above. A store with none or a lower one re-reads once.
REREAD = 2
_REREAD_KEY = "transcripts_read"

RETENTION_DAYS = 60

def _result_text(content: object) -> str:
    """The text of a tool_result block's content: a string, or the text blocks of a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b["text"] for b in content
                       if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _rules_rows(conn: sqlite3.Connection, stem: str, agent: str, items: list[tuple]) -> list[tuple]:
    """The rows of a Stream's auto mode reminder: its deny rules (part "deny_rules") apart from the
    rest. Both come from the Stream's first record, so a later one adds nothing. A store from before
    the split holds that record as one row, which the two replace; where the transcript is gone the
    row stays whole."""
    first = next(((i, ts) for i, ts, _ in items if i.part == "auto_mode_rules"), None)
    if first is None:
        return []
    item, ts = first
    where = "FROM startup_items WHERE stem = ? AND agent_id = ? AND kind = 'reminders' AND part = 'auto_mode_rules'"
    stored = conn.execute(f"SELECT ts_epoch, chars {where}", (stem, agent)).fetchone()
    if stored is not None:
        if not item.denied or tuple(stored) != (ts, item.chars):  # not this record, whole
            return []
        conn.execute(f"DELETE {where}", (stem, agent))
    return [(stem, agent, item.kind, item.name, part, item.zone, ts, chars)
            for part, chars in ((item.part, item.chars - item.denied), ("deny_rules", item.denied)) if chars]


def _store_startup(conn: sqlite3.Connection, stem: str, agent: str, items: list[tuple],
                   boundaries: list[float], resumed: bool) -> None:
    """The first of a Stream's items wins. A full tool snapshot read in an earlier batch (or by
    an earlier read of the same file) rules it: built-in definitions come from the Stream's first
    one, MCP definitions from the first one of each stretch between compact boundaries.

    `items` are (item, time, the compact boundary before it in the batch or None) and `boundaries`
    the batch's own. A compaction ends MCP servers and deferred tools until they are announced
    again, so their parts after one are new rows ("@<boundary time>"), and each boundary read is
    noted: a Stream without the notes (its transcript gone) keeps its parts. File order decides
    which side of a boundary a record is on, as an announcement can be stamped before it. A
    `resumed` read goes on after the last boundary noted."""
    carried = conn.execute("SELECT MAX(ts_epoch) FROM startup_items WHERE stem = ? AND agent_id = ? "
                           "AND kind = 'boundary'", (stem, agent)).fetchone()[0] if resumed else None
    # the stretches whose snapshot was read before this batch (a store from before the snapshots
    # were noted shows it by its definitions)
    defined_stretches = {startup_records.boundary_of(r[0]) for r in conn.execute(
        "SELECT part FROM startup_items WHERE stem = ? AND agent_id = ? "
        "AND (kind = 'snapshot' OR part LIKE 'definition%')", (stem, agent))}
    # the Stream's first tools snapshot counts from its start, also when it follows a compaction: the
    # boundary it follows when this batch holds it and it is the Stream's first, else None
    first_snapshot_boundary = None if defined_stretches else next(
        (carried if b is None else b for i, _, b in items if i.kind == "snapshot"), None)
    # A removed MCP server or deferred tool that is added again counts again from its return: a
    # part written after a removal is a new row (its part gets "#<removal time>"), and a later
    # removal is one too. A record that removes and adds one replaces it, so a part of the removal's
    # time is after it. A removal is of a whole server (no tool) or of one deferred tool.
    removals: dict[tuple, list[float]] = {}
    for kind, name, part, ts in conn.execute(
            "SELECT kind, name, part, ts_epoch FROM startup_items WHERE stem = ? AND agent_id = ? "
            "AND (part LIKE 'removed%')", (stem, agent)):
        removals.setdefault((kind, name, startup_records.tool_of(part)), []).append(ts)
    # the parts stored from a time under whatever removal named them: a store that did not read deferred
    # removals named a return after the server's removal, which must not be stored again after the tool's
    announced = {(r[0], r[1], startup_records.base_part(r[2]), r[3]) for r in conn.execute(
        "SELECT kind, name, part, ts_epoch FROM startup_items WHERE stem = ? AND agent_id = ? "
        "AND part NOT LIKE '%@%'", (stem, agent))}
    for i, ts, _ in items:
        if i.part.startswith("removed"):
            removals.setdefault((i.kind, i.name, startup_records.tool_of(i.part)), []).append(ts)
    rows = [(stem, agent, "boundary", "", f"boundary@{ts}", "rest", ts, 0) for ts in boundaries]
    rows += _rules_rows(conn, stem, agent, items)
    for i, ts, boundary in items:
        if i.part == "auto_mode_rules":
            continue
        boundary = carried if boundary is None else boundary
        part, tool = i.part, startup_records.tool_of(i.part)
        if i.kind == "snapshot":
            rows.append((stem, agent, i.kind, i.name, "snapshot" if boundary is None else f"snapshot@{boundary}",
                         i.zone, boundary or 0.0, 0))
            continue
        if part.startswith("definition"):
            stretch = float("-inf") if boundary is None else boundary
            if (i.kind == "tool" and defined_stretches) or (i.kind == "mcp" and stretch in defined_stretches):
                continue
            if boundary is not None and i.kind == "mcp":
                if boundary == first_snapshot_boundary:  # from the start, until the boundary takes over
                    rows.append((stem, agent, i.kind, i.name, part, i.zone, 0.0, i.chars))
                ts = boundary  # recorded after the first Request that follows it, in the prompt from it
        if part.startswith("removed"):
            if ts > min(removals[i.kind, i.name, tool]):
                part = f"{part}#{ts}"
        else:
            earlier = [t for key in {(i.kind, i.name, None), (i.kind, i.name, tool)}
                       for t in removals.get(key, ()) if t <= ts]
            if earlier:
                if boundary is None and (i.kind, i.name, i.part, ts) in announced:
                    continue
                part = f"{part}#{max(earlier)}"
            if boundary is not None and startup_records.restarts(i.kind, i.part):
                part = f"{part}@{boundary}"
        rows.append((stem, agent, i.kind, i.name, part, i.zone, ts, i.chars))
    conn.executemany("INSERT OR IGNORE INTO startup_items VALUES (?,?,?,?,?,?,?,?)", rows)


def _tool_results(rec: dict, ts: float, is_mcp: Callable[[str], bool]) -> list[tuple]:
    """(tool_use_id, ts, characters) of each tool_result block of a user record answering an MCP call
    (`is_mcp(tool_use_id)`). Characters, not tokens: the rate follows the model of the Request that
    carries the result (ADR-0016). Only the text is sized: an image block counts as nothing."""
    content = (rec.get("message") or {}).get("content")
    return [(blk["tool_use_id"], ts, len(_result_text(blk.get("content"))))
            for blk in (content if isinstance(content, list) else [])
            if isinstance(blk, dict) and blk.get("type") == "tool_result"
            and isinstance(blk.get("tool_use_id"), str) and is_mcp(blk["tool_use_id"])]


def _tool_uses(rec: dict, ts: float) -> list[tuple]:
    """(tool_use_id, kind, name, ts, tool) of each call in an assistant record; `tool` is an MCP
    call's tool, None for the other kinds."""
    content = (rec.get("message") or {}).get("content")
    out = []
    for blk in content if isinstance(content, list) else []:
        if not isinstance(blk, dict) or blk.get("type") != "tool_use" or not blk.get("id"):
            continue
        name = blk.get("name")
        if name == "Skill":
            skill = (blk.get("input") or {}).get("skill")
            if isinstance(skill, str) and skill:
                out.append((str(blk["id"]), "skill", skill, ts, None))
        elif isinstance(name, str) and name.startswith("mcp__") and name.count("__") >= 2:
            server, tool = startup_records.mcp_name(name)
            out.append((str(blk["id"]), "mcp", server, ts, tool or None))
        elif isinstance(name, str) and name and not name.startswith("mcp__"):  # a built-in tool: one use per distinct call id
            out.append((str(blk["id"]), "tool", name, ts, None))
    return out

_SURFACES = {"cli": "CLI", "claude-desktop": "Desktop", "sdk-cli": "SDK"}


def surface_of(entrypoint: object) -> str:
    """Map a record's `entrypoint` to a Surface; anything unrecognised is "Other"."""
    if isinstance(entrypoint, str):
        if entrypoint in _SURFACES:
            return _SURFACES[entrypoint]
        if entrypoint.startswith("sdk"):
            return "SDK"
    return "Other"


@dataclass
class Parsed:
    reqs: dict[str, dict] = field(default_factory=dict)
    relocated: bool = False
    links: set[str] = field(default_factory=set)  # other session ids of the same conversation
    compactions: list[tuple] = field(default_factory=list)  # (uuid, ts, trigger, pre, post)
    turns: list[tuple] = field(default_factory=list)  # (uuid, ts): prompts the user typed
    startup: list[tuple] = field(default_factory=list)  # (startup_records.Item, ts); ts 0 = from the Stream's start
    tools_seen: bool = False  # a full tool snapshot was read since the last boundary: a later one is ignored
    builtins_seen: bool = False  # one was read at all: later ones add no built-in tools
    uses: list[tuple] = field(default_factory=list)  # (tool_use_id, kind, name, ts, tool)
    results: list[tuple] = field(default_factory=list)  # (tool_use_id, ts, characters) of MCP tool_results
    commands: list[tuple] = field(default_factory=list)  # (uuid, ts, name): typed slash commands
    skill_bodies: set[str] = field(default_factory=set)  # parentUuids of isMeta records: a typed command's skill body
    search_calls: dict[str, str] = field(default_factory=dict)  # WebSearch tool_use_id -> message id
    search_results: dict[str, int] = field(default_factory=dict)  # tool_use_id -> searches it ran
    search_shaped: set[str] = field(default_factory=set)  # result ids that look like WebSearch's
    # Spotlight inputs (ticket #13): last custom title; first cwd, git branch and prompt
    title: str | None = None
    cwd: str | None = None
    branch: str | None = None
    prompt: str | None = None
    prompt_chars: int = 0  # the whole first prompt's length, for Unaccounted tokens


def _prompt_text(rec: dict, limit: int | None = PROMPT_LIMIT) -> str | None:
    """The real user prompt of a `user` record (not meta, not an injected `<...>` wrapper)."""
    if rec.get("type") != "user" or rec.get("isMeta"):
        return None
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, list):
        content = next((b.get("text") for b in content
                        if isinstance(b, dict) and b.get("type") == "text"), None)
    if isinstance(content, str) and content.strip() and not content.lstrip().startswith("<"):
        return content[:limit]
    return None


def _typed_text(text: object) -> bool:
    """Text a person typed: plain, or a slash command; not an injected `<...>` wrapper."""
    if not isinstance(text, str) or not text.strip():
        return False
    text = text.lstrip()
    if text.startswith("[Request interrupted by user"):  # written by Claude Code, not typed
        return False
    return not text.startswith("<") or text.startswith(("<command-name>", "<command-message>"))


def _turn(rec: dict) -> tuple[str, float] | None:
    """(uuid, ts) of a typed prompt; see `typed_prompt`."""
    prompt = typed_prompt(rec)
    return prompt[:2] if prompt else None


def typed_prompt(rec: dict) -> tuple[str, float, str] | None:
    """(uuid, ts, text) when the record is a prompt the user typed: a `user` record or a
    `queued_command` attachment (sent while Claude was working). Tool results, compaction
    summaries, hook/system injections, task notifications and Subagent messages are not."""
    kind = rec.get("type")
    if rec.get("isMeta") or rec.get("isCompactSummary") or rec.get("isSidechain") \
            or "forkedFrom" in rec:
        return None
    if kind == "user":
        text = (rec.get("message") or {}).get("content")
        if isinstance(text, list):  # blocks: any typed text counts, ignoring images; tool results have none
            text = next((t for t in (b.get("text") for b in text
                                     if isinstance(b, dict) and b.get("type") == "text")
                         if _typed_text(t)), None)
    elif kind == "attachment" and (rec.get("attachment") or {}).get("type") == "queued_command":
        text = rec["attachment"].get("prompt")
    else:
        return None
    origin = rec.get("origin") or (rec.get("attachment") or {}).get("origin")
    if isinstance(origin, dict) and origin.get("kind") != "human":
        return None
    if not _typed_text(text) or not isinstance(rec.get("uuid"), str):
        return None
    try:
        return rec["uuid"], _parse_ts(rec["timestamp"]).timestamp(), text
    except (KeyError, TypeError, ValueError):
        return None


_COMMAND_NAME = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")


def _skill_command(rec: dict, parsed: Parsed) -> None:
    """Typed slash commands and the skill-body records that confirm them as Skill invocations: a
    skill body is an `isMeta` record whose parent is the typed command record. A built-in's caveat
    comes before its command (as its parent), so it never has one."""
    if rec.get("isMeta"):
        parent = rec.get("parentUuid")
        if isinstance(parent, str) and parent:
            parsed.skill_bodies.add(parent)
        return
    uuid = rec.get("uuid")
    prompt = typed_prompt(rec)
    match = _COMMAND_NAME.search(prompt[2]) if prompt else None
    if prompt and match and isinstance(uuid, str) and uuid:
        parsed.commands.append((uuid, prompt[1], match.group(1)))


def _scan_meta(rec: dict, parsed: Parsed) -> None:
    title = rec.get("customTitle")
    if rec.get("type") == "custom-title" and isinstance(title, str) and title:
        parsed.title = title  # repeated; the last one wins
    for key, attr in (("cwd", "cwd"), ("gitBranch", "branch")):
        if getattr(parsed, attr) is None and isinstance(rec.get(key), str) and rec[key]:
            setattr(parsed, attr, rec[key])
    if parsed.prompt is None:
        full = _prompt_text(rec, None)
        if full is not None:
            parsed.prompt, parsed.prompt_chars = full[:PROMPT_LIMIT], len(full)


def _str_or_empty(value: object) -> str:
    return value if isinstance(value, str) else ""


def _tool_use(content: object, attribution_skill: object) -> tuple[set[str], set[str]]:
    """Tool names called in a message's content blocks, and the Skills used (Skill tool calls
    plus the line's `attributionSkill`)."""
    tools: set[str] = set()
    skills = {attribution_skill} if isinstance(attribution_skill, str) and attribution_skill else set()
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name = block.get("name")
        if isinstance(name, str) and name:
            tools.add(name)
            inp = block.get("input")
            if name == "Skill" and isinstance(inp, dict) and isinstance(inp.get("skill"), str):
                skills.add(inp["skill"])
    return tools, skills


def _write_split(usage: dict) -> tuple[int, int]:
    """(5m, 1h) cache write tokens of a usage block; writes without a split count as 5m."""
    total_w = usage.get("cache_creation_input_tokens") or 0
    cc = usage.get("cache_creation") or {}
    w1h = cc.get("ephemeral_1h_input_tokens") or 0
    w5m = cc.get("ephemeral_5m_input_tokens") or 0
    if w5m + w1h < total_w:
        w5m = total_w - w1h
    return w5m, w1h


UNKNOWN_ADVISOR_MODEL = "unknown"
_ADVISOR_TOKENS = ("input", "output", "cache_read", "write_5m", "write_1h")


def _merge_advisors(old: list[dict], new: list[dict]) -> None:
    """Fold a later streamed line's advisor entries into `old`: per entry the max of each token
    count (a partial first line grows), and entries a first line lacked are appended."""
    for i, a in enumerate(new):
        if i >= len(old):
            old.append(dict(a))
            continue
        for k in _ADVISOR_TOKENS:
            old[i][k] = max(old[i][k], a[k])
        if old[i]["model"] == UNKNOWN_ADVISOR_MODEL:
            old[i]["model"] = a["model"]


def _advisor_iterations(usage: dict) -> list[dict]:
    """The `advisor_message` entries of `usage.iterations`, in order (ADR-0009). The top-level
    usage already sums the executor's `message` entries; other entry types are ignored."""
    its = usage.get("iterations")
    out = []
    for it in its if isinstance(its, list) else []:
        if isinstance(it, dict) and it.get("type") == "advisor_message":
            w5m, w1h = _write_split(it)
            model = it.get("model")  # no usable model: keep the call, shown as an unpriced model
            out.append({"model": model if isinstance(model, str) and model else UNKNOWN_ADVISOR_MODEL, "input": it.get("input_tokens") or 0,
                        "output": it.get("output_tokens") or 0,
                        "cache_read": it.get("cache_read_input_tokens") or 0,
                        "write_5m": w5m, "write_1h": w1h})
    return out


# Tables holding what was read from one transcript, keyed by its path.
_PATH_TABLES = ("request_copies", "copy_advisors", "web_search_calls", "transcript_links")


def _search_calls(msg: dict, parsed: Parsed) -> None:
    """WebSearch tool_use ids of a streamed line, mapped to the message (Request) that issued them."""
    for blk in msg["content"] if isinstance(msg.get("content"), list) else []:
        if (isinstance(blk, dict) and blk.get("type") == "tool_use" and blk.get("name") == "WebSearch"
                and isinstance(blk.get("id"), str)):
            parsed.search_calls[blk["id"]] = msg["id"]


def _search_count(rec: dict, block: dict) -> int:
    """Searches a tool_result ran: 0 for an error, else an integer `toolUseResult.searchCount`
    (at least 0), or 1 when it has none."""
    if block.get("is_error"):
        return 0
    result = rec.get("toolUseResult")
    count = result.get("searchCount") if isinstance(result, dict) else None
    return max(0, count) if isinstance(count, int) and not isinstance(count, bool) else 1


def _looks_like_search(rec: dict) -> bool:
    """Whether a result's `toolUseResult` has WebSearch's own shape (a top-level `searchCount`, or
    `query` with `results`); an Agent result's `toolStats.searchCount` is nested, so it does not."""
    result = rec.get("toolUseResult")
    return isinstance(result, dict) and ("searchCount" in result
                                         or ("query" in result and "results" in result))


def _search_results(rec: dict, parsed: Parsed) -> None:
    """Every tool_result of a user line, by tool_use_id; storage keeps only those of WebSearch calls
    (or, when the call is not known yet, those shaped like a WebSearch result)."""
    content = (rec.get("message") or {}).get("content")
    for blk in content if isinstance(content, list) else []:
        if isinstance(blk, dict) and blk.get("type") == "tool_result" and isinstance(blk.get("tool_use_id"), str):
            parsed.search_results[blk["tool_use_id"]] = _search_count(rec, blk)
            if _looks_like_search(rec):
                parsed.search_shaped.add(blk["tool_use_id"])


def _parse_lines(lines: list[bytes], stem: str,
                 stored_mcp: frozenset[str] | set[str] = frozenset()) -> Parsed:
    """Group assistant lines by message id: first line wins, output = max over lines."""
    parsed = Parsed()
    reqs = parsed.reqs
    mcp_ids: set[str] = set()  # tool_use ids of MCP calls seen in these lines
    for raw in lines:
        try:
            rec = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue  # corrupt line
        if not isinstance(rec, dict):
            continue
        if "forkedFrom" not in rec:  # copied Fork history is the parent's, not this session's
            _scan_meta(rec, parsed)
        kind = rec.get("type")
        if kind == "relocated":
            parsed.relocated = True
            continue
        if kind == "continued-in":
            nxt = rec.get("continuedInSessionId")
            if isinstance(nxt, str) and nxt:
                parsed.links.add(nxt)
            continue
        if kind == "system" and rec.get("subtype") == "compact_boundary":
            meta = rec.get("compactMetadata")
            meta = meta if isinstance(meta, dict) else {}
            try:
                parsed.compactions.append((
                    str(rec["uuid"]), _parse_ts(rec["timestamp"]).timestamp(),
                    str(meta.get("trigger") or "manual"),
                    int(meta.get("preTokens") or 0), int(meta.get("postTokens") or 0)))
            except (KeyError, TypeError, ValueError):
                pass
            else:
                parsed.tools_seen = False
            continue
        turn = _turn(rec)
        if turn:
            parsed.turns.append(turn)
        if kind == "attachment":
            att = rec.get("attachment")
            if isinstance(att, dict):
                try:
                    ts = _parse_ts(rec["timestamp"]).timestamp()
                    items = startup_records.read(att)
                    if att.get("type") == "prompt_snapshot" and "tools" in att:
                        items = [i for i in items if not (i.part.startswith("definition") and (
                            parsed.builtins_seen if i.kind == "tool" else parsed.tools_seen))]
                        parsed.tools_seen = parsed.builtins_seen = True
                        # noted even when it lists no tools: after a boundary it is what shows that
                        # the definitions from before it are gone
                        items.append(startup_records.Item("snapshot", "", "tools", "front", 0, True))
                    boundary = parsed.compactions[-1][1] if parsed.compactions else None
                    parsed.startup.extend((i, 0.0 if i.at_start else ts, boundary) for i in items)
                except (KeyError, TypeError, ValueError):
                    pass
            continue
        if kind == "user":
            _search_results(rec, parsed)
            _skill_command(rec, parsed)
            try:
                parsed.results.extend(_tool_results(
                    rec, _parse_ts(rec["timestamp"]).timestamp(),
                    lambda tid: tid in mcp_ids or tid in stored_mcp))
            except (KeyError, TypeError, ValueError):
                pass
        if kind != "assistant":
            continue
        try:
            uses = _tool_uses(rec, _parse_ts(rec["timestamp"]).timestamp())
            parsed.uses.extend(uses)
            mcp_ids.update(u[0] for u in uses if u[1] == "mcp")
        except (KeyError, TypeError, ValueError):
            pass
        msg = rec.get("message") or {}
        usage = msg.get("usage")
        model = msg.get("model")
        mid = msg.get("id")
        if isinstance(mid, str) and mid:
            _search_calls(msg, parsed)  # usage-less lines too: the Request may come from another line
        if not usage or not mid or not model or model == "<synthetic>":
            continue
        out = usage.get("output_tokens") or 0
        tools, skills = _tool_use(msg.get("content"), rec.get("attributionSkill"))
        attributed = _str_or_empty(rec.get("attributionSkill"))
        if mid in reqs:
            reqs[mid]["output"] = max(reqs[mid]["output"], out)
            reqs[mid]["tools"] |= tools  # one streamed line per content block: union them
            reqs[mid]["skills"] |= skills
            reqs[mid]["attributed"] = reqs[mid]["attributed"] or attributed
            _merge_advisors(reqs[mid]["advisors"], _advisor_iterations(usage))
            continue
        fork = rec.get("forkedFrom")
        fork_sid = fork.get("sessionId") if isinstance(fork, dict) else None
        sid = fork_sid or rec.get("sessionId") or stem
        if not fork_sid and sid != stem:
            parsed.links.add(sid)  # resume or /clear copy: same conversation
        w5m, w1h = _write_split(usage)
        try:
            ts = _parse_ts(rec["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        reqs[mid] = {
            "session_id": sid,
            "is_copy": bool(fork_sid),
            "ts": ts,
            "model": model,
            "input": usage.get("input_tokens") or 0,
            "output": out,
            "cache_read": usage.get("cache_read_input_tokens") or 0,
            "write_5m": w5m,
            "write_1h": w1h,
            "surface": surface_of(rec.get("entrypoint")),
            "speed": usage.get("speed") or "standard",
            "inference_geo": usage.get("inference_geo") or "",
            "git_branch": _str_or_empty(rec.get("gitBranch")),
            "effort": _str_or_empty(rec.get("effort")),
            "tools": tools,
            "skills": skills,
            "attributed": attributed,
            "advisors": _advisor_iterations(usage),  # every streamed line repeats them
        }
    return parsed


def _read_new(path: Path, offset: int) -> tuple[list[bytes], int]:
    """Complete lines after `offset` and the new offset. A trailing partial line is left."""
    with path.open("rb") as fh:
        fh.seek(offset)
        data = fh.read()
    end = data.rfind(b"\n") + 1
    return data[:end].splitlines(), offset + end


def _store_copies(conn: sqlite3.Connection, path: Path, reqs: dict[str, dict]) -> None:
    for mid, r in reqs.items():
        # Existing copy (earlier part of the same file): keep its first line, raise output.
        conn.execute(
            "INSERT INTO request_copies (path, message_id, session_id, ts_epoch, model, "
            "input_tokens, output_tokens, cache_read_tokens, cache_write_5m_tokens, "
            "cache_write_1h_tokens, is_copy) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(path, message_id) DO UPDATE SET "
            "output_tokens = MAX(output_tokens, excluded.output_tokens)",
            (str(path), mid, r["session_id"], r["ts"].timestamp(), r["model"], r["input"],
             r["output"], r["cache_read"], r["write_5m"], r["write_1h"],
             1 if r["is_copy"] else 0))
        conn.execute("INSERT OR IGNORE INTO request_attrs VALUES (?,?,?)",
                     (mid, r["speed"], r["inference_geo"]))
        conn.execute("INSERT OR IGNORE INTO copy_surface VALUES (?,?,?)",
                     (str(path), mid, r["surface"]))
        conn.execute("INSERT OR IGNORE INTO request_dims VALUES (?,?,?)",
                     (mid, r["git_branch"], r["effort"]))
        conn.executemany("INSERT OR IGNORE INTO request_tools VALUES (?,?)",
                         [(mid, t) for t in sorted(r["tools"])])
        conn.executemany("INSERT OR IGNORE INTO request_skills VALUES (?,?)",
                         [(mid, s) for s in sorted(r["skills"])])
        if r["attributed"]:
            conn.execute("INSERT OR IGNORE INTO request_attribution VALUES (?,?)", (mid, r["attributed"]))
        conn.executemany(
            "INSERT INTO copy_advisors VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(path, message_id, n) "
            "DO UPDATE SET model = CASE WHEN model = 'unknown' THEN excluded.model ELSE model END, "
            "input_tokens = MAX(input_tokens, excluded.input_tokens), "
            "output_tokens = MAX(output_tokens, excluded.output_tokens), "
            "cache_read_tokens = MAX(cache_read_tokens, excluded.cache_read_tokens), "
            "cache_write_5m_tokens = MAX(cache_write_5m_tokens, excluded.cache_write_5m_tokens), "
            "cache_write_1h_tokens = MAX(cache_write_1h_tokens, excluded.cache_write_1h_tokens)",
                         [(str(path), mid, n, a["model"], a["input"], a["output"], a["cache_read"],
                           a["write_5m"], a["write_1h"]) for n, a in enumerate(r["advisors"], 1)])


def _store_searches(conn: sqlite3.Connection, path: Path, parsed: Parsed) -> set[str]:
    """Keep this transcript's WebSearch calls and their tool results (a result may arrive in a later
    batch than its call, or in another Transcript: resumed ones replay either), one row per
    tool_use_id and file. A result is kept when its call is known (in this batch or stored) or, the
    call not seen yet, when it is shaped like a WebSearch result; it has the empty message id until
    the call shows up. Results of other tools are dropped. A search is counted once per tool_use_id, whichever Transcript holds its result,
    on every copy of the Request that issued it. Returns the message ids concerned."""
    p = str(path)
    conn.executemany(
        "INSERT INTO web_search_calls VALUES (?,?,?,0) ON CONFLICT(path, tool_use_id) DO UPDATE "
        "SET message_id = excluded.message_id WHERE web_search_calls.message_id = ''",
        [(p, tid, mid) for tid, mid in parsed.search_calls.items()])
    kept = {tid: n for tid, n in parsed.search_results.items()
            if tid in parsed.search_calls or tid in parsed.search_shaped or conn.execute(
                "SELECT 1 FROM web_search_calls WHERE tool_use_id = ? AND message_id != '' LIMIT 1",
                (tid,)).fetchone()}
    conn.executemany(
        "INSERT INTO web_search_calls VALUES (?,?,'',?) ON CONFLICT(path, tool_use_id) DO UPDATE "
        "SET search_count = excluded.search_count",
        [(p, tid, n) for tid, n in kept.items()])
    mids = set(parsed.search_calls.values()) | set(parsed.reqs)
    for tid in kept:
        mids.update(r[0] for r in conn.execute(
            "SELECT message_id FROM web_search_calls WHERE tool_use_id = ? AND message_id != ''", (tid,)))
    _sync_web_searches(conn, mids)
    return mids


def _sync_web_searches(conn: sqlite3.Connection, mids: set[str]) -> None:
    """Recount the searches of every copy of the given Requests from the kept calls and results."""
    conn.executemany(
        "UPDATE request_copies SET web_searches = (SELECT COALESCE(SUM(c), 0) FROM ("
        "SELECT MAX(search_count) AS c FROM web_search_calls WHERE tool_use_id IN ("
        "SELECT tool_use_id FROM web_search_calls WHERE message_id = ?) GROUP BY tool_use_id)) "
        "WHERE message_id = ?",
        [(mid, mid) for mid in mids])


def _epoch_dt(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, timezone.utc)


def _upsert_request(conn: sqlite3.Connection, mid: str, owner: dict, r: dict, cost,
                    is_advisor: bool = False) -> None:
    """Advisor calls are not WebSearch issuers: they carry no web searches."""
    c = cost or pricing.CostComponents()
    cols = ("message_id, data_root, project, session_id, ts_epoch, model, input_tokens, "
            "output_tokens, cache_read_tokens, cache_write_5m_tokens, cache_write_1h_tokens, priced, "
            + ", ".join(col for _, col in COMPONENTS) + ", is_advisor, web_searches")
    conn.execute(
        f"INSERT OR REPLACE INTO requests ({cols}) VALUES ("
        + ",".join("?" * (14 + len(COMPONENTS))) + ")",
        (mid, owner["root"], owner["project"], owner["file_stem"],
         r["ts"].timestamp(), r["model"], r["input"], r["output"], r["cache_read"],
         r["write_5m"], r["write_1h"], 1 if cost else 0,
         *_cost_values(c), 1 if is_advisor else 0, 0 if is_advisor else r["web_searches"]),
    )


# A PK range ('$' is the character after '#'), so the lookup uses the requests index.
ADVISOR_LOOKUP_SQL = ("SELECT message_id FROM requests WHERE message_id >= ? AND message_id < ? "
                      "AND is_advisor = 1")


def _recompute_advisors(conn: sqlite3.Connection, mid: str, owner: dict, attrs, table: dict) -> None:
    """(Re)write the Advisor calls of Request `mid` from its owner copy: owned like the parent,
    priced at the advisor's model and tokens with the parent's `inference_geo` at standard
    speed, Surface and Subagent of the parent, effort not recorded, tool `advisor` (ADR-0009)."""
    prefix = f"{mid}#advisor-"
    old = [x[0] for x in conn.execute(ADVISOR_LOOKUP_SQL, (prefix, prefix + "$"))]
    for table_name in ("requests", "request_surface", "request_attrs", "request_dims",
                       "request_tools", "request_attribution"):
        conn.executemany(f"DELETE FROM {table_name} WHERE message_id = ?", [(i,) for i in old])
    parent = owner["req"]
    dims = conn.execute("SELECT git_branch FROM request_dims WHERE message_id = ?", (mid,)).fetchone()
    geo = attrs["inference_geo"] if attrs else None
    for a in conn.execute("SELECT * FROM copy_advisors WHERE path = ? AND message_id = ? ORDER BY n",
                          (owner["path"], mid)).fetchall():
        aid = f"{prefix}{a['n']}"
        call = {"ts": parent["ts"], "model": a["model"], "input": a["input_tokens"],
                "output": a["output_tokens"], "cache_read": a["cache_read_tokens"],
                "write_5m": a["cache_write_5m_tokens"], "write_1h": a["cache_write_1h_tokens"]}
        cost = pricing.price_request(
            call["model"], price_day(call["ts"].timestamp()), input=call["input"],
            output=call["output"], cache_read=call["cache_read"], write_5m=call["write_5m"],
            write_1h=call["write_1h"], speed="standard", inference_geo=geo, table=table)
        _upsert_request(conn, aid, owner, call, cost, is_advisor=True)
        conn.execute("INSERT OR REPLACE INTO request_surface VALUES (?,?,?)",
                     (aid, owner["surface"], owner["agent_id"]))
        conn.execute("INSERT OR REPLACE INTO request_attrs VALUES (?,?,?)", (aid, "standard", geo or ""))
        conn.execute("INSERT OR REPLACE INTO request_dims VALUES (?,?,?)",
                     (aid, dims["git_branch"] if dims else "", ""))
        conn.execute("INSERT OR REPLACE INTO request_tools VALUES (?,?)", (aid, "advisor"))
        conn.execute("INSERT OR REPLACE INTO request_attribution "
                     "SELECT ?, skill FROM request_attribution WHERE message_id = ?", (aid, mid))


def _recompute(conn: sqlite3.Connection, mids: list[str], table: dict) -> None:
    """(Re)decide the owner of each message id from all kept copies and upsert the Request."""
    order = conn.execute("SELECT value FROM meta WHERE key = 'root_order'").fetchone()
    rank = {r: i for i, r in enumerate(json.loads(order["value"]) if order else [])}
    for mid in mids:
        rows = conn.execute(
            "SELECT c.*, f.data_root, f.project, f.file_stem, f.first_ts_epoch, f.relocated, "
            "s.agent_id, cs.surface "
            "FROM request_copies c JOIN ingest_files f ON f.path = c.path "
            "LEFT JOIN subagent_files s ON s.path = c.path "
            "LEFT JOIN copy_surface cs ON cs.path = c.path AND cs.message_id = c.message_id "
            "WHERE c.message_id = ?", (mid,)).fetchall()
        if not rows:
            continue
        cands = [{
            "file_stem": row["file_stem"], "session_id": row["session_id"],
            "file_first_ts": _epoch_dt(row["first_ts_epoch"]), "root": row["data_root"],
            "root_rank": rank.get(row["data_root"], len(rank)),
            "project": row["project"], "is_copy": bool(row["is_copy"]),
            "relocated": bool(row["relocated"]), "path": row["path"],
            "is_subagent": row["agent_id"] is not None, "agent_id": row["agent_id"],
            "surface": row["surface"] or "Other",
            "req": {"session_id": row["session_id"], "ts": _epoch_dt(row["ts_epoch"]),
                    "model": row["model"], "input": row["input_tokens"],
                    "output": row["output_tokens"], "cache_read": row["cache_read_tokens"],
                    "write_5m": row["cache_write_5m_tokens"],
                    "write_1h": row["cache_write_1h_tokens"],
                    "web_searches": row["web_searches"]},
        } for row in rows]
        owner = ownership.pick_owner(cands)
        r = owner["req"]
        attrs = conn.execute("SELECT speed, inference_geo FROM request_attrs WHERE message_id = ?",
                             (mid,)).fetchone()
        cost = pricing.price_request(
            r["model"], price_day(r["ts"].timestamp()), input=r["input"], output=r["output"],
            cache_read=r["cache_read"], write_5m=r["write_5m"], write_1h=r["write_1h"],
            speed=attrs["speed"] if attrs else None,
            inference_geo=attrs["inference_geo"] if attrs else None,
            web_searches=r["web_searches"], table=table,
        )
        conn.execute("INSERT OR REPLACE INTO request_surface VALUES (?,?,?)",
                     (mid, owner["surface"], owner["agent_id"]))
        _upsert_request(conn, mid, owner, r, cost)
        _recompute_advisors(conn, mid, owner, attrs, table)


def _streams_of(conn: sqlite3.Connection, mids: set[str]) -> set[tuple[str, str]]:
    """The Streams (transcript stem, agent id with '' = main) of the stored Requests `mids`."""
    out: set[tuple[str, str]] = set()
    ids = list(mids)
    for i in range(0, len(ids), 500):  # chunked to stay under SQLite's variable limit
        chunk = ids[i:i + 500]
        out.update((r[0], r[1]) for r in conn.execute(
            "SELECT DISTINCT r.session_id, COALESCE(s.agent_id, '') FROM requests r "
            "LEFT JOIN request_surface s ON s.message_id = r.message_id "
            f"WHERE r.message_id IN ({','.join('?' * len(chunk))})", chunk))
    return out


def _recompute_mcp(conn: sqlite3.Connection, streams: set[tuple[str, str]]) -> None:
    """(Re)write `request_mcp` for each Stream (ADR-0012). A result is carried by the Requests of
    its Stream after it, until that Stream's next compact boundary; a new transcript (a clear, a
    resume) is a new Stream, so a clear ends it too. A server's share of a Request is its carried
    result tokens over the Request's input context; when the estimates together exceed the context
    they are scaled down to sum to 1, so shares never exceed the input-side cost."""
    for stem, agent in streams:
        reqs = conn.execute(
            f"SELECT r.message_id, r.ts_epoch, {CONTEXT_SQL} AS ctx, r.model FROM requests r "
            "LEFT JOIN request_surface s ON s.message_id = r.message_id "
            f"WHERE r.session_id = ? AND COALESCE(s.agent_id, '') = ? AND {NOT_ADVISOR_SQL} "
            "ORDER BY r.ts_epoch", (stem, agent)).fetchall()
        conn.executemany("DELETE FROM request_mcp WHERE message_id = ?", [(r[0],) for r in reqs])
        results = conn.execute(
            "SELECT m.ts_epoch, m.chars, u.name FROM mcp_results m JOIN tool_uses u "
            "ON u.tool_use_id = m.tool_use_id AND u.kind = 'mcp' "
            "WHERE m.stem = ? AND m.agent_id = ? ORDER BY m.ts_epoch", (stem, agent)).fetchall()
        if not results:
            continue
        compacts = compaction_times(conn, stem, agent)
        times = [r[0] for r in results]
        rows = []
        for mid, ts, ctx, model in reqs:
            if ctx <= 0:
                continue
            cut = bisect.bisect_right(compacts, ts)
            start = bisect.bisect_right(times, compacts[cut - 1]) if cut else 0
            tokens: dict[str, float] = {}
            for _, chars, server in results[start:bisect.bisect_left(times, ts)]:
                tokens[server] = tokens.get(server, 0) + estimate_tokens(chars, model, "result")
            denom = max(ctx, sum(tokens.values()))
            rows.extend((mid, server, tok / denom) for server, tok in tokens.items())
        conn.executemany("INSERT INTO request_mcp VALUES (?,?,?)", rows)


def _cost_values(c: pricing.CostComponents) -> tuple[float, ...]:
    """A Request's component costs in the shared list's (column) order."""
    return tuple(getattr(c, col.removeprefix("cost_")) for _, col in COMPONENTS)


def _group_sessions(first_ts: dict[str, datetime], links: set[tuple[str, str]]) -> dict[str, str]:
    """Union transcripts linked as one conversation; label each group by its earliest transcript."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for stem in first_ts:
        find(stem)
    for a, b in links:
        parent[find(a)] = find(b)
    groups: dict[str, list[str]] = {}
    for stem in first_ts:
        groups.setdefault(find(stem), []).append(stem)
    return {stem: min(members, key=lambda s: (first_ts[s], s))
            for members in groups.values() for stem in members}


def reprice(conn: sqlite3.Connection, table: dict) -> None:
    """Re-price every stored Request when the price table in effect changed since last time."""
    fp = pricing.fingerprint(table)
    row = conn.execute("SELECT fingerprint FROM pricing_state").fetchone()
    if row and row["fingerprint"] == fp:
        return
    updates, changed = [], set()
    rows = conn.execute(
        "SELECT r.*, a.speed, a.inference_geo FROM requests r "
        "LEFT JOIN request_attrs a ON a.message_id = r.message_id").fetchall()
    for r in rows:
        cost = pricing.price_request(
            r["model"], price_day(r["ts_epoch"]),
            input=r["input_tokens"], output=r["output_tokens"], cache_read=r["cache_read_tokens"],
            write_5m=r["cache_write_5m_tokens"], write_1h=r["cache_write_1h_tokens"],
            speed=r["speed"], inference_geo=r["inference_geo"],
            web_searches=r["web_searches"], table=table)
        c = cost or pricing.CostComponents()
        new = (1 if cost else 0, *_cost_values(c))
        if new != (r["priced"], *(r[col] for _, col in COMPONENTS)):
            changed.add(r["message_id"])
        updates.append((*new, r["message_id"]))
    with conn:
        conn.executemany(
            "UPDATE requests SET priced=?, " + ", ".join(f"{col}=?" for _, col in COMPONENTS)
            + " WHERE message_id=?", updates)
        # Startup rates come from Request costs. They are worked out in the same transaction as the
        # new costs and the fingerprint: if the process dies before it, the fingerprint is still old
        # and the next ingest re-prices and works them out again.
        startup.refresh(conn, _streams_of(conn, changed))
        conn.execute("INSERT OR REPLACE INTO pricing_state VALUES (1, ?)", (fp,))
        computed_results.clear(conn)


def _store_compact(conn: sqlite3.Connection, table: dict, settings: tuple[int, int],
                   data_changed: bool) -> None:
    """Keep the Compact analysis in `meta`; recompute only when its inputs may have changed."""
    key = compact.key(table, *settings)
    if not data_changed and compact.stored(conn, key) is not None:
        return
    compact.store(conn, key, compact.analyze(conn, table, *settings))


def _desktop_signature(stores: list[Path]) -> str:
    """Path, mtime and size of every Desktop store file: changes when any of them does."""
    files = []
    for store in stores:
        for p in sorted(store.rglob("local_*.json")):
            try:
                st = p.stat()
            except OSError:
                continue
            files.append((str(p), st.st_mtime_ns, st.st_size))
    return json.dumps(files)


def _store_desktop(conn: sqlite3.Connection, stores: list[Path]) -> None:
    """Replace the kept Desktop session records with those found in `stores`."""
    conn.execute("DELETE FROM desktop_sessions")
    for store in stores:
        for rec in sources.desktop_sessions(store):
            ids = [rec["cliSessionId"]] if isinstance(rec.get("cliSessionId"), str) else []
            prior = rec.get("priorCliSessionIds")
            if isinstance(prior, list):
                ids += [i for i in prior if isinstance(i, str)]
            spawned = rec.get("spawnedFrom")
            if isinstance(spawned, dict):
                parent, kind = spawned.get("sessionId"), "side"
            else:
                parent, kind = rec.get("forkedFromSessionId"), "fork"
            conn.execute("INSERT OR REPLACE INTO desktop_sessions VALUES (?,?,?,?)",
                         (rec["sessionId"], json.dumps(ids),
                          parent if isinstance(parent, str) else None,
                          kind if isinstance(parent, str) else None))


def _desktop_links(conn: sqlite3.Connection, known: set[str]):
    """From the kept Desktop records: (stem pairs of one Desktop session, {child: (parent, kind)}).

    `priorCliSessionIds` are earlier transcripts of the same Desktop session. A Side session
    (`spawnedFrom`) or Fork (`forkedFromSessionId`) names a parent Desktop session, resolved
    to the first of its CLI session ids that has a transcript. Unresolvable ends stay unlinked.
    """
    ids = {row["desktop_id"]: json.loads(row["cli_ids"])
           for row in conn.execute("SELECT desktop_id, cli_ids FROM desktop_sessions")}
    group = {(v[0], other) for v in ids.values() for other in v[1:]}

    def resolve(desktop_id: object) -> str | None:
        return next((i for i in ids.get(desktop_id, []) if i in known), None)  # type: ignore[call-overload]

    relations: dict[str, tuple[str, str]] = {}
    for row in conn.execute("SELECT desktop_id, parent_id, kind FROM desktop_sessions "
                            "WHERE parent_id IS NOT NULL ORDER BY desktop_id"):
        child, parent = resolve(row["desktop_id"]), resolve(row["parent_id"])
        if child and parent and child != parent:
            relations[child] = (parent, row["kind"])
    return group, relations


def _regroup_sessions(conn: sqlite3.Connection) -> None:
    """Rebuild `session_links` from every transcript ever read (vanished ones included)."""
    first_ts: dict[str, datetime] = {}
    for row in conn.execute("SELECT file_stem, first_ts_epoch FROM ingest_files "
                            "WHERE first_ts_epoch IS NOT NULL"):
        ts = _epoch_dt(row["first_ts_epoch"])
        first_ts[row["file_stem"]] = min(ts, first_ts.get(row["file_stem"], ts))
    links = {(row["stem"], row["other"]) for row in conn.execute(
        "SELECT f.file_stem AS stem, l.other FROM transcript_links l "
        "JOIN ingest_files f ON f.path = l.path")}
    group_pairs, relations = _desktop_links(conn, set(first_ts))
    old = {r["stem"]: r["logical_session_id"] for r in conn.execute("SELECT * FROM session_links")}
    new = _group_sessions(first_ts, links | group_pairs)
    conn.execute("DELETE FROM session_links")
    conn.executemany("INSERT INTO session_links VALUES (?,?)", new.items())
    moved = {s for s in old.keys() | new.keys() if old.get(s) != new.get(s)}
    if moved:  # every transcript of a Session that gained or lost one is classified again
        sessions = {m.get(s, s) for s in moved for m in (old, new)}
        cache.invalidate_transcripts(conn, moved | sessions | {
            s for m in (old, new) for s, sid in m.items() if sid in sessions})
    conn.execute("DELETE FROM session_relations")
    conn.executemany("INSERT INTO session_relations VALUES (?,?,?)",
                     [(c, p, k) for c, (p, k) in relations.items()])


def is_first_run(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM meta WHERE key = 'last_ingest_epoch'").fetchone() is None


def pending_reread(conn: sqlite3.Connection) -> bool:
    """An ingested store from before one of the REBUILD_MARKERS (Explore attributes, Turns, Subagent
    compactions) or before REREAD: its next ingest re-reads every transcript once."""
    if not conn.execute("SELECT 1 FROM ingest_files LIMIT 1").fetchone():
        return False
    read = conn.execute("SELECT CAST(value AS INTEGER) FROM meta WHERE key = ?", (_REREAD_KEY,)).fetchone()
    return read is None or read[0] < REREAD or any(
        not conn.execute("SELECT 1 FROM meta WHERE key = ?", (marker,)).fetchone()
        for marker in REBUILD_MARKERS)


def last_ingest_epoch(conn: sqlite3.Connection) -> float | None:
    row = conn.execute("SELECT value FROM meta WHERE key = 'last_ingest_epoch'").fetchone()
    return float(row["value"]) if row else None


def retention_warnings(roots: list[Path]) -> list[str]:
    """Warn per Data root when Claude Code would delete transcripts sooner than 60 days.

    Reads `cleanupPeriodDays` from `<root>/settings.json` and `settings.local.json`; absent
    means Claude Code's default of 30 days.
    """
    warnings = []
    for root in roots:
        days = None
        for name in ("settings.json", "settings.local.json"):
            try:
                value = json.loads((root / name).read_text()).get("cleanupPeriodDays")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                days = value
        shown = "unset (default 30)" if days is None else str(days)
        if (30 if days is None else days) < RETENTION_DAYS:
            warnings.append(
                f"warning: cleanupPeriodDays is {shown} in {root}; Claude Code deletes "
                f"transcripts older than that, so history before ingest is lost. "
                f"Set it to {RETENTION_DAYS} or more.")
    return warnings


def _transcripts(root: Path) -> list[tuple[Path, str, str, dict | None]]:
    """(path, project, session stem, subagent metadata or None) for main and Subagent transcripts."""
    out: list[tuple[Path, str, str, dict | None]] = [
        (p, p.parent.name, p.stem, None) for p in sources.main_transcripts(root)]
    out += [(s.path, s.project, s.session_stem, {"agent_id": s.agent_id, **s.meta})
            for s in sources.subagent_transcripts(root)]
    return out


def _str(meta: dict, key: str) -> str | None:
    return meta[key] if isinstance(meta.get(key), str) else None


def ingest(conn: sqlite3.Connection, roots: list[Path], *, rebuild: bool = False,
           now: datetime | None = None, price_table: dict | None = None,
           desktop_stores: list[Path] | None = None,
           compact_settings: tuple[int, int] = (compact.MIN_SAMPLE, compact.STEP),
           key_pattern: str | None = None,
           root_order: list[Path] | None = None,
           progress: Callable[[str, float | None], None] = lambda stage, fraction: None) -> int:
    """Ingest all Data roots; returns the number of Requests in the store afterwards.

    `desktop_stores` are Desktop session store folders (scanned recursively) that link Side
    sessions, Forks and earlier transcripts of the same Desktop session. A list replaces
    the kept Desktop records (empty = no Desktop links); None leaves them as they are.
    `key_pattern` (the configured Spotlight key pattern) lets the one-time migration turn a user
    Spotlight named like a key into that key's Locked auto-spotlight.
    `root_order` is the configured Data root order (default: `roots`); it breaks ownership
    ties between copies of a Request under different roots (ADR-0011).
    `progress(stage, fraction)` is told the share of new bytes read after each transcript, then the
    stage that follows, whose share is not known (None).
    """
    price_table = pricing.PRICE_TABLE if price_table is None else price_table
    now = now or datetime.now(timezone.utc)
    touched: set[str] = set()
    mcp_streams: set[tuple[str, str]] = set()  # Streams whose MCP shares are computed again
    fresh = not conn.execute("SELECT 1 FROM ingest_files LIMIT 1").fetchone()  # nothing read by an older version
    rebuild = rebuild or pending_reread(conn)
    changed = rebuild
    startup_streams: set[tuple[str, str]] = set()  # Streams whose Startup segments are worked out again
    results_stale = rebuild  # data the computed results use changed: they are cleared in this transaction
    with conn:
        if startup.refresh_for_rates(conn):  # the token rates changed since the stored rows were built
            results_stale = True
        if not conn.execute("SELECT 1 FROM meta WHERE key = 'turns_from'").fetchone():
            # Turn coverage: Turns are known from this epoch on. A fresh store sees every
            # transcript (0); a store from before Turns only has what the transcripts that
            # still exist hold, so coverage starts at the earliest of them.
            from_ts = 0.0
            if conn.execute("SELECT 1 FROM ingest_files LIMIT 1").fetchone() \
                    and not conn.execute("SELECT 1 FROM meta WHERE key = 'turns'").fetchone():
                existing = {str(t[0]) for root in roots for t in _transcripts(root)}
                firsts = [r[1] for r in conn.execute("SELECT path, first_ts_epoch FROM ingest_files")
                          if r[0] in existing and r[1] is not None]
                from_ts = min(firsts, default=now.timestamp())
            conn.execute("INSERT INTO meta VALUES ('turns_from', ?)", (str(from_ts),))
        if rebuild:
            # Forget what we read from files that still exist; copies from vanished
            # transcripts are history and stay. Requests are recomputed below.
            existing = {str(t[0]) for root in roots for t in _transcripts(root)}
            for (path,) in conn.execute("SELECT path FROM ingest_files").fetchall():
                if path in existing:
                    for table in (*_PATH_TABLES, "ingest_files"):
                        conn.execute(f"DELETE FROM {table} WHERE path = ?", (path,))
            touched.update(r[0] for r in conn.execute(
                "SELECT message_id FROM requests").fetchall())
        order = json.dumps([str(r) for r in (root_order if root_order is not None else roots)])
        old_order = conn.execute("SELECT value FROM meta WHERE key = 'root_order'").fetchone()
        if old_order is None or old_order["value"] != order:
            # a new root order can move a request whose copies tie across roots
            touched.update(r[0] for r in conn.execute(
                "SELECT c.message_id FROM request_copies c JOIN ingest_files f ON f.path = c.path "
                "GROUP BY c.message_id HAVING COUNT(DISTINCT f.data_root) > 1"))
            results_stale = True
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('root_order', ?)", (order,))
        stored_mcp = {r[0] for r in conn.execute("SELECT tool_use_id FROM tool_uses WHERE kind = 'mcp'")}
        found = [(root, _transcripts(root)) for root in roots]
        offsets = {r["path"]: r["offset"] for r in conn.execute("SELECT path, offset FROM ingest_files")}
        unread = sum(max(0, t[0].stat().st_size - offsets.get(str(t[0]), 0)) for _, ts in found for t in ts)
        read = 0
        for root, transcripts in found:
            for path, project, stem, sub in transcripts:
                if sub is not None:  # Subagent metadata may be written after the transcript
                    is_fork = 1 if sub.get("isFork") is True or sub.get("agentType") == "fork" else 0
                    was = conn.execute("SELECT agent_id, agent_type, is_fork, tool_use_id, parent_agent_id, description "
                                       "FROM subagent_files WHERE path = ?", (str(path),)).fetchone()
                    sub_row = (sub["agent_id"], _str(sub, "agentType"), is_fork, _str(sub, "toolUseId"),
                            _str(sub, "parentAgentId"), _str(sub, "description"))
                    if tuple(was or ()) != sub_row:
                        results_stale = True  # Subagent metadata is data the results use
                    if was is not None and (was[0], was[2]) != (sub_row[0], is_fork):
                        # its Stream's facts (whether it is a fork) change though its transcript did not
                        startup_streams.update({(stem, was[0]), (stem, sub["agent_id"])})
                    conn.execute(
                        "INSERT OR REPLACE INTO subagent_files VALUES (?,?,?,?,?,?,?)",
                        (str(path), sub["agent_id"], _str(sub, "agentType"), is_fork,
                         _str(sub, "toolUseId"), _str(sub, "parentAgentId"),
                         _str(sub, "description")))
                row = conn.execute("SELECT offset FROM ingest_files WHERE path = ?",
                                   (str(path),)).fetchone()
                offset = row["offset"] if row else 0
                if path.stat().st_size < offset:  # truncated or replaced: read it afresh
                    gone = {r[0] for table in ("web_search_calls", "request_copies")
                            for r in conn.execute(
                                f"SELECT message_id FROM {table} WHERE path = ?", (str(path),))}
                    gone.discard("")
                    for table in _PATH_TABLES:
                        conn.execute(f"DELETE FROM {table} WHERE path = ?", (str(path),))
                    _sync_web_searches(conn, gone)  # other copies lose the fee too
                    touched.update(gone)
                    offset = 0
                    results_stale = True
                lines, new_offset = _read_new(path, offset)
                if row and new_offset == offset:
                    continue
                changed = results_stale = True
                parsed = _parse_lines(lines, stem, stored_mcp)
                first = min((r["ts"].timestamp() for r in parsed.reqs.values()), default=None)
                conn.execute(
                    "INSERT INTO ingest_files VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(path) DO UPDATE SET offset = excluded.offset, "
                    "relocated = MAX(relocated, excluded.relocated), "
                    "first_ts_epoch = CASE WHEN first_ts_epoch IS NULL THEN excluded.first_ts_epoch "
                    "WHEN excluded.first_ts_epoch IS NULL THEN first_ts_epoch "
                    "ELSE MIN(first_ts_epoch, excluded.first_ts_epoch) END",
                    (str(path), str(root), project, stem, new_offset, first,
                     1 if parsed.relocated else 0))
                conn.executemany("INSERT OR IGNORE INTO transcript_links VALUES (?,?)",
                                 [(str(path), other) for other in parsed.links])
                _store_copies(conn, path, parsed.reqs)
                touched.update(_store_searches(conn, path, parsed))
                if sub is None:  # Spotlight metadata of main transcripts only
                    conn.execute(
                        "INSERT INTO session_meta VALUES (?,?,?,?,?) ON CONFLICT(stem) DO UPDATE SET "
                        "custom_title = COALESCE(excluded.custom_title, custom_title), "
                        "git_branch = COALESCE(git_branch, excluded.git_branch), "
                        "cwd = COALESCE(cwd, excluded.cwd), "
                        "first_prompt = COALESCE(first_prompt, excluded.first_prompt)",
                        (stem, parsed.title, parsed.branch, parsed.cwd, parsed.prompt))
                if sub is None:  # a Subagent's own compactions are not the Session's
                    conn.executemany("INSERT OR IGNORE INTO compactions "
                                     "VALUES (?,?,?,?,?,?)",
                                     [(u, stem, ts, trig, pre, post)
                                      for u, ts, trig, pre, post in parsed.compactions])
                    # Turns: main transcripts only, deduped by record uuid
                    conn.executemany("INSERT OR IGNORE INTO turns VALUES (?,?,?)",
                                     [(u, stem, ts) for u, ts in parsed.turns])
                else:  # where this Subagent's Stream compacted (resumed copies replay the uuids)
                    conn.executemany("INSERT OR IGNORE INTO subagent_compactions VALUES (?,?,?,?)",
                                     [(u, stem, sub["agent_id"], ts) for u, ts, *_ in parsed.compactions])
                agent = sub["agent_id"] if sub is not None else ""
                startup_streams.add((stem, agent))
                _store_startup(conn, stem, agent, parsed.startup + (
                    [(startup_records.Item("prompt", "first prompt", "text", "rest", parsed.prompt_chars, False), 0.0, None)]
                    if parsed.prompt_chars else []), [c[1] for c in parsed.compactions], offset > 0)
                conn.executemany(  # a call stored without its tool gets it; the rest of the row stays
                    "INSERT INTO tool_uses (tool_use_id, stem, agent_id, project, kind, name, ts_epoch, tool) "
                    "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(tool_use_id) DO UPDATE SET tool = excluded.tool "
                    "WHERE tool_uses.tool IS NULL",
                    [(uid, stem, agent, project, k, n, ts, tool)
                     for uid, k, n, ts, tool in parsed.uses])
                stored_mcp.update(u[0] for u in parsed.uses if u[1] == "mcp")
                conn.executemany(  # results of MCP calls only: the call is in this batch or stored
                    "INSERT OR REPLACE INTO mcp_results SELECT ?, ?, ?, ?, ? WHERE EXISTS ("
                    "SELECT 1 FROM tool_uses WHERE tool_use_id = ? AND kind = 'mcp')",
                    [(stem, agent, tid, ts, tok, tid) for tid, ts, tok in parsed.results])
                mcp_streams.add((stem, agent))
                if sub is None:
                    conn.executemany("INSERT OR IGNORE INTO skill_commands VALUES (?,?,?,?,0)",
                                     [(u, stem, ts, name) for u, ts, name in parsed.commands])
                    conn.executemany("UPDATE skill_commands SET confirmed = 1 WHERE uuid = ?",
                                     [(pid,) for pid in parsed.skill_bodies])
                touched.update(parsed.reqs)
                if parsed.relocated:  # a relocated flag changes ownership of all its requests
                    touched.update(r[0] for r in conn.execute(
                        "SELECT message_id FROM request_copies WHERE path = ?", (str(path),)))
                read += new_offset - offset
                progress("Reading transcripts", min(1.0, read / unread) if unread else 1.0)
        progress("Working out costs", None)
        # A file with no requests yet has no first_ts; it has no copies either, so the
        # join in _recompute never sees it.
        startup_streams.update(_streams_of(conn, touched))  # where a Request was: it may move
        _recompute(conn, sorted(touched), price_table)
        mcp_streams.update(_streams_of(conn, touched))
        startup_streams.update(mcp_streams)
        startup.refresh(conn, None if rebuild else startup_streams)
        _recompute_mcp(conn, mcp_streams)
        cache.invalidate(conn, touched)  # their Streams are classified again below
        desktop_changed = False
        if desktop_stores is not None:
            sig = _desktop_signature(desktop_stores)
            row = conn.execute("SELECT value FROM meta WHERE key = 'desktop_sig'").fetchone()
            if rebuild or row is None or row["value"] != sig:
                _store_desktop(conn, desktop_stores)
                conn.execute("INSERT OR REPLACE INTO meta VALUES ('desktop_sig', ?)", (sig,))
                desktop_changed = True
        if changed or desktop_changed or not conn.execute("SELECT 1 FROM session_links LIMIT 1").fetchone():
            _regroup_sessions(conn)
        if changed or desktop_changed or cache.needs_classification(conn):
            results_stale = True
            cache.classify_all(conn)
        elif cache.store_missing_baselines(conn):
            results_stale = True
        if touched or desktop_changed or startup_streams:
            results_stale = True
        if results_stale:
            computed_results.clear(conn)
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('last_ingest_epoch', ?)",
                     (str(now.timestamp()),))
        if fresh or set(root_order or roots) <= set(roots):  # a partial ingest leaves the other roots to rebuild
            for marker in REBUILD_MARKERS:
                conn.execute("INSERT OR REPLACE INTO meta VALUES (?, '1')", (marker,))
            conn.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value "
                         "WHERE CAST(value AS INTEGER) < CAST(excluded.value AS INTEGER)", (_REREAD_KEY, str(REREAD)))
    reprice(conn, price_table)
    _store_compact(conn, price_table, compact_settings, changed or desktop_changed)
    spotlight_migration.run(conn)  # once, after the Sessions are grouped
    spotlight_migration.lock_key_named(conn, key_pattern)  # once a key pattern is configured
    return conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
