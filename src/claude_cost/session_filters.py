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
from datetime import date
from pathlib import Path
from typing import Any, Callable, NamedTuple, Sequence

# stem-keyed tables that are narrowed to the counted transcripts, like `requests`
STEM_TABLES = ("turns", "tool_uses", "compactions", "subagent_compactions",
               "skill_commands", "startup_streams", "startup_segments",
               "startup_request_rates")
_UNFILTERED = "unfiltered_requests"
_SPLIT = "_filter_split_stems"  # transcripts with Requests under several Projects, some of them hidden


@dataclass(frozen=True)
class _Format:
    """How one field of `SessionFilters` is echoed on stderr and written in `--json`."""
    label: str
    absent: str = "all"                        # what the echo line says when the filter is not given
    text: Callable[[Any], str] = ", ".join     # the echo of a given value
    json: Callable[[Any], Any] = list          # the `--json` value of a given one


class Project(NamedTuple):
    key: str   # the encoded folder name, which `requests.project` holds
    name: str  # as printed


def _names(projects: Sequence[Project]) -> list[str]:
    return [p.name for p in projects]


_FORMATS = {"sessions": _Format("Session"),
            "projects": _Format("Project", text=lambda v: ", ".join(_names(v)), json=_names),
            "started_since": _Format("Started since", "any", lambda v: v.isoformat(),
                                     lambda v: v.isoformat())}


@dataclass(frozen=True)
class SessionFilters:
    """A field is None when its filter is not given; an empty one selects nothing. Each field is
    named after its `--json` key."""
    sessions: tuple[str, ...] | None = None  # logical Session ids
    projects: tuple[Project, ...] | None = None
    # Sessions whose first Request is not earlier: a date (from local midnight) or an aware datetime
    started_since: date | None = None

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
                 stems: Sequence[str] | None, projects: Sequence[str] | None = None) -> None:
    """Shadow `requests` and the stem-keyed tables with those of the `roots` (Data root paths), the
    transcript `stems` and the Project keys `projects`; None does not narrow. Leaves no transaction
    open (the tables are made by CREATE, not INSERT), so an ingest can still write."""
    where, stem_where = [], []
    if roots is not None:
        quoted = ",".join("'" + str(r).replace("'", "''") + "'" for r in roots)  # views take no parameters
        where.append(f"data_root IN ({quoted})")
        stem_where.append(f"stem IN (SELECT file_stem FROM main.ingest_files WHERE data_root IN ({quoted}))")
    source = "main.requests"
    if stems is not None or projects is not None:
        conn.execute(f"CREATE TEMP VIEW {_UNFILTERED} AS SELECT * FROM main.requests"
                     + (f" WHERE {where[0]}" if where else ""))
        source, where = _UNFILTERED, []
    if stems is not None:
        _value_table(conn, "_filter_stems", "stem", stems)
        where.append("session_id IN (SELECT stem FROM temp._filter_stems)")
        stem_where.append("stem IN (SELECT stem FROM temp._filter_stems)")
    if projects is not None:
        _value_table(conn, "_filter_projects", "project", projects)
        in_projects = "IN (SELECT project FROM temp._filter_projects)"
        where.append(f"project {in_projects}")
        conn.execute(f"CREATE TEMP TABLE _filter_project_stems AS SELECT DISTINCT session_id AS stem "
                     f"FROM {_UNFILTERED} WHERE project {in_projects}")
        conn.execute(f"CREATE TEMP TABLE {_SPLIT} AS SELECT session_id AS stem FROM {_UNFILTERED} "
                     "WHERE session_id IN (SELECT stem FROM temp._filter_project_stems) "
                     "GROUP BY session_id HAVING COUNT(DISTINCT project) > 1")
        stem_where.append("stem IN (SELECT stem FROM temp._filter_project_stems)")
    if not where:
        return
    conn.execute("DROP VIEW IF EXISTS temp.requests")
    conn.execute(f"CREATE TEMP VIEW requests AS SELECT * FROM {source} WHERE {' AND '.join(where)}")
    for table in STEM_TABLES:  # tables keyed by transcript stem, with no data_root of their own
        narrowed = list(stem_where)
        if projects is not None and table == "tool_uses":  # a transcript may hold several Projects' calls
            narrowed.append(f"project {in_projects}")
        if projects is not None and table == "skill_commands":  # a typed command's Project (see usage.py)
            narrowed.append(f"(SELECT MIN(project) FROM {_UNFILTERED} r "
                            f"WHERE r.session_id = skill_commands.stem) {in_projects}")
        conn.execute(f"DROP VIEW IF EXISTS temp.{table}")
        conn.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} AS {table} "
                     f"WHERE {' AND '.join(narrowed)}")


def _value_table(conn: sqlite3.Connection, table: str, column: str, values: Sequence[str]) -> None:
    conn.execute(f"CREATE TEMP TABLE {table} AS SELECT CAST(value AS TEXT) AS {column} FROM json_each(?)",
                 (json.dumps(list(values)),))


def split_stems_sql(conn: sqlite3.Connection, column: str) -> str:
    """SQL that is true where `column` is a transcript stem with Requests that a Project filter hides,
    so that the sums stored for its whole Stream do not hold."""
    narrowed = conn.execute("SELECT 1 FROM temp.sqlite_master WHERE name = ?", (_SPLIT,)).fetchone()
    return f"{column} IN (SELECT stem FROM temp.{_SPLIT})" if narrowed else "0"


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
