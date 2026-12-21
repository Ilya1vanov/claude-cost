"""The noun runner: one place for what every reporting noun's `list` shares (sorting, `--top`, the
filter lines on stderr, the text table and `--json`). A noun supplies a `Report`; the runner does the rest
(ADR-0017). Only `list` for `extensions` so far; later nouns and `show` build on the same shapes."""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Protocol, Sequence

from .query import EXTENSION_KINDS, Period, resolve_periods
from .roots import DataRootInfo

NUMBER, TEXT = "desc", "asc"  # a column's natural order: numbers high to low, text A to Z


@dataclass(frozen=True)
class Column:
    name: str                       # the table header and the `--sort` key
    key: str                        # the row field it reads (and the `--json` key)
    natural: str                    # NUMBER or TEXT
    text: Callable[[Any], str]      # the cell in the text table
    width: int = 0                  # minimum cell width

    @property
    def align(self) -> str:
        return "<" if self.natural == TEXT else ">"


@dataclass(frozen=True)
class Scope:
    """Everything a command line chose, read once: the same value drives the query and the stderr lines,
    so what is printed cannot drift from what was counted."""
    period: Period | None           # None: the noun counts all time
    preset: str
    kinds: tuple[str, ...] | None   # None: the noun has no kinds
    all_kinds: tuple[str, ...]
    sort: str
    order: str
    roots: tuple[str, ...]          # names of the Data roots counted

    def header_lines(self) -> list[str]:
        lines = ["Period: all time" if self.period is None
                 else f"Period: {self.period.start} to {self.period.end} ({self.preset})"]
        if self.kinds is not None:
            lines.append("Kinds: " + ("all" if set(self.kinds) == set(self.all_kinds) else ",".join(self.kinds)))
        lines.append(f"Sort: {self.sort} {self.order}")
        lines.append("Data roots: " + ", ".join(self.roots))  # even with one root
        return lines


class Report(Protocol):
    noun: str
    kinds: tuple[str, ...]          # () when the noun has none
    columns: tuple[Column, ...]
    default_sort: str

    def rows(self, svc, scope: Scope) -> list: ...


def _date(d: date | None) -> str | None:
    return d.isoformat() if d else None


class SpotlightsReport:
    noun = "spotlight"
    kinds = ()
    all_time = True                 # Spotlight totals are lifetime: no Period
    default_sort = "total"
    columns = (
        Column("id", "id", TEXT, lambda r: r.id),
        Column("name", "name", TEXT, lambda r: r.name),
        Column("key", "key", TEXT, lambda r: r.key or "—"),
        Column("kind", "kind", TEXT, lambda r: r.kind, 6),
        Column("locked", "locked", NUMBER, lambda r: "locked" if r.locked else "", 6),
        Column("total", "total", NUMBER, lambda r: f"${r.total:.2f}", 10),
        Column("sessions", "sessions", NUMBER, lambda r: str(r.sessions)),
        Column("includes", "includes", NUMBER, lambda r: str(r.includes)),
    )

    def rows(self, svc, scope: Scope) -> list:
        return svc.spotlights()

    @staticmethod
    def row_json(s) -> dict:
        return {"id": s.id, "name": s.name, "key": s.key, "kind": s.kind, "locked": s.locked,
                "total": round(s.total, 4), "requests": s.requests, "sessions": s.sessions,
                "includes": s.includes, "first_activity": _date(s.first_activity),
                "last_activity": _date(s.last_activity)}


class ExtensionsReport:
    noun = "extensions"
    kinds = EXTENSION_KINDS
    default_sort = "cost"
    columns = (
        Column("kind", "kind", TEXT, lambda r: r.kind, 5),
        Column("name", "name", TEXT, lambda r: r.name),
        # an MCP result cost is an Estimated figure: shown with a leading ~
        Column("cost", "cost", NUMBER, lambda r: f"{'~' if r.kind == 'mcp' else ''}${r.cost:.2f}", 10),
        Column("requests", "requests", NUMBER, lambda r: str(r.requests)),
        Column("share", "share", NUMBER, lambda r: f"{r.share:.1%}", 6),
        Column("invocations", "invocations", NUMBER, lambda r: str(r.invocations)),
        Column("avg/invocation", "avg_per_invocation", NUMBER,
               lambda r: "—" if r.avg_per_invocation is None
               else f"{'~' if r.kind == 'mcp' else ''}${r.avg_per_invocation:.2f}"),
    )

    def rows(self, svc, scope: Scope) -> list:
        return svc.top_extensions(scope.period, scope.kinds, None)


def sort_keys(report: Report) -> list[str]:
    return [c.name for c in report.columns]


def sort_rows(report: Report, rows: list, sort: str, order: str) -> list:
    """Sort by a column; a missing value (None) goes last in either order. Stable, so ties keep query order."""
    col = next(c for c in report.columns if c.name == sort)
    present = [r for r in rows if getattr(r, col.key) is not None]
    missing = [r for r in rows if getattr(r, col.key) is None]
    return sorted(present, key=lambda r: getattr(r, col.key), reverse=order == "desc") + missing


def format_table(report: Report, rows: Sequence) -> str:
    cells = [[c.text(r) for c in report.columns] for r in rows]
    widths = [max([c.width, len(c.name)] + [len(row[i]) for row in cells])
              for i, c in enumerate(report.columns)]
    fmt = lambda values: "  ".join(f"{v:{c.align}{w}}" for v, c, w in zip(values, report.columns, widths)).rstrip()
    return "\n".join([fmt([c.name for c in report.columns])] + [fmt(row) for row in cells])


def run_list(report: Report, *, open_service: Callable[[], Any], today: Callable[[Any], date], preset: str,
             kinds: tuple[str, ...] | None, sort: str | None, order: str | None, top: int | None,
             as_json: bool, selected: Sequence[DataRootInfo], out, err) -> int:
    """`<noun> list`. An unknown sort key exits 2 before anything is read."""
    sort = sort or report.default_sort
    if sort not in sort_keys(report):
        print(f"claude-cost: unknown sort key {sort!r}; choose from {', '.join(sort_keys(report))}", file=err)
        return 2
    col = next(c for c in report.columns if c.name == sort)
    svc = open_service()
    period = None if getattr(report, "all_time", False) else resolve_periods(preset, today(svc))[0]
    scope = Scope(period, preset, kinds if report.kinds else None, report.kinds, sort,
                  order or col.natural, tuple(r.name for r in selected))
    for line in scope.header_lines():
        print(line, file=err)
    rows = sort_rows(report, report.rows(svc, scope), scope.sort, scope.order)
    if top:
        rows = rows[:top]
    if as_json:
        print(json.dumps([getattr(report, "row_json", dataclasses.asdict)(r) for r in rows], indent=2), file=out)
    else:
        print(format_table(report, rows), file=out)
    return 0
