"""Computed results (ADR-0019): the results of the slowest queries and the figures learned on first
read (ADR-0003), kept in the store so the next identical query reads them instead of computing them again.

A result is stored as zlib-compressed JSON (never pickle: a store file must not be able to run code) under a key
that names the query and everything besides the data that can change it. It is valid only for the
data it was computed from: `clear`, called in the same transaction as every change to that data,
empties the table and moves the stamp. A reader notes the stamp before it computes and saves its
result only if the stamp is still the same, checked in the saving transaction, so a result computed
from data an ingest has since replaced is never kept.

Reads write here, so nothing may make a read fail or wait for an ingest: every error is a miss (or a
skipped save), the connections are short-lived with almost no lock wait, and no transaction is left open.
"""
from __future__ import annotations

import dataclasses
import importlib
from importlib import metadata
import json
import sqlite3
import zlib
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any, TypeVar

LIMIT_BYTES = 64 * 1024 * 1024  # of stored results; the least recently used go first
LOCK_WAIT_SECONDS = 0.05  # the longest a read waits on a lock held by an ingest

T = TypeVar("T")


def clear(conn: sqlite3.Connection) -> None:
    """Drop every result and move the stamp, in the caller's transaction."""
    conn.execute("DELETE FROM computed_results")
    conn.execute("UPDATE computed_results_stamp SET stamp = stamp + 1")


def key(method: str, args: list, inputs: dict) -> str:
    """The key of a query: its method and arguments, and `inputs` (everything else its result
    depends on: Data root selection, settings, time zone), with the claude-cost version."""
    try:
        version = metadata.version("claude-cost")
    except metadata.PackageNotFoundError:
        version = ""
    return json.dumps([version, method, args, inputs], sort_keys=True, default=str)


def fetch(conn: sqlite3.Connection, key: str, compute: Callable[[], T]) -> T:
    """The stored result for `key`, else `compute()`, which is then stored. `conn` is any connection
    to the store; it is only used to find the file, and is never written. Inside a transaction of
    `conn` its snapshot may be older than the stamp read here, so the result is computed and not kept."""
    return fetch_many(conn, [key], lambda _: [compute()])[0]


def fetch_many(conn: sqlite3.Connection, keys: list[str], compute: Callable[[list[str]], list],
               forget: Callable[[], None] = lambda: None) -> list:
    """`fetch` for several results that share work: the result of each of `keys`, in their order.
    `compute(missing)` gives those not stored, in the order of `missing`, so that what they share is
    loaded once. The one stamp is read before any of that, and each is stored only under it. When the
    data changes during the compute and some were stored, all are computed once more, after `forget()`
    has dropped what the caller holds from the old data."""
    path = _path(conn)
    if path is None or conn.in_transaction:
        return compute(keys) if keys else []
    stamp, found = _read(path, keys)
    missing = [k for k in keys if k not in found]
    if missing:
        computed = dict(zip(missing, compute(missing)))
        if found and _read(path, [])[0] not in (stamp, None):  # an ingest came between: the found are older
            forget()
            return compute(keys)  # once, so that one answer never mixes the two; not kept
        found |= computed
        if stamp is not None:
            _save(path, stamp, computed)
    return [found[k] for k in keys]


def _path(conn: sqlite3.Connection) -> Path | None:
    try:
        file = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
    except (sqlite3.Error, StopIteration):
        return None
    return Path(file) if file else None


def _open(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path, timeout=LOCK_WAIT_SECONDS, isolation_level=None)


def _read(path: Path, keys: list[str]) -> tuple[int | None, dict[str, Any]]:
    """(stamp, stored values by key): the stamp to compute under and the values of `keys` that are
    stored and current. The stamp is None when the store cannot be read now (then nothing is saved either)."""
    try:
        conn = _open(path)
        try:
            stamp = conn.execute("SELECT stamp FROM computed_results_stamp").fetchone()[0]
            found = {}
            for key in keys:
                row = conn.execute("SELECT value FROM computed_results WHERE key = ? AND stamp = ?",
                                   (key, stamp)).fetchone()
                if row is None:
                    continue
                try:
                    found[key] = decode(row[0])
                except Exception:  # unreadable: a miss, and the computed result replaces it
                    pass
            try:
                if found:  # one statement, so one commit however many were read
                    conn.execute("UPDATE computed_results SET last_used = "
                                 "(SELECT COALESCE(MAX(last_used), 0) + 1 FROM computed_results) "
                                 "WHERE key IN (SELECT value FROM json_each(?))", (json.dumps(list(found)),))
            except sqlite3.Error:  # locked by an ingest: the results are served anyway
                pass
            return stamp, found
        finally:
            conn.close()
    except sqlite3.Error:
        return None, {}


def _save(path: Path, stamp: int, values: dict[str, object]) -> None:
    blobs = []
    for key, value in values.items():
        try:
            blob = encode(value)
        except Exception:  # a type this module does not store
            continue
        if len(blob) <= LIMIT_BYTES:
            blobs.append((key, blob))
    if not blobs:
        return
    try:
        conn = _open(path)
    except sqlite3.Error:
        return
    try:
        conn.execute("BEGIN IMMEDIATE")  # at once or not at all: an ingest holding the lock wins
        now = conn.execute("SELECT stamp FROM computed_results_stamp").fetchone()[0]
        if now != stamp:  # an ingest changed the data since the stamp was read
            conn.execute("ROLLBACK")
            return
        for key, blob in blobs:
            conn.execute("INSERT OR REPLACE INTO computed_results VALUES (?, ?, ?, ?, "
                         "(SELECT COALESCE(MAX(last_used), 0) + 1 FROM computed_results))",
                         (key, stamp, blob, len(blob)))
        total = conn.execute("SELECT SUM(size) FROM computed_results").fetchone()[0]
        if total > LIMIT_BYTES:
            for old, size in conn.execute("SELECT key, size FROM computed_results ORDER BY last_used").fetchall():
                conn.execute("DELETE FROM computed_results WHERE key = ?", (old,))
                total -= size
                if total <= LIMIT_BYTES:
                    break
        conn.execute("COMMIT")
    except sqlite3.Error:
        pass
    finally:
        conn.close()  # rolls back whatever a failure left open


# JSON with one tagged object per type JSON lacks; lists are lists, and no plain dict is ever written.
def _enc(v: Any) -> Any:
    if v is None or type(v) in (bool, int, float, str):
        return v
    if type(v) is list:
        return [_enc(x) for x in v]
    if type(v) is tuple:
        return {"T": [_enc(x) for x in v]}
    if type(v) is dict:
        return {"M": [[_enc(k), _enc(x)] for k, x in v.items()]}
    if type(v) in (set, frozenset):
        return {"S" if type(v) is set else "F": [_enc(x) for x in v]}
    if type(v) is datetime:  # before date: a datetime is a date
        return {"DT": v.isoformat()}
    if type(v) is date:
        return {"D": v.isoformat()}
    if dataclasses.is_dataclass(v) and not isinstance(v, type) and type(v).__module__.startswith("claude_cost"):
        cls = type(v)
        return {"C": f"{cls.__module__}:{cls.__qualname__}",
                "v": [_enc(getattr(v, f.name)) for f in dataclasses.fields(v)]}
    raise TypeError(f"cannot store a {type(v).__name__}")


def _class(name: str) -> type:
    module, _, qualname = name.partition(":")
    if module != "claude_cost" and not module.startswith("claude_cost."):
        raise ValueError(name)
    cls: Any = importlib.import_module(module)
    for part in qualname.split("."):
        cls = getattr(cls, part)
    if not (isinstance(cls, type) and dataclasses.is_dataclass(cls)):
        raise ValueError(name)
    return cls


def _dec(v: Any) -> Any:
    if isinstance(v, list):
        return [_dec(x) for x in v]
    if not isinstance(v, dict):
        return v
    (tag, body), *rest = v.items()
    if tag == "T":
        return tuple(_dec(x) for x in body)
    if tag == "M":
        return {_dec(k): _dec(x) for k, x in body}
    if tag == "S":
        return {_dec(x) for x in body}
    if tag == "F":
        return frozenset(_dec(x) for x in body)
    if tag == "DT":
        return datetime.fromisoformat(body)
    if tag == "D":
        return date.fromisoformat(body)
    if tag == "C":
        cls, values = _class(body), rest[0][1]
        fields = dataclasses.fields(cls)
        if len(fields) != len(values):
            raise ValueError("the class has other fields now")
        obj = object.__new__(cls)  # no __init__: the stored values are what was computed
        for f, x in zip(fields, values):
            object.__setattr__(obj, f.name, _dec(x))
        return obj
    raise ValueError(tag)


def encode(value: object) -> bytes:
    return zlib.compress(json.dumps(_enc(value), separators=(",", ":")).encode(), 1)


def decode(blob: bytes) -> object:
    return _dec(json.loads(zlib.decompress(blob)))
