"""The Session filters (ADR-0021): one value for what a command or a service narrows to, and the
temporary views that apply a Data root selection and these filters to a connection.

The views are two layers. With Session filters on, `unfiltered_requests` holds the Requests of the
selected Data roots and `requests` the filtered ones over it, so what a filter must not change
(names, when a Subagent run started) is read from the first. What is learned from history is not
read at all on such a connection."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Callable, Sequence

# stem-keyed tables that are narrowed to the counted transcripts, like `requests`
STEM_TABLES = ("turns", "tool_uses", "compactions", "subagent_compactions",
               "skill_commands", "startup_streams", "startup_segments",
               "startup_request_rates")
_UNFILTERED = "unfiltered_requests"


@dataclass(frozen=True)
class _Format:
    """How one field of `SessionFilters` is echoed on stderr and written in `--json`."""
    label: str
    absent: str = "all"                        # what the echo line says when the filter is not given
    text: Callable[[Any], str] = ", ".join     # the echo of a given value
    json: Callable[[Any], Any] = list          # the `--json` value of a given one


_FORMATS = {"sessions": _Format("Session")}


@dataclass(frozen=True)
class SessionFilters:
    """A field is None when its filter is not given; an empty one selects nothing. Each field is
    named after its `--json` key."""
    sessions: tuple[str, ...] | None = None  # logical Session ids

    @property
    def narrows(self) -> bool:
        return any(getattr(self, f.name) is not None for f in fields(self))

    def lines(self, accepted: Sequence[str]) -> list[str]:
        """The stderr echo lines of the filters (field names) a command accepts."""
        return [f"{_FORMATS[n].label}: "
                + (_FORMATS[n].absent if getattr(self, n) is None else _FORMATS[n].text(getattr(self, n)))
                for n in accepted]

    def json(self, accepted: Sequence[str]) -> dict:
        return {n: None if getattr(self, n) is None else _FORMATS[n].json(getattr(self, n)) for n in accepted}


class LearnedFigureError(RuntimeError):
    """A read of a learned figure on a connection narrowed by Session filters."""


def create_views(conn: sqlite3.Connection, roots: Sequence[str | Path] | None,
                 stems: Sequence[str] | None) -> None:
    """Shadow `requests` and the stem-keyed tables with those of the `roots` (Data root paths) and
    the transcript `stems`; None does not narrow. Leaves no transaction open (the table is made by
    CREATE, not INSERT), so an ingest can still write."""
    where, stem_where = [], []
    if roots is not None:
        quoted = ",".join("'" + str(r).replace("'", "''") + "'" for r in roots)  # views take no parameters
        where.append(f"data_root IN ({quoted})")
        stem_where.append(f"stem IN (SELECT file_stem FROM main.ingest_files WHERE data_root IN ({quoted}))")
    source = "main.requests"
    if stems is not None:
        conn.execute("CREATE TEMP TABLE _filter_stems AS SELECT CAST(value AS TEXT) AS stem FROM json_each(?)",
                     (json.dumps(list(stems)),))
        conn.execute(f"CREATE TEMP VIEW {_UNFILTERED} AS SELECT * FROM main.requests"
                     + (f" WHERE {where[0]}" if where else ""))
        source, where = _UNFILTERED, ["session_id IN (SELECT stem FROM temp._filter_stems)"]
        stem_where.append("stem IN (SELECT stem FROM temp._filter_stems)")
    if not where:
        return
    conn.execute("DROP VIEW IF EXISTS temp.requests")
    conn.execute(f"CREATE TEMP VIEW requests AS SELECT * FROM {source} WHERE {where[0]}")
    for table in STEM_TABLES:  # tables keyed by transcript stem, with no data_root of their own
        conn.execute(f"DROP VIEW IF EXISTS temp.{table}")
        conn.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE {' AND '.join(stem_where)}")


def _filtered(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM temp.sqlite_master WHERE name = ?", (_UNFILTERED,)).fetchone() is not None


def unfiltered(conn: sqlite3.Connection) -> str:
    """The relation to read what the Session filters must not change: the Requests of the selected
    Data roots, whatever the filters."""
    return _UNFILTERED if _filtered(conn) else "requests"


def require_unfiltered(conn: sqlite3.Connection) -> None:
    """Raise on a narrowed connection: a figure learned there would be kept as the baseline."""
    if _filtered(conn):
        raise LearnedFigureError("a learned figure cannot be read with Session filters on")
