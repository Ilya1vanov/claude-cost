"""Usage (#201, #206): how much each skill, agent, MCP server and built-in tool was used in a Period.

A use is a Skill tool call or a typed slash command for a skill; a started Subagent of that type for
an agent; a call to any of an MCP server's tools; a call for a built-in tool. A Request that only ran
under a skill (`attributionSkill`) marks the skill's Session as using it but adds no use. A Session
is the logical Session, so uses in its Subagents count toward it. Calls are counted by distinct tool
call id. A skill matches with or without its plugin prefix."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from functools import lru_cache

from . import explore

KINDS = ("tool", "mcp", "skill", "agent")  # the Startup item kinds whose use can be seen


@lru_cache(maxsize=4096)
def _suffixes(name: str) -> frozenset[str]:
    """What follows each ':' in `name`: a skill may be used without its plugin prefix."""
    return frozenset(name[i + 1:] for i, c in enumerate(name) if c == ":")


class Usage:
    def __init__(self) -> None:
        self._uses: dict[tuple[str, str], int] = defaultdict(int)
        self._sessions: dict[tuple[str, str], set[str]] = defaultdict(set)

    def add(self, kind: str, name: str, session: str, uses: int = 1) -> None:
        self._uses[kind, name] += uses
        self._sessions[kind, name].add(session)

    def of(self, kind: str, name: str) -> tuple[int, int]:
        """(Sessions that used it, uses) of the item `name` of `kind`; zero when never used."""
        names = {name, *_suffixes(name)} if kind == "skill" else {name}
        sessions: set[str] = set()
        uses = 0
        for n in names:
            sessions |= self._sessions.get((kind, n), set())
            uses += self._uses.get((kind, n), 0)
        return len(sessions), uses


def collect(conn: sqlite3.Connection, lo: float, hi: float) -> Usage:
    """The uses started in [lo, hi) and the Sessions with a use or a skill-attributed Request."""
    links = {r[0]: r[1] for r in conn.execute("SELECT stem, logical_session_id FROM session_links")}
    session = lambda stem: links.get(stem, stem)
    usage = Usage()
    for r in conn.execute("SELECT kind, name, stem, COUNT(*) AS n FROM tool_uses "
                          "WHERE ts_epoch >= ? AND ts_epoch < ? GROUP BY kind, name, stem", (lo, hi)):
        usage.add(r["kind"], r["name"], session(r["stem"]), r["n"])
        if r["kind"] == "skill":  # the Skill tool is a built-in tool, called once per skill
            usage.add("tool", "Skill", session(r["stem"]), r["n"])
    for r in conn.execute("SELECT name, stem, COUNT(*) AS n FROM skill_commands WHERE confirmed = 1 "
                          "AND ts_epoch >= ? AND ts_epoch < ? GROUP BY name, stem", (lo, hi)):
        usage.add("skill", r["name"], session(r["stem"]), r["n"])
    for r in conn.execute("SELECT DISTINCT a.skill, r.session_id AS stem FROM request_attribution a "
                          "JOIN requests r ON r.message_id = a.message_id "
                          "WHERE r.ts_epoch >= ? AND r.ts_epoch < ?", (lo, hi)):
        usage.add("skill", r["skill"], session(r["stem"]), 0)
    started = conn.execute(  # a Subagent starts at its first Request
        "SELECT t.stem, t.agent_type, MIN(r.ts_epoch) AS first_ts "
        "FROM requests r JOIN request_surface a ON a.message_id = r.message_id "
        f"JOIN ({explore.AGENT_TYPES_SQL}) t ON t.stem = r.session_id AND t.agent_id = a.agent_id "
        "WHERE r.is_advisor = 0 GROUP BY t.stem, t.agent_id, t.agent_type")
    for r in started:
        if lo <= r["first_ts"] < hi:
            usage.add("agent", r["agent_type"], session(r["stem"]))
    return usage
