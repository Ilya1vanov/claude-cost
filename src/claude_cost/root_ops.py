"""Managing Data roots: add, rename and remove one, in the config file and in the store.

Used by the CLI (`root add|rename|remove`) and meant for the web dashboard too. Every function
raises `RootError` (message safe to show) when it refuses; none prints. `add_root` does not read
the new root: call `ingest` afterwards. A root is identified by its path, so a rename touches only
the config; a removal also deletes the root's rows from the store (ADR-0011).
"""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Callable, Mapping

from . import config as config_mod
from . import ingest as ingest_mod
from . import cache, computed_results, ownership, pricing, startup, store
from .config import Config
from .roots import DataRootInfo, RootError, match_root, resolve_roots

# tables keyed by a transcript path (the root's ingest state, request copies and links)
_PATH_TABLES = (*ingest_mod._PATH_TABLES, "ingest_files", "subagent_files", "copy_surface")
# tables keyed by a transcript stem
_STEM_TABLES = ("turns", "tool_uses", "compactions",
                "subagent_compactions", "session_meta", "session_links", "skill_commands",
                "startup_items")
# tables keyed by the message id of a Request
_REQUEST_TABLES = ("request_cache", "request_stream", "request_attrs", "request_dims", "request_tools",
                   "request_skills", "request_surface")


def _entries(config: Config, home: Path) -> list:
    """The `data_roots` entries as written in the config file, in the order of `config.roots`."""
    raw = config_mod._read_raw(config.config_path).get("data_roots")
    return list(raw) if raw else [str(home / ".claude")]


def read_failed(root: DataRootInfo, error: Exception, retry: str) -> RootError:
    """The refusal for a root that was added to the config but could not be read: the root stays."""
    return RootError(f"Data root {root.name} added, but reading it failed: {str(error) or type(error).__name__}; {retry}")


def _abs(text: str) -> Path:
    """A config entry path as `add_root` and `match_root` store and compare it."""
    return Path(os.path.abspath(Path(text).expanduser()))


def _index(entries: list, path: Path) -> int:
    """Where the entry for the root at `path` sits among the `data_roots` entries."""
    for i, e in enumerate(entries):
        if _abs(e["path"] if isinstance(e, dict) else e) == path:
            return i
    raise RootError(f"{path} is no longer in the config file; reload and try again")


def _save(config: Config, entries: list) -> None:
    config_mod.write_value(config.config_path, "data_roots", config_mod.SETTINGS["data_roots"].coerce(entries))


def _unused_name(config: Config, name: str, except_path: Path | None = None) -> None:
    if not name.strip():
        raise RootError("a Data root name cannot be empty")
    for r in config.roots:
        if r.name == name and r.path != except_path:
            raise RootError(f"the name {name!r} is already used by the Data root at {r.path}")


def add_root(config: Config, home: Path, path: str, name: str | None = None,
             desktop_store: str | None = None) -> DataRootInfo:
    """Add a Data root to the config. Refuses a path with no `projects/` folder, a path that is
    already a root, and a name already in use; without a name the default-name rule applies and
    the resulting name is written to the entry."""
    new = Path(os.path.abspath(Path(path).expanduser()))
    if not (new / "projects").is_dir():
        raise RootError(f"{new} has no projects/ folder, so it is not a Claude config folder")
    for r in config.roots:
        if r.path == new:
            raise RootError(f"{new} is already a Data root ({r.name})")
    if name is not None:
        _unused_name(config, name)
    entries = _entries(config, home)
    if name is None:  # write the default name now, so it never moves when another root is renamed or removed
        name = next(r for r in resolve_roots([*entries, str(new)], home) if r.path == new).name
    entry: dict = {"path": str(new), "name": name}
    if desktop_store:
        entry["desktop_session_store"] = desktop_store
    _save(config, [*entries, entry])
    return next(r for r in resolve_roots([*entries, entry], home) if r.path == new)


def rename_root(config: Config, home: Path, root: str, name: str) -> DataRootInfo:
    """Change a Data root's name; nothing else, since the root is identified by its path."""
    target = match_root(config.roots, root, home)
    _unused_name(config, name, except_path=target.path)
    entries = _entries(config, home)
    i = _index(entries, target.path)
    entries[i] = {**(entries[i] if isinstance(entries[i], dict) else {"path": entries[i]}), "name": name}
    _save(config, entries)
    return DataRootInfo(target.path, name, target.account, target.desktop_session_store)


def plan_removal(config: Config, home: Path, root: str) -> tuple[DataRootInfo, int | None]:
    """What `remove_root` would delete, without deleting: the root and how many requests leave the
    store (not one that another root also holds; an Advisor call counts, as it goes with its Request).
    The count is None when the store cannot be read to count (locked, unreadable): never a false 0.
    Refuses as `remove_root` does, so a preview shows a real error."""
    target = match_root(config.roots, root, home)
    if len(config.roots) == 1:
        raise RootError(f"{target.name} is the last Data root; add another before removing it")
    return target, _count_removal(config.store_path, target.path)


def _count_removal(store_path: Path, root: Path) -> int | None:
    """Requests removing `root` deletes, read-only: a preview creates, migrates and writes nothing.
    An older-schema store is counted on an in-memory copy, migrated there."""
    if not store_path.exists():
        return 0
    try:
        src = sqlite3.connect(f"{Path(os.path.abspath(store_path)).as_uri()}?mode=ro", uri=True)
    except (sqlite3.Error, ValueError, OSError):
        return None
    conn = src
    src.row_factory = sqlite3.Row  # picking a Request's new owner reads columns by name
    try:
        if store._user_version(src) < store.LATEST_VERSION:
            conn = sqlite3.connect(":memory:")
            conn.row_factory = sqlite3.Row
            src.backup(conn)
            store.migrate(conn)
        _removal(conn, root)
        return conn.execute("SELECT COUNT(*) FROM temp._rm_gone g CROSS JOIN requests r "
                            "ON r.message_id = g.message_id").fetchone()[0]
    except sqlite3.OperationalError as e:
        return 0 if "no such table" in str(e) else None  # an empty store holds nothing to delete
    except (sqlite3.Error, store.StoreError, OSError):
        return None
    finally:
        if conn is not src:
            conn.close()
        src.close()


def remove_root(config: Config, home: Path, root: str) -> DataRootInfo:
    """Remove a Data root: its rows from the store first (one transaction), then its config entry,
    so a failed delete leaves the root configured. Refuses the last one."""
    target = match_root(config.roots, root, home)
    if len(config.roots) == 1:
        raise RootError(f"{target.name} is the last Data root; add another before removing it")
    entries = _entries(config, home)
    del entries[_index(entries, target.path)]
    conn = store.connect(config.store_path)
    try:
        delete_root_data(conn, target.path, pricing.build_table(config.prices))
    finally:
        conn.close()
    _save(config, entries)
    return target


def _removal(conn: sqlite3.Connection, root: Path) -> None:
    """What removing `root` takes, worked out into temporary tables without changing the store:
    `_rm_paths` (the root's transcript paths and their stems), `_rm_kept` (the Requests another root's
    copy also holds, owned by that copy afterwards) and `_rm_gone` (the Request ids that go, Advisor
    calls included). The one place both the preview and `delete_root_data` decide this."""
    conn.execute("CREATE TEMP TABLE _rm_paths (path TEXT PRIMARY KEY, stem TEXT NOT NULL)")
    conn.execute("CREATE TEMP TABLE _rm_kept (message_id TEXT PRIMARY KEY)")
    conn.execute("CREATE TEMP TABLE _rm_gone (message_id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO temp._rm_paths SELECT path, file_stem FROM ingest_files WHERE data_root = ?",
                 (str(root),))
    conn.execute("INSERT INTO temp._rm_gone SELECT message_id FROM requests WHERE data_root = ?", (str(root),))
    conn.execute("INSERT OR IGNORE INTO temp._rm_gone SELECT c.message_id FROM temp._rm_paths p "
                 "CROSS JOIN request_copies c ON c.path = p.path")
    conn.execute("INSERT INTO temp._rm_kept SELECT message_id FROM temp._rm_gone g WHERE EXISTS ("
                 "SELECT 1 FROM request_copies c WHERE c.message_id = g.message_id "
                 "AND c.path NOT IN (SELECT path FROM temp._rm_paths))")  # held by another root
    conn.execute("DELETE FROM temp._rm_gone WHERE message_id IN (SELECT message_id FROM temp._rm_kept)")
    # the Advisor calls ("<id>#advisor-<n>") of what goes, by index range: the temporary table drives
    # the join, so each id is one search of the `requests` index
    conn.execute("INSERT OR IGNORE INTO temp._rm_gone SELECT r.message_id FROM temp._rm_gone g "
                 "CROSS JOIN requests r ON r.message_id >= g.message_id || '#advisor-' "
                 "AND r.message_id < g.message_id || '#advisor.'")
    # those a surviving copy of a kept Request carries are written again from its new owner
    conn.execute("DELETE FROM temp._rm_gone WHERE message_id IN ("
                 "SELECT message_id || '#advisor-' || n FROM copy_advisors "
                 "WHERE message_id IN (SELECT message_id FROM temp._rm_kept) "
                 "AND path NOT IN (SELECT path FROM temp._rm_paths))")
    # where the surviving copies disagree on the Advisor calls, only the new owner's are written
    split = [r[0] for r in conn.execute(
        "SELECT message_id FROM (SELECT k.message_id, COUNT(a.n) AS calls FROM temp._rm_kept k "
        "CROSS JOIN request_copies c ON c.message_id = k.message_id "
        "LEFT JOIN copy_advisors a ON a.path = c.path AND a.message_id = c.message_id "
        "WHERE c.path NOT IN (SELECT path FROM temp._rm_paths) GROUP BY k.message_id, c.path) "
        "GROUP BY message_id HAVING MIN(calls) < MAX(calls)")]
    if split:
        rank = ingest_mod._root_rank(conn)
        removed = {r[0] for r in conn.execute("SELECT path FROM temp._rm_paths")}
        for mid in split:
            owner = ownership.pick_owner([c for c in ingest_mod._candidates(conn, mid, rank)
                                          if c["path"] not in removed])
            conn.execute("INSERT OR IGNORE INTO temp._rm_gone SELECT message_id FROM requests "
                         "WHERE message_id >= ? AND message_id < ? AND message_id NOT IN "
                         "(SELECT message_id || '#advisor-' || n FROM copy_advisors "
                         "WHERE path = ? AND message_id = ?)",
                         (mid + "#advisor-", mid + "#advisor.", owner["path"], mid))


def delete_root_data(conn: sqlite3.Connection, root: Path, price_table: dict | None = None) -> None:
    """Delete a root's requests, ingest state, request copies, transcript links and the rows of
    the transcripts only it held (Turns, Startup items, compactions, Session metadata), then regroup the
    Sessions and refresh the stored median. Spotlight picks, include edges and dismissals stay.
    A Request another root also holds is owned by that root's copy afterwards."""
    table = pricing.PRICE_TABLE if price_table is None else price_table
    with conn:
        # the write lock first: taken after a read, it fails at once while an ingest holds it
        conn.execute("BEGIN IMMEDIATE")
        _removal(conn, root)
        # the Streams whose Startup segments change, read before their Requests go
        streams = {(r[0], r[1]) for r in conn.execute(
            "SELECT DISTINCT r.session_id, COALESCE(s.agent_id, '') FROM temp._rm_gone g "
            "CROSS JOIN requests r ON r.message_id = g.message_id "
            "LEFT JOIN request_surface s ON s.message_id = r.message_id")}
        kept = {r[0] for r in conn.execute("SELECT message_id FROM temp._rm_kept")}
        streams |= ingest_mod._streams_of(conn, kept)
        for t in _PATH_TABLES:
            conn.execute(f"DELETE FROM {t} WHERE path IN (SELECT path FROM temp._rm_paths)")
        for t in ("requests", *_REQUEST_TABLES):
            conn.execute(f"DELETE FROM {t} WHERE message_id IN (SELECT message_id FROM temp._rm_gone)")
        ingest_mod._sync_web_searches(conn, kept)  # the removed root's search calls no longer count
        ingest_mod._recompute(conn, sorted(kept), table)  # the other root's copy owns it now
        conn.execute("CREATE TEMP TABLE _rm_stems AS SELECT DISTINCT stem FROM temp._rm_paths "
                     "WHERE stem NOT IN (SELECT file_stem FROM ingest_files)")  # no other root holds it
        only_here = "SELECT stem FROM temp._rm_stems"
        for t in _STEM_TABLES:
            conn.execute(f"DELETE FROM {t} WHERE stem IN ({only_here})")
        conn.execute(f"DELETE FROM session_relations WHERE child_stem IN ({only_here}) "
                     f"OR parent_stem IN ({only_here})")
        startup.forget(conn, only_here)
        gone = {r[0] for r in conn.execute(only_here)}
        streams |= ingest_mod._streams_of(conn, kept)
        startup.refresh(conn, {s for s in streams if s[0] not in gone})
        ingest_mod._regroup_sessions(conn)
        cache.classify_all(conn)  # also refreshes the lifetime median
        computed_results.clear(conn)
        for t in ("_rm_paths", "_rm_kept", "_rm_gone", "_rm_stems"):
            conn.execute(f"DROP TABLE temp.{t}")


class RootManager:
    """What the dashboard header calls to add, rename and remove Data roots (the same functions as the
    `root` subcommands). `config` is the config as last written: every change reloads it, so the
    running dashboard follows. `ingest(config, roots)` reads the given roots; `lock` is shared with
    Refresh so ingests do not overlap. Each method raises RootError when it refuses."""

    def __init__(self, env: Mapping[str, str], ingest: Callable[[Config, list[Path]], object],
                 lock: threading.Lock) -> None:
        self.env, self.ingest, self.lock = env, ingest, lock
        self.home = config_mod.home(env)
        self.config = config_mod.load_config(env)

    def _reload(self) -> None:
        self.config = config_mod.load_config(self.env)

    def add(self, path: str, name: str | None, desktop_store: str | None) -> tuple[DataRootInfo, str | None]:
        """The new root, and a warning when it was added but its first read failed."""
        with self.lock:
            self._reload()  # a terminal may have changed the file since the last call
            root = add_root(self.config, self.home, path, (name or "").strip() or None,
                            (desktop_store or "").strip() or None)
            self._reload()  # the new root's Desktop store is read from the config as written
            try:
                self.ingest(self.config, [root.path])
            except (sqlite3.Error, OSError, store.StoreError) as e:  # the root stays configured
                return root, str(read_failed(root, e, "press Refresh to retry"))
            return root, None

    def rename(self, root: str, name: str) -> DataRootInfo:
        with self.lock:
            self._reload()
            renamed = rename_root(self.config, self.home, root, name.strip())
            self._reload()
            return renamed

    def remove(self, root: str) -> DataRootInfo:
        with self.lock:
            self._reload()
            gone = remove_root(self.config, self.home, root)
            self._reload()
            return gone
