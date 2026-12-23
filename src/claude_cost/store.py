"""Store: the local SQLite database. One row per Request."""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
  message_id TEXT PRIMARY KEY,
  data_root TEXT NOT NULL,
  project TEXT NOT NULL,
  session_id TEXT NOT NULL,
  ts_epoch REAL NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  cache_read_tokens INTEGER NOT NULL,
  cache_write_5m_tokens INTEGER NOT NULL,
  cache_write_1h_tokens INTEGER NOT NULL,
  priced INTEGER NOT NULL,
  cost_input REAL NOT NULL,
  cost_output REAL NOT NULL,
  cost_cache_write_5m REAL NOT NULL,
  cost_cache_write_1h REAL NOT NULL,
  cost_cache_read REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS requests_ts ON requests (ts_epoch);

-- Incremental ingest (additive). One row per transcript file already read: `offset` is
-- the byte position up to which complete lines were consumed.
CREATE TABLE IF NOT EXISTS ingest_files (
  path TEXT PRIMARY KEY,
  data_root TEXT NOT NULL,
  project TEXT NOT NULL,
  file_stem TEXT NOT NULL,
  offset INTEGER NOT NULL,
  first_ts_epoch REAL,
  relocated INTEGER NOT NULL DEFAULT 0
);
-- other session ids a transcript links to (continued-in, resume/clear copies)
CREATE TABLE IF NOT EXISTS transcript_links (
  path TEXT NOT NULL,
  other TEXT NOT NULL,
  PRIMARY KEY (path, other)
);
-- One row per (transcript, message id): every copy of a Request, so ownership can be
-- decided across files by message id. Kept after the transcript is deleted.
CREATE TABLE IF NOT EXISTS request_copies (
  path TEXT NOT NULL,
  message_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  ts_epoch REAL NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  cache_read_tokens INTEGER NOT NULL,
  cache_write_5m_tokens INTEGER NOT NULL,
  cache_write_1h_tokens INTEGER NOT NULL,
  is_copy INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (path, message_id)
);
CREATE INDEX IF NOT EXISTS request_copies_mid ON request_copies (message_id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- transcript stem -> the logical Session (conversation) it belongs to (ticket #3)
CREATE TABLE IF NOT EXISTS session_links (
  stem TEXT PRIMARY KEY,
  logical_session_id TEXT NOT NULL
);
-- cache event of each request's write: cold | warm | none (ticket #10, see cache.py)
CREATE TABLE IF NOT EXISTS request_cache (
  message_id TEXT PRIMARY KEY,
  event TEXT NOT NULL
);
-- per-Stream facts findings need from before their Period, stored with the cache events
-- (see cache.py): idle gap since the Stream's previous Request (NULL for its first) and the
-- context of the Stream's first Request
CREATE TABLE IF NOT EXISTS request_stream (
  message_id TEXT PRIMARY KEY,
  gap REAL,
  first_context INTEGER NOT NULL
);
-- pricing inputs not in `requests`, so a price change can re-price stored rows (ticket #5)
CREATE TABLE IF NOT EXISTS request_attrs (
  message_id TEXT PRIMARY KEY,
  speed TEXT NOT NULL,
  inference_geo TEXT NOT NULL
);
-- Explore dimensions read from the transcript (ticket #11): git branch and effort ('' = absent),
-- tools called by the request, and Skills it used (Skill tool calls, attributionSkill)
CREATE TABLE IF NOT EXISTS request_dims (
  message_id TEXT PRIMARY KEY,
  git_branch TEXT NOT NULL,
  effort TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS request_tools (
  message_id TEXT NOT NULL, tool TEXT NOT NULL, PRIMARY KEY (message_id, tool)
);
CREATE TABLE IF NOT EXISTS request_skills (
  message_id TEXT NOT NULL, skill TEXT NOT NULL, PRIMARY KEY (message_id, skill)
);
CREATE TABLE IF NOT EXISTS pricing_state(id INTEGER PRIMARY KEY CHECK (id = 1), fingerprint TEXT);
-- Surface and Subagent attribution (ticket #7). copy_surface: the Surface of each copy;
-- request_surface: the owner copy's Surface, and the Subagent that made the request (if any;
-- then requests.session_id is its parent Session).
CREATE TABLE IF NOT EXISTS copy_surface (
  path TEXT NOT NULL,
  message_id TEXT NOT NULL,
  surface TEXT NOT NULL,
  PRIMARY KEY (path, message_id)
);
CREATE TABLE IF NOT EXISTS request_surface (
  message_id TEXT PRIMARY KEY,
  surface TEXT NOT NULL,
  agent_id TEXT
);
-- one row per Subagent transcript (its ingest_files.file_stem is the parent Session's stem)
CREATE TABLE IF NOT EXISTS subagent_files (
  path TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  agent_type TEXT,
  is_fork INTEGER NOT NULL,
  tool_use_id TEXT,
  parent_agent_id TEXT,
  description TEXT
);
-- Desktop session store records: CLI session ids (current first, then priorCliSessionIds)
-- and the parent Desktop session of a Side session ('side') or Fork ('fork')
CREATE TABLE IF NOT EXISTS desktop_sessions (
  desktop_id TEXT PRIMARY KEY,
  cli_ids TEXT NOT NULL,
  parent_id TEXT,
  kind TEXT
);
-- Side session / Fork links resolved to transcript stems
CREATE TABLE IF NOT EXISTS session_relations (
  child_stem TEXT PRIMARY KEY,
  parent_stem TEXT NOT NULL,
  kind TEXT NOT NULL
);
-- Spotlights (ticket #13). session_meta: what key detection reads, per main transcript stem.
-- spotlights/spotlight_pins: user-defined Spotlights and their Picked sessions (by logical
-- session id); these are user data and survive `ingest --rebuild`. `rule` is only read by the
-- one-time migration that turns rules into Picked sessions; it is '' afterwards.
-- ADR-0004: a Spotlight is identified by `id` (generated for a user-defined one, `auto:<KEY>` for
-- an Auto-spotlight); `name` is an editable label. spotlight_pins.spotlight and
-- spotlight_includes.* hold ids. auto_spotlights: per-key state of an Auto-spotlight (its custom
-- name), keyed by key, a row only once the user changed something.
CREATE TABLE IF NOT EXISTS session_meta (
  stem TEXT PRIMARY KEY,
  custom_title TEXT,
  git_branch TEXT,
  cwd TEXT,
  first_prompt TEXT
);
CREATE TABLE IF NOT EXISTS spotlights (
  name TEXT NOT NULL,
  rule TEXT NOT NULL DEFAULT '',
  id TEXT PRIMARY KEY DEFAULT ('sp-' || lower(hex(randomblob(4))))
);
CREATE TABLE IF NOT EXISTS auto_spotlights (
  key TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  locked INTEGER NOT NULL DEFAULT 0
);
-- Dismissed sessions (ticket #67): a Session the user removed from the Auto-spotlight for `key`;
-- it stays out while it carries the key. By logical session id; user data like the pins.
CREATE TABLE IF NOT EXISTS spotlight_dismissed (
  key TEXT NOT NULL,
  session_id TEXT NOT NULL,
  PRIMARY KEY (key, session_id)
);
-- Dismissed keys (ticket #71): keys whose Auto-spotlight is hidden. Everything else about the key
-- (name, picks, dismissed sessions) stays where it is, so restoring the key brings it all back.
CREATE TABLE IF NOT EXISTS spotlight_dismissed_keys (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS spotlight_pins (
  spotlight TEXT NOT NULL,
  session_id TEXT NOT NULL,
  PRIMARY KEY (spotlight, session_id)
);
-- Include edges (ticket #56): `spotlight` includes the Spotlight with id `included`, which may be
-- an Auto-spotlight. User data like the pins; an edge whose end no longer exists is ignored.
CREATE TABLE IF NOT EXISTS spotlight_includes (
  spotlight TEXT NOT NULL,
  included TEXT NOT NULL,
  PRIMARY KEY (spotlight, included)
);
-- compact_boundary records of main transcripts (ticket #12), deduped by record uuid (resume
-- copies repeat them); `stem` is the transcript that held it first
CREATE TABLE IF NOT EXISTS compactions (
  uuid TEXT PRIMARY KEY,
  stem TEXT NOT NULL,
  ts_epoch REAL NOT NULL,
  trigger TEXT NOT NULL,
  pre_tokens INTEGER NOT NULL,
  post_tokens INTEGER NOT NULL
);
-- compact_boundary records of Subagent transcripts (ticket #107): where a Subagent's Stream first
-- compacted, so a block priced over it stops there (`stem` = the parent transcript: agent ids can
-- repeat across Sessions); not the Session's compactions (not in `compactions`)
CREATE TABLE IF NOT EXISTS subagent_compactions (
  uuid TEXT NOT NULL,
  stem TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  ts_epoch REAL NOT NULL,
  PRIMARY KEY (stem, agent_id, uuid)  -- resumed Sessions replay the uuids of their Subagents' records
);
-- Turns (ticket #25): prompts the user typed in main transcripts, deduped by record uuid
-- (resume copies repeat them); `stem` is the transcript that held it first
CREATE TABLE IF NOT EXISTS turns (
  uuid TEXT PRIMARY KEY,
  stem TEXT NOT NULL,
  ts_epoch REAL NOT NULL
);
-- Listings (ticket #16): one row per skill / MCP server listed in a session. `stem` is the
-- (parent) transcript stem, `agent_id` '' for the main agent else the Subagent that loaded it.
-- kind skill|mcp; name = skill name or the server's display name; tokens estimated from text.
CREATE TABLE IF NOT EXISTS listings (
  stem TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  project TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  ts_epoch REAL NOT NULL,
  tokens INTEGER NOT NULL,
  PRIMARY KEY (stem, agent_id, kind, name)
);
-- Listing removals (review fix): an `mcp_instructions_delta` `removedNames` entry; the Listing
-- stops being read from ts_epoch on.
CREATE TABLE IF NOT EXISTS listing_removals (
  stem TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  ts_epoch REAL NOT NULL,
  PRIMARY KEY (stem, agent_id, kind, name, ts_epoch)
);
-- Skill calls and MCP tool calls, deduped by tool_use id; mcp name = normalised server key
CREATE TABLE IF NOT EXISTS tool_uses (
  tool_use_id TEXT PRIMARY KEY,
  stem TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  project TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  ts_epoch REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tool_uses_ts ON tool_uses (ts_epoch);
"""


class StoreError(Exception):
    """The store cannot be opened by this version; the message says why."""


class MigrationError(StoreError):
    """A migration step failed; the store was left exactly as it was."""


class StoreTooNewError(StoreError):
    """The store was written by a newer claude-cost than the running one."""


def _statements(script: str):
    """Split a SQL script into statements, so they run inside the caller's transaction
    (`executescript` would commit it)."""
    buf = ""
    for line in script.splitlines():
        if line.lstrip().startswith("--"):
            continue
        buf += line + "\n"
        if sqlite3.complete_statement(buf):
            yield buf
            buf = ""
    if buf.strip():
        raise ValueError(f"the script ends with an unterminated statement: {buf.strip()[:60]!r}")


def _to_v1(conn: sqlite3.Connection) -> None:
    """An unversioned store (or an empty one) to version 1: the ad hoc migrations, in order.
    The dropped Subagent compactions table is refilled by the next ingest, which re-reads every
    transcript while its `subagent_compactions_v2` marker is absent."""
    if any(r[1] == "uuid" and r[5] for r in conn.execute("PRAGMA table_info(subagent_compactions)")):
        conn.execute("DROP TABLE subagent_compactions")  # keyed by uuid alone
        conn.execute("DELETE FROM meta WHERE key = 'subagent_compactions_v2'")
    for statement in _statements(SCHEMA):
        conn.execute(statement)
    _migrate_spotlight_ids(conn)
    if not any(r[1] == "locked" for r in conn.execute("PRAGMA table_info(auto_spotlights)")):
        conn.execute("ALTER TABLE auto_spotlights ADD COLUMN locked INTEGER NOT NULL DEFAULT 0")


V2 = """
-- Advisor calls (ADR-0009): a row in `requests` with is_advisor = 1 and the id
-- `<message id>#advisor-<n>`. copy_advisors: the advisor iterations each copy of a Request
-- carries, so ownership recompute can rebuild its Advisor calls without the transcript.
CREATE TABLE IF NOT EXISTS copy_advisors (
  path TEXT NOT NULL,
  message_id TEXT NOT NULL,
  n INTEGER NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  cache_read_tokens INTEGER NOT NULL,
  cache_write_5m_tokens INTEGER NOT NULL,
  cache_write_1h_tokens INTEGER NOT NULL,
  PRIMARY KEY (path, message_id, n)
);
"""


def _to_v2(conn: sqlite3.Connection) -> None:
    """Advisor calls. Stores from before hold none; the next ingest re-reads every transcript
    while its `advisor_calls` marker is absent (see `ingest.REBUILD_MARKERS`)."""
    if not any(r[1] == "is_advisor" for r in conn.execute("PRAGMA table_info(requests)")):
        conn.execute("ALTER TABLE requests ADD COLUMN is_advisor INTEGER NOT NULL DEFAULT 0")
    for statement in _statements(V2):
        conn.execute(statement)


def _to_v3(conn: sqlite3.Connection) -> None:
    """Web search fee: the search count of each Request copy and the fee as a Cost component.
    The count is read from transcripts, so the next ingest re-reads every transcript while its
    `web_searches` marker is absent."""
    for table, column, ddl in (("requests", "cost_web_search", "REAL"),
                               ("requests", "web_searches", "INTEGER"),
                               ("request_copies", "web_searches", "INTEGER")):
        if not any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})")):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl} NOT NULL DEFAULT 0")
    conn.execute("CREATE TABLE IF NOT EXISTS web_search_calls (path TEXT NOT NULL, tool_use_id TEXT NOT NULL, "
                 "message_id TEXT NOT NULL, search_count INTEGER NOT NULL DEFAULT 0, "
                 "PRIMARY KEY (path, tool_use_id))")
    conn.execute("CREATE INDEX IF NOT EXISTS web_search_calls_tool_use ON web_search_calls (tool_use_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS web_search_calls_message ON web_search_calls (message_id)")
    conn.execute("DELETE FROM meta WHERE key = 'web_searches'")


def _to_v4(conn: sqlite3.Connection) -> None:
    """Skill attribution (ADR-0010): the `attributionSkill` each Request was recorded with, kept
    apart from `request_skills` (the union Unused startup item reads). The next ingest re-reads every
    transcript while its `skill_attribution` marker is absent (see `ingest.REBUILD_MARKERS`)."""
    conn.execute("CREATE TABLE IF NOT EXISTS request_attribution "
                 "(message_id TEXT PRIMARY KEY, skill TEXT NOT NULL)")
    conn.execute("DELETE FROM meta WHERE key = 'skill_attribution'")


def _to_v5(conn: sqlite3.Connection) -> None:
    """Typed skill slash commands (Skill invocations, #162): one row per typed prompt carrying
    `<command-name>`, `confirmed` once its `isMeta` skill-body record (same promptId) is seen, which
    built-in commands never have. Skill tool calls are already in `tool_uses`. The next ingest
    re-reads every transcript while its `skill_invocations` marker is absent."""
    conn.execute("CREATE TABLE IF NOT EXISTS skill_commands (prompt_id TEXT PRIMARY KEY, "
                 "stem TEXT NOT NULL, ts_epoch REAL NOT NULL, name TEXT NOT NULL, "
                 "confirmed INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE INDEX IF NOT EXISTS skill_commands_ts ON skill_commands (ts_epoch)")
    conn.execute("DELETE FROM meta WHERE key = 'skill_invocations'")


def _to_v6(conn: sqlite3.Connection) -> None:
    """Skill invocation confirmation narrowed: built-in commands also write an `isMeta` record
    (caveat, stdout) under the typed command's promptId, so earlier `confirmed` flags are void. The
    next ingest re-reads every transcript while its `skill_confirmation` marker is absent."""
    conn.execute("UPDATE skill_commands SET confirmed = 0")
    conn.execute("DELETE FROM meta WHERE key = 'skill_confirmation'")


def _to_v7(conn: sqlite3.Connection) -> None:
    """Skill invocation confirmation by parent link: a promptId can span many later records (after a
    typed `/compact`, later prompts and `isMeta` records share it), so a typed command is keyed by
    its record uuid and confirmed by the `isMeta` skill body whose `parentUuid` is that uuid. The
    next ingest re-reads every transcript while its `skill_body_link` marker is absent."""
    conn.execute("DROP TABLE IF EXISTS skill_commands")
    conn.execute("CREATE TABLE skill_commands (uuid TEXT PRIMARY KEY, "
                 "stem TEXT NOT NULL, ts_epoch REAL NOT NULL, name TEXT NOT NULL, "
                 "confirmed INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE INDEX skill_commands_ts ON skill_commands (ts_epoch)")
    conn.execute("DELETE FROM meta WHERE key = 'skill_body_link'")


def _to_v8(conn: sqlite3.Connection) -> None:
    """MCP result cost (ADR-0012, #177). `mcp_results`: the size in tokens of each MCP tool result,
    keyed by the Stream (transcript stem and agent id, '' = main) that holds it; its server is the
    `tool_uses` row of the same tool_use_id. `request_mcp`: per Request and server, the SHARE
    (0..1) of the Request's input-side cost (input, cache writes, cache read) the server's carried
    results account for, stored as a fraction rather than dollars so a re-price cannot stale it;
    a Request's shares sum to at most 1. The next ingest re-reads every transcript while its
    `mcp_results` marker is absent."""
    conn.execute("CREATE TABLE IF NOT EXISTS mcp_results (stem TEXT NOT NULL, agent_id TEXT NOT NULL, "
                 "tool_use_id TEXT NOT NULL, ts_epoch REAL NOT NULL, tokens INTEGER NOT NULL, "
                 "PRIMARY KEY (stem, agent_id, tool_use_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS request_mcp (message_id TEXT NOT NULL, "
                 "server TEXT NOT NULL, share REAL NOT NULL, PRIMARY KEY (message_id, server))")
    conn.execute("DELETE FROM meta WHERE key = 'mcp_results'")


def _to_v9(conn: sqlite3.Connection) -> None:
    """MCP results keep character counts (ADR-0016, #202): `mcp_results.chars` replaces `tokens`,
    so a Request's share is sized with the rate of its own model. The old rows and the shares
    worked out from them are dropped; the next ingest re-reads every transcript while its
    `mcp_result_chars` marker is absent."""
    conn.execute("DROP TABLE mcp_results")
    conn.execute("CREATE TABLE mcp_results (stem TEXT NOT NULL, agent_id TEXT NOT NULL, "
                 "tool_use_id TEXT NOT NULL, ts_epoch REAL NOT NULL, chars INTEGER NOT NULL, "
                 "PRIMARY KEY (stem, agent_id, tool_use_id))")
    conn.execute("DELETE FROM request_mcp")
    conn.execute("DELETE FROM meta WHERE key = 'mcp_result_chars'")


def _to_v10(conn: sqlite3.Connection) -> None:
    """Startup items (#201, #203): one row per part of an item a Stream loads, with its character
    count and its place in the prompt (`zone`: the front is tools and the system prompt, the rest
    the reminders after it). `ts_epoch` 0 applies from the start of the Stream. The next ingest
    re-reads every transcript while its `startup_items` marker is absent."""
    conn.execute("CREATE TABLE IF NOT EXISTS startup_items (stem TEXT NOT NULL, agent_id TEXT NOT NULL, "
                 "kind TEXT NOT NULL, name TEXT NOT NULL, part TEXT NOT NULL, zone TEXT NOT NULL, "
                 "ts_epoch REAL NOT NULL, chars INTEGER NOT NULL, "
                 "PRIMARY KEY (stem, agent_id, kind, name, part))")
    conn.execute("DELETE FROM meta WHERE key = 'startup_items'")


def _to_v11(conn: sqlite3.Connection) -> None:
    """Built-in tool calls (#201, #206): `tool_uses` also holds one row of kind `tool` per distinct
    tool call id of a built-in tool, so a Startup item's uses count calls, not Requests. No table
    changes; the next ingest re-reads every transcript while its `tool_calls` marker is absent."""
    conn.execute("DELETE FROM meta WHERE key = 'tool_calls'")


def _to_v12(conn: sqlite3.Connection) -> None:
    """Unused startup item (#201, #207): its Startup items table replaces the listing tables, which
    only the old Unused listing read. Amounts of past Periods change with it."""
    conn.execute("DROP TABLE IF EXISTS listings")
    conn.execute("DROP TABLE IF EXISTS listing_removals")


def _to_v13(conn: sqlite3.Connection) -> None:
    """Requests by transcript: an ingest looks up each Stream it read, and a full re-read all of them."""
    conn.execute("CREATE INDEX IF NOT EXISTS requests_session ON requests (session_id, ts_epoch)")


V14 = """
-- Startup items pre-aggregated by segment (ADR-0019, #232); the Startup ledger owns and fills them.
-- startup_item_ids: an integer id per Startup item, so grouping at load time is on integers.
-- startup_streams: the Streams that have segments; multi_root: their Requests sit under more than
-- one Data root, so a root selection cannot use sums stored over the whole Stream. The Stream's
-- facts, which no Period changes: its first Request (time, model), skipped (Unaccounted tokens leave
-- it out), unaccounted (what its start leaves unexplained) and its first prompt's length.
-- startup_segments: the parts of one Stream and zone loaded and removed at the same moments
-- (loaded_until is infinity while loaded); whole_rate is the cost per character of its Requests.
-- startup_segment_items: one row per part in a segment; sub names an MCP server's tool part.
-- startup_request_rates: per Request in time order (ts_epoch, message_id): characters per zone, the
-- rate (cost per character) per zone, the Stream's running sum of it, the tokens-per-character scale.
-- (`_to_v16` adds the zone of deferred tool names.)
CREATE TABLE IF NOT EXISTS startup_item_ids (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, UNIQUE (kind, name)
);
CREATE TABLE IF NOT EXISTS startup_streams (
  stem TEXT NOT NULL, agent_id TEXT NOT NULL, multi_root INTEGER NOT NULL,
  first_ts REAL NOT NULL, first_model TEXT NOT NULL, skipped INTEGER NOT NULL, unaccounted INTEGER NOT NULL,
  prompt_chars INTEGER NOT NULL,
  PRIMARY KEY (stem, agent_id)
);
CREATE TABLE IF NOT EXISTS startup_segments (
  id INTEGER PRIMARY KEY, stem TEXT NOT NULL, agent_id TEXT NOT NULL, zone TEXT NOT NULL,
  loaded_from REAL NOT NULL, loaded_until REAL NOT NULL, whole_rate REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS startup_segments_stream ON startup_segments (stem, agent_id);
CREATE TABLE IF NOT EXISTS startup_segment_items (
  segment INTEGER NOT NULL, item INTEGER NOT NULL, sub TEXT, chars INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS startup_segment_items_segment ON startup_segment_items (segment);
CREATE TABLE IF NOT EXISTS startup_request_rates (
  stem TEXT NOT NULL, agent_id TEXT NOT NULL, ts_epoch REAL NOT NULL, message_id TEXT NOT NULL,
  chars_front INTEGER NOT NULL, chars_rest INTEGER NOT NULL, chars_per_token REAL NOT NULL,
  scale REAL NOT NULL, rate_front REAL NOT NULL, rate_rest REAL NOT NULL,
  sum_front REAL NOT NULL, sum_rest REAL NOT NULL,
  PRIMARY KEY (stem, agent_id, ts_epoch, message_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS startup_request_rates_message ON startup_request_rates (message_id);
"""


def _to_v14(conn: sqlite3.Connection) -> None:
    """Segment tables (ADR-0019, #232); ingest keeps them current. `_to_v17` fills them for an
    existing store: the ledger writes the latest columns."""
    for statement in _statements(V14):
        conn.execute(statement)


V15 = """
-- Computed results (ADR-0019, #236); computed_results.py owns them. `stamp` is the data stamp a result
-- was computed under; the one row of computed_results_stamp moves whenever the data they use changes.
CREATE TABLE IF NOT EXISTS computed_results (
  key TEXT PRIMARY KEY, stamp INTEGER NOT NULL, value BLOB NOT NULL, size INTEGER NOT NULL,
  last_used INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS computed_results_used ON computed_results (last_used);
CREATE TABLE IF NOT EXISTS computed_results_stamp (id INTEGER PRIMARY KEY CHECK (id = 1), stamp INTEGER NOT NULL);
INSERT OR IGNORE INTO computed_results_stamp VALUES (1, 0);
"""


def _to_v15(conn: sqlite3.Connection) -> None:
    """Computed results table. No rebuild marker: it starts empty and fills as queries run."""
    for statement in _statements(V15):
        conn.execute(statement)


def _to_v16(conn: sqlite3.Connection) -> None:
    """Deferred tool names have a rate of their own (#262, ADR-0016): each Request keeps their
    characters, rate and running sum apart. `_to_v17` fills them."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(startup_request_rates)")}
    for column, kind in (("chars_names", "INTEGER"), ("name_chars_per_token", "REAL"), ("rate_names", "REAL"),
                         ("sum_names", "REAL")):
        if column not in have:
            conn.execute(f"ALTER TABLE startup_request_rates ADD COLUMN {column} {kind} NOT NULL DEFAULT 0")


def _to_v17(conn: sqlite3.Connection) -> None:
    """A removed MCP server counts until the next compaction (#263, ADR-0015). The segment tables are
    filled again for every Stream of an existing store, and the computed results cleared. No rebuild
    marker: it needs no transcript."""
    from . import computed_results, startup  # here: neither is a dependency of the store's
    startup.refresh(conn)
    computed_results.clear(conn)


def _to_v18(conn: sqlite3.Connection) -> None:
    """MCP calls keep their tool name (#265). The re-read that `ingest.REREAD` asks for fills it in;
    a call whose transcript is gone has none."""
    if not any(r[1] == "tool" for r in conn.execute("PRAGMA table_info(tool_uses)")):
        conn.execute("ALTER TABLE tool_uses ADD COLUMN tool TEXT")


def _to_v19(conn: sqlite3.Connection) -> None:
    """Indexes for finding a transcript by its id and the copied Requests (#293). The `meta` rows
    that held learned figures before they were Computed results go."""
    conn.execute("CREATE INDEX IF NOT EXISTS ingest_files_stem ON ingest_files (file_stem)")
    conn.execute("CREATE INDEX IF NOT EXISTS request_copies_copied "
                 "ON request_copies (path, session_id, ts_epoch) WHERE is_copy = 1")
    conn.execute("DELETE FROM meta WHERE key IN ('compact_key', 'compact_analysis', 'bare_subagent_context') "
                 "OR key LIKE 'scoped:%'")


# Ordered migration steps: step N takes a store at version N-1 to version N. To change the schema
# append a step; never edit SCHEMA or an earlier step (SCHEMA is the version-1 shape). One exception:
# `_to_v14` no longer calls `startup.refresh`. The ledger writes the latest columns, which don't exist
# at that step, so an upgrade from before version 14 would fail; `_to_v17` fills the tables instead.
MIGRATIONS = [_to_v1, _to_v2, _to_v3, _to_v4, _to_v5, _to_v6, _to_v7, _to_v8, _to_v9, _to_v10, _to_v11, _to_v12, _to_v13, _to_v14, _to_v15, _to_v16, _to_v17, _to_v18, _to_v19]
LATEST_VERSION = len(MIGRATIONS)


def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def schema_version(path: Path) -> int:
    """The schema version of the store file, 0 when it does not exist yet. Never migrates."""
    if not path.exists():
        return 0
    conn = sqlite3.connect(path)
    try:
        return _user_version(conn)
    finally:
        conn.close()


def _too_new(found: int) -> StoreTooNewError:
    return StoreTooNewError(f"the store is at schema version {found}, newer than this claude-cost "
                            f"understands ({LATEST_VERSION}); update claude-cost, the store was not read")


def migrate(conn: sqlite3.Connection) -> bool:
    """Bring the store to LATEST_VERSION: every pending step in one transaction, so a failure
    leaves the store as it was. Returns whether anything ran."""
    found = _user_version(conn)
    if found > LATEST_VERSION:
        raise _too_new(found)
    if found == LATEST_VERSION:
        return False
    mode = conn.isolation_level
    conn.isolation_level = None  # explicit transaction control
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            found = _user_version(conn)  # another process may have migrated meanwhile
            if found > LATEST_VERSION:
                raise _too_new(found)
            for step in MIGRATIONS[found:]:
                step(conn)
            conn.execute(f"PRAGMA user_version = {LATEST_VERSION}")
            conn.execute("COMMIT")
        except Exception as e:
            conn.execute("ROLLBACK")
            if isinstance(e, StoreError):
                raise
            raise MigrationError(f"{e}") from e
    finally:
        conn.isolation_level = mode
    return True


def connect(path: Path, schema: bool = True) -> sqlite3.Connection:
    """`schema=False` skips migration: for per-request opens of an initialised store."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    if schema:
        try:
            migrate(conn)
        except StoreError:
            conn.close()
            raise
    return conn


def backup(path: Path, version: str) -> Path:
    """Copy the store beside itself as `<name>.<version>.bak`, keeping only that one backup."""
    target = path.with_name(f"{path.name}.{version}.bak")
    source = sqlite3.connect(path)
    dest = sqlite3.connect(target)
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()
    for old in path.parent.glob(f"{path.name}.*.bak"):
        if old != target:
            old.unlink()
    return target


def set_auto_state(conn: sqlite3.Connection, key: str, name: str | None = None,
                   locked: bool | None = None) -> None:
    """Set an Auto-spotlight's custom name and/or Locked state, keeping the per-key row only while
    it holds something: a row with the default name (the key) that is not locked is dropped."""
    conn.execute("INSERT OR IGNORE INTO auto_spotlights (key, name) VALUES (?, ?)", (key, key))
    if name is not None:
        conn.execute("UPDATE auto_spotlights SET name = ? WHERE key = ?", (name, key))
    if locked is not None:
        conn.execute("UPDATE auto_spotlights SET locked = ? WHERE key = ?", (int(locked), key))
    conn.execute("DELETE FROM auto_spotlights WHERE key = ? AND name = key AND NOT locked", (key,))


def _migrate_spotlight_ids(conn: sqlite3.Connection) -> None:
    """One-time (ADR-0004): a store whose `spotlights` table has no `id` column is name-keyed;
    give each user-defined Spotlight an id and rewrite pins and include edges from names to ids.
    A name that is no user-defined Spotlight was an Auto-spotlight's key, whose id is `auto:<KEY>`."""
    if any(r[1] == "id" for r in conn.execute("PRAGMA table_info(spotlights)")):
        return
    old = conn.execute("SELECT name, rule FROM spotlights").fetchall()
    pins = conn.execute("SELECT spotlight, session_id FROM spotlight_pins").fetchall()
    edges = conn.execute("SELECT spotlight, included FROM spotlight_includes").fetchall()
    ids = {r[0]: "sp-" + uuid.uuid4().hex[:8] for r in old}

    def to_id(name: str) -> str:
        return ids.get(name) or f"auto:{name}"
    # runs inside migrate()'s transaction
    conn.execute("DROP TABLE spotlights")
    conn.execute("CREATE TABLE spotlights (name TEXT NOT NULL, rule TEXT NOT NULL DEFAULT '', "
                 "id TEXT PRIMARY KEY DEFAULT ('sp-' || lower(hex(randomblob(4)))))")
    conn.executemany("INSERT INTO spotlights (name, rule, id) VALUES (?, ?, ?)",
                     [(n, rule, ids[n]) for n, rule in old])
    conn.execute("DELETE FROM spotlight_pins")
    conn.executemany("INSERT OR IGNORE INTO spotlight_pins VALUES (?, ?)",
                     [(to_id(n), sid) for n, sid in pins])
    conn.execute("DELETE FROM spotlight_includes")
    conn.executemany("INSERT OR IGNORE INTO spotlight_includes VALUES (?, ?)",
                     [(to_id(a), to_id(b)) for a, b in edges])
