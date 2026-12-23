"""SQL fragments shared by the query service, Compact analysis, cache classification and
the findings, so each formula is written once. All assume `requests` aliased `r`."""
from __future__ import annotations

import sqlite3

# Cost components: (display name, `requests` column). The one list everything derives from.
COMPONENTS = (("input", "cost_input"), ("output", "cost_output"),
              ("cache write (5m)", "cost_cache_write_5m"),
              ("cache write (1h)", "cost_cache_write_1h"), ("cache read", "cost_cache_read"),
              ("web search", "cost_web_search"))

COST_SQL = " + ".join(col for _, col in COMPONENTS)

# Prompt size of a request: everything the model read or wrote to the cache.
CONTEXT_SQL = ("r.input_tokens + r.cache_read_tokens + r.cache_write_5m_tokens "
               "+ r.cache_write_1h_tokens")

# Stream readers (cache events, Stream facts, Compact analysis, Setting changes, Concurrency,
# findings) skip Advisor calls: they have no prompt cache and do not grow the context (ADR-0009).
NOT_ADVISOR_SQL = "r.is_advisor = 0"

# Resolve a request's transcript stem to its logical Session (Desktop-store links).
SESSION_JOIN = "LEFT JOIN session_links l ON l.stem = r.session_id"
SESSION_ID_SQL = "COALESCE(l.logical_session_id, r.session_id)"

# CROSS JOIN (here and in the `subagent_files` subqueries of query.py and explore.py) keeps
# `subagent_files` as the outer loop. Left free, the planner walks all of `ingest_files` by its
# transcript id index, which is slower.
AGENT_TYPES_SQL = (  # Subagents of an agent type: named, plugin or built in; not fork or unknown
    "SELECT f.file_stem AS stem, sf.agent_id AS agent_id, MAX(sf.agent_type) AS agent_type "
    "FROM subagent_files sf CROSS JOIN ingest_files f ON f.path = sf.path "
    "GROUP BY f.file_stem, sf.agent_id "
    "HAVING MAX(sf.agent_type) IS NOT NULL AND MAX(sf.agent_type) != 'fork' "
    "AND MAX(sf.is_fork) = 0")


# the Subagent runs (`r`, `a`) with a counted Request in bounds: read whole, unfiltered, to find their first
RUN_IN_BOUNDS_SQL = ("(r.session_id, a.agent_id) IN (SELECT q.session_id, s.agent_id FROM requests q "
                     "JOIN request_surface s ON s.message_id = q.message_id "
                     "WHERE q.ts_epoch >= ? AND q.ts_epoch < ?)")


# An Advisor call's id is "<id of its Request>#advisor-<n>" (ADR-0009).
ADVISOR_ID_SQL = "message_id || '#advisor-' || n"  # of a `copy_advisors` row


def advisor_of_sql(column: str, request_id: str) -> str:
    """`column` holds the id of an Advisor call of Request `request_id` (both SQL): an index range."""
    return f"{column} >= {request_id} || '#advisor-' AND {column} < {request_id} || '#advisor.'"


def compaction_times(conn: sqlite3.Connection, stem: str, agent: str) -> list[float]:
    """When one Stream compacted, in time order; `agent` '' is the Session's own requests."""
    return sorted(r[0] for r in conn.execute(
        "SELECT ts_epoch FROM compactions WHERE stem = ?" if not agent else
        "SELECT ts_epoch FROM subagent_compactions WHERE stem = ? AND agent_id = ?",
        (stem,) if not agent else (stem, agent)))


def context_tokens(input: int, cache_read: int, write_5m: int, write_1h: int) -> int:
    """Python twin of CONTEXT_SQL."""
    return input + cache_read + write_5m + write_1h
