"""Usage (#201, #206): how much each skill, agent, MCP server and built-in tool was used in a Period.

A use is a Skill tool call or a typed slash command for a skill; a started Subagent of that type for
an agent; a call to any of an MCP server's tools; a call for a built-in tool. A Request that only ran
under a skill (`attributionSkill`) marks the skill's Session as using it but adds no use. A Session
is the logical Session, so uses in its Subagents count toward it. Calls are counted by distinct tool
call id. A skill matches with or without its plugin prefix.

An MCP server's tools are also counted one by one (`mcp_tools`, #265)."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from functools import lru_cache

from .session_filters import unfiltered
from .sql import AGENT_TYPES_SQL, RUN_IN_BOUNDS_SQL

KINDS = ("tool", "mcp", "skill", "agent")  # the Startup item kinds whose use can be seen


@lru_cache(maxsize=4096)
def _suffixes(name: str) -> frozenset[str]:
    """What follows each ':' in `name`: a skill may be used without its plugin prefix."""
    return frozenset(name[i + 1:] for i, c in enumerate(name) if c == ":")


class Usage:
    def __init__(self) -> None:
        self._uses: dict[tuple[str, str], int] = defaultdict(int)
        self._sessions: dict[tuple[str, str], set[str]] = defaultdict(set)
        self._projects: dict[tuple[str, str], set[str]] = defaultdict(set)

    def add(self, kind: str, name: str, session: str, uses: int = 1, project: str | None = None) -> None:
        self._uses[kind, name] += uses
        self._sessions[kind, name].add(session)
        if project is not None:
            self._projects[kind, name].add(project)

    def used_in(self, project: str, kind: str, name: str) -> bool:
        """Whether the item was used in `project` (a skill matches with or without its plugin prefix)."""
        names = {name, *_suffixes(name)} if kind == "skill" else {name}
        return any(project in self._projects.get((kind, n), ()) for n in names)

    def of(self, kind: str, name: str) -> tuple[int, int]:
        """(Sessions that used it, uses) of the item `name` of `kind`; zero when never used."""
        return self.of_all([(kind, name)])

    def of_all(self, items: list[tuple[str, str]]) -> tuple[int, int]:
        """(Sessions that used any of the (kind, name) `items`, their uses added up). A call that
        fits two of the items (skills `review` and `apps/web:review`) counts once."""
        names = {(kind, n) for kind, name in items
                 for n in ((name, *_suffixes(name)) if kind == "skill" else (name,))}
        sessions = set().union(*(self._sessions.get(k, ()) for k in names))
        return len(sessions), sum(self._uses.get(k, 0) for k in names)


def mcp_tools(conn: sqlite3.Connection, lo: float, hi: float) -> dict[str, dict[str | None, tuple[int, float]]]:
    """Per MCP server, per tool: (its calls started in [lo, hi), its latest call ever). The tool None
    holds the calls without a tool name, whose transcript was gone when the name was first stored
    (#265). Session filters and a root selection narrow all of it."""
    servers: dict = defaultdict(dict)
    for r in conn.execute("SELECT name, tool, SUM(ts_epoch >= ? AND ts_epoch < ?) AS n, MAX(ts_epoch) AS last "
                          "FROM tool_uses WHERE kind = 'mcp' GROUP BY name, tool", (lo, hi)):
        servers[r["name"]][r["tool"]] = r["n"], r["last"]
    return servers


def tool_use(calls: dict[str | None, tuple[int, float]], tool: str) -> tuple[int | None, float | None]:
    """(uses, last use) of one tool, from its server's `mcp_tools`. The uses are None, not 0, where a
    call without a tool name may be one: there is one in the Period, or no use of the tool is known
    and there is one at all."""
    uses, last = calls.get(tool, (0, None))
    unnamed = calls.get(None)
    if not uses and unnamed and (unnamed[0] or last is None):
        return None, last
    return uses, last


def session_links(conn: sqlite3.Connection) -> dict[str, str]:
    """Transcript stem -> logical Session id, for the stems a Desktop-store link renames."""
    return {r[0]: r[1] for r in conn.execute("SELECT stem, logical_session_id FROM session_links")}


def collect(conn: sqlite3.Connection, lo: float, hi: float) -> Usage:
    """The uses started in [lo, hi) and the Sessions with a use or a skill-attributed Request."""
    links = session_links(conn)
    all_requests = unfiltered(conn)  # a Project and a run's start are worked out before the Session filters
    session = lambda stem: links.get(stem, stem)
    usage = Usage()
    for r in conn.execute("SELECT kind, name, stem, project, COUNT(*) AS n FROM tool_uses "
                          "WHERE ts_epoch >= ? AND ts_epoch < ? GROUP BY kind, name, stem, project", (lo, hi)):
        usage.add(r["kind"], r["name"], session(r["stem"]), r["n"], r["project"])
        if r["kind"] == "skill":  # the Skill tool is a built-in tool, called once per skill
            usage.add("tool", "Skill", session(r["stem"]), r["n"], r["project"])
    # a typed command has no project of its own: it is the project of its transcript's Requests
    for r in conn.execute(f"SELECT c.name, c.stem, COUNT(*) AS n, (SELECT MIN(project) FROM {all_requests} "
                          "WHERE session_id = c.stem) AS project FROM skill_commands c WHERE c.confirmed = 1 "
                          "AND c.ts_epoch >= ? AND c.ts_epoch < ? GROUP BY c.name, c.stem", (lo, hi)):
        usage.add("skill", r["name"], session(r["stem"]), r["n"], r["project"])
    for r in conn.execute("SELECT DISTINCT a.skill, r.session_id AS stem, r.project FROM request_attribution a "
                          "JOIN requests r ON r.message_id = a.message_id "
                          "WHERE r.ts_epoch >= ? AND r.ts_epoch < ?", (lo, hi)):
        usage.add("skill", r["skill"], session(r["stem"]), 0, r["project"])
    started = conn.execute(  # a Subagent starts at its first Request ever, so only those with a Request in the Period
        # can start in it; grouped once per such Session, not joined per Subagent (it would rescan the Session)
        "SELECT t.stem, t.agent_id, t.agent_type, f.first_ts, f.project, "
        "f.first_id IN (SELECT message_id FROM requests) AS counted FROM ("
        "SELECT r.session_id AS stem, a.agent_id, MIN(r.ts_epoch) AS first_ts, r.project, r.message_id AS first_id "
        f"FROM request_surface a JOIN {all_requests} r ON r.message_id = a.message_id "
        "WHERE a.agent_id IS NOT NULL AND r.is_advisor = 0 AND r.session_id IN ("
        "SELECT r.session_id FROM requests r JOIN request_surface a ON a.message_id = r.message_id "
        "WHERE r.ts_epoch >= ? AND r.ts_epoch < ? AND a.agent_id IS NOT NULL AND r.is_advisor = 0) "
        f"AND {RUN_IN_BOUNDS_SQL} "  # a counted run
        "GROUP BY r.session_id, a.agent_id, r.project) f "
        f"JOIN ({AGENT_TYPES_SQL}) t ON t.stem = f.stem AND t.agent_id = f.agent_id", (lo, hi, lo, hi))
    runs = defaultdict(list)
    for r in started:  # one row per Project the run is filed under
        runs[r["stem"], r["agent_id"]].append(r)
    for rows in runs.values():
        first = min(rows, key=lambda r: r["first_ts"])
        if lo <= first["first_ts"] < hi and first["counted"]:
            usage.add("agent", first["agent_type"], session(first["stem"]), 1, min(r["project"] for r in rows))
    return usage
