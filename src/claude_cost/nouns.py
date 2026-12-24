"""The noun runner: one place for what every reporting noun's `list` and `show` share (sorting, `--top`,
the filter lines on stderr, the text table, `--json` and `show --by`). A noun subclasses `Report`; the
runner does the rest (ADR-0017). Used by `session`, `project`, `extensions`, `startup`, `drains`,
`prices` and `spotlight`. Also the lookups of a Session and a Project by what the user typed."""
from __future__ import annotations

import contextlib
import dataclasses
import difflib
import json
import math
import os
import re
import shlex
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import explore, localtime, pricing
from .progress import quiet
from .projects import in_worktree_folder, project_key, short_names
from .localtime import ALL_TIME
from .query import CUSTOM_MODE, DEFAULT_PERIOD_MODE, EXTENSION_KINDS, PERIOD_MODES, Period, resolve_periods
from .findings import all_findings
from .findings.core import DRAIN, OPPORTUNITY, format_avoidable
from .roots import DataRootInfo
from .session_filters import Project, SessionFilters
from .startup import DEFAULT_TOP as STARTUP_TOP
from .startup import KINDS as STARTUP_KINDS
from .startup import ItemRow, PluginRow

NUMBER, TEXT = "desc", "asc"  # a column's natural order: numbers high to low, text A to Z
DETECTOR_ORDER = "detector order"  # a `default_sort` that is no column: the order `rows` returns
DIRECTIONS = ("asc", "desc")
MAX_SORT_KEYS = 3
NONE_BREAKDOWNS = ("branch",)  # the `--by` values that can have a `(none)` row
ALL_PERIOD = "all"  # `--period all`: every Request
PERIOD_CHOICES = (*PERIOD_MODES, ALL_PERIOD)  # what `--period` takes; the dashboard offers no "all"


@dataclass(frozen=True)
class ValueType:
    """What the numbers of a column are: the value filter flags, their parsing and their unit on
    stderr all follow from it."""
    pattern: str                    # what a limit may look like
    accepts: str                    # the accepted form, for the error
    hint: str                       # the accepted form, for `--help`
    echo: Callable[[Decimal], str]  # a limit with its unit, never rounded
    scale: int = 1                  # what the row holds is the typed number divided by this
    suffixes: tuple[tuple[str, int], ...] = ()  # (a last letter, what it multiplies by)

    def number(self, text: str) -> Decimal:
        """A limit that matched `pattern`, as a number."""
        times = dict(self.suffixes).get(text[-1:])
        return Decimal(text) if times is None else Decimal(text[:-1]) * times


_NUMBER = r"[0-9]+(\.[0-9]*)?|\.[0-9]+"
MONEY = ValueType(_NUMBER, "a dollar amount as a plain number, such as 5 or 0.50", "dollars, 5 or 0.50",
                  lambda n: f"${n:.2f}" if n.as_tuple().exponent >= -2 else f"${n:f}")
COUNT = ValueType(r"[0-9]+", "a whole number, such as 9", "9", lambda n: f"{n:f}")
SHARE = ValueType(_NUMBER, "a percentage as a plain number, such as 5 for 5%",
                  "a percentage, 5 for 5% (--json prints 0.05)", lambda n: f"{n:f}%", scale=100)
TOKENS = ValueType(rf"[0-9]+|({_NUMBER})[kM]", "a whole number, or a number with k or M, such as 1500, 1.5k or 1M",
                   "1500, 1.5k or 1M", lambda n: f"{n.normalize():f}", suffixes=(("k", 1_000), ("M", 1_000_000)))


@dataclass(frozen=True)
class Column:
    name: str                       # the table header
    key: str                        # the row field it reads (and the `--json` key)
    natural: str                    # NUMBER or TEXT
    text: Callable[[Any], str]      # the cell in the text table
    width: int = 0                  # minimum cell width
    left: bool = False              # left-align a column whose natural order is NUMBER
    sort_field: str = ""            # the row field sorted on, when that is not `key`
    old_sort_key: str | None = None  # a deprecated `--sort` key, accepted with a notice
    value_type: ValueType | None = None  # set: `list` takes value filters on this column
    can_be_unknown: bool = False    # some rows have None here: the column gets `--include-unknown-{field}`
    compared_as: str = ""           # what of the value is compared, when not all of it: the echo says it
    named_first: bool = False       # named before the other columns that can be unknown
    only_with: str = ""             # the flag without which the command lacks this column
    help_note: str = ""             # said after the accepted form of its type, in `--help`

    @property
    def sort_key(self) -> str:
        """The `--sort` key `--help` and errors list: the header if it is shell-safe, else the JSON key
        (`last loaded` is `last_loaded`). The header and the JSON key are accepted too."""
        return self.name if re.fullmatch(r"[\w-]+", self.name) else self.key

    @property
    def field(self) -> str:
        """The column's name in its value filter flags: `--min-{field}`."""
        return self.sort_key.replace("_", "-")

    def value(self, r) -> Any:
        """What `--sort` and the value filters read from a row."""
        return getattr(r, self.sort_field or self.key)

    @property
    def include_unknown_flag(self) -> str:
        return f"--include-unknown-{self.field}"

    @property
    def align(self) -> str:
        return "<" if self.natural == TEXT or self.left else ">"


def roots_line(names: Sequence[str]) -> str:
    """The last filter line of every echo, even with one Data root."""
    return "Data roots: " + ", ".join(names)


def last_ingest_line(svc) -> str:
    """The echo line after `Data roots`: when the store was last read, in the configured timezone."""
    return f"Last ingest: {svc.local_time(svc.last_ingest_epoch()):%Y-%m-%d %H:%M}"


@dataclass(frozen=True)
class SortKey:
    key: str                        # as `--help` lists it, or DETECTOR_ORDER
    direction: str | None           # "asc" or "desc"; None only for DETECTOR_ORDER


@dataclass(frozen=True)
class ValueFilter:
    """The limits one column's `--min-` and `--max-` flags gave, as typed; None for a flag not given."""
    column: Column
    low: Decimal | None
    high: Decimal | None
    include_unknown: bool = False   # rows with no value in the column pass

    def passes(self, r) -> bool:
        value, scale = self.column.value(r), self.column.value_type.scale
        if value is None:
            return self.include_unknown
        at = lambda limit: float(limit / scale)
        # a summed figure can miss a typed limit by a float's error (three $0.10 are 0.30000000000000004)
        return ((self.low is None or value >= at(self.low) or math.isclose(value, at(self.low)))
                and (self.high is None or value <= at(self.high) or math.isclose(value, at(self.high))))

    def __str__(self) -> str:
        limits = (("min", self.low), ("max", self.high))
        return " ".join([self.column.sort_key]
                        + [f"{word} {self.column.value_type.echo(n)}" for word, n in limits if n is not None]
                        + ([f"({self.column.compared_as})"] if self.column.compared_as else [])
                        + (["(unknown included)"] if self.include_unknown else []))


def unknown_columns(columns: Sequence[Column]) -> list[Column]:
    """Those that can be unknown, in the order messages and `--help` name them."""
    return sorted((c for c in columns if c.can_be_unknown), key=lambda c: not c.named_first)


def unknown_note(filters: Sequence[ValueFilter], rows: Sequence) -> str | None:
    """The stderr line for the rows that pass every filter on their known values and are left out
    only for unknown ones: how many, and every flag that would list them."""
    left_out = [failed for r in rows
                if (failed := [f.column for f in filters if not f.passes(r)])
                and all(c.value(r) is None for c in failed)]
    if not left_out:
        return None
    columns = unknown_columns([f.column for f in filters if any(f.column in failed for failed in left_out)])
    one = len(left_out) == 1
    flags = " and ".join(c.include_unknown_flag for c in columns)
    add = f"both {flags}" if len(columns) == 2 else f"{flags} to include {'it' if one else 'them'}"
    return (f"Not shown: {len(left_out)} {'row' if one else 'rows'} with unknown "
            f"{' and '.join(c.name for c in columns)} (add {add})")


@dataclass(frozen=True)
class FilterValues:
    """The Session filter values as the command line gave them; a field is None when its flag was not
    given. `open_scope` looks them up and turns them into `SessionFilters`."""
    sessions: Sequence[str] | None = None
    projects: Sequence[str] | None = None
    home: Path | None = field(default=None, compare=False)  # what `~` in a Project's path means
    started_since: str | None = None


@dataclass(frozen=True)
class Scope:
    """Everything a command line chose, read once: the same value drives the query and the stderr lines,
    so what is printed cannot drift from what was counted."""
    period: Period | None           # None: the noun has no Period option
    preset: str
    kinds: tuple[str, ...] | None   # None: the noun has no kinds
    all_kinds: tuple[str, ...]
    sorts: tuple[SortKey, ...]      # ranking first; () for `show`
    roots: tuple[str, ...]          # names of the Data roots counted; () prints no line (`prices` reads none)
    value_filters: tuple[ValueFilter, ...] | None = None  # None: the command takes none
    model: str | None = None        # "all" or an id; None: the noun has no model filter
    today: date | None = None
    dated: bool = True              # False: no Period line (`prices` has no Period at all)
    filters: SessionFilters = SessionFilters()
    accepts: tuple[str, ...] = ()   # the Session filters the command takes (`SessionFilters` fields)
    lifetime: tuple = ()            # with filters on, `activity()` as it is without them
    selection: Any = None           # for `judges_by_history`: a service narrowed by the filters

    @property
    def value_filters_json(self) -> list[dict]:
        """`--json`'s `value_filters`: each column's limits as numbers, and whether unknown values pass."""
        number = lambda n: None if n is None else int(n) if n == int(n) else float(n)
        return [{"key": f.column.sort_key, "min": number(f.low), "max": number(f.high),
                 "include_unknown": f.include_unknown} for f in self.value_filters or ()]

    @property
    def sort_json(self) -> list[dict]:
        """`--json`'s `sort`: every key in effect with its direction, ranking first."""
        return [dataclasses.asdict(s) for s in self.sorts]

    @property
    def bounds(self) -> tuple[date | None, date | None]:
        """(start, end) of the Period, each a day or an exact moment (`datetime`)."""
        p = self.period
        return p.since or p.start, p.until or p.end

    def header_lines(self) -> list[str]:
        lines = [] if not self.dated else [
            f"Period: {self.period} ({self.preset})" if self.period not in (None, ALL_TIME) else "Period: all time"]
        lines += self.filters.lines(self.accepts)
        if self.kinds is not None:
            lines.append("Kinds: " + ("all" if set(self.kinds) == set(self.all_kinds) else ",".join(self.kinds)))
        if self.sorts:
            lines.append("Sort: " + ", ".join(f"{s.key} {s.direction}" if s.direction else s.key for s in self.sorts))
        if self.value_filters is not None:
            lines.append("Value filters: " + (", ".join(map(str, self.value_filters)) or "none"))
        if self.model is not None:
            lines.append(f"Model: {self.model}")
        if self.roots:
            lines.append(roots_line(self.roots))
        return lines


class Report:
    """What a noun supplies to the runner. Set the fields and implement `rows` and `ident`; every other
    hook has a default here, so a noun overrides only what differs."""
    noun: str
    plural: str                     # what its rows are, in notes; needed with value filters
    columns: tuple[Column, ...]
    default_sort: str
    kinds: tuple[str, ...] = ()     # () when the noun has none
    session_filters: tuple[str, ...] = ()  # the Session filters `list` and `show` take
    show_takes_filters = True       # False: `show` takes none of `session_filters`
    judges_by_history = False       # True: the service is not narrowed; `Scope.selection` is (drains)
    by: tuple[str, ...] = ()        # the Breakdowns `show --by` accepts
    split_has_tokens = False        # True: each `show --by` row has the item's estimated tokens
    default_top: int | None = None  # rows `list` cuts to without `--top` or `--all`
    all_time = False                # no Period options at all (Spotlight totals, prices)
    has_model = False               # the Scope carries a model and no Period line (prices)
    roots = True                    # False: the noun reads no Data root (prices)
    all_rows = False                # `show` prints every row of the item, not one block
    table_when_empty = True         # False: `list` prints no table when there are no rows
    heading: str | None = None      # printed above the `list` table

    def rows(self, svc, scope: Scope, progress) -> list:
        raise NotImplementedError

    def ident(self, r) -> tuple[str, str]:
        """The `(kind, name)` a `show` name resolves to; nouns without kinds use `("", name)`."""
        raise NotImplementedError

    def show_rows(self, svc, scope: Scope, item: str, progress) -> list:
        """The rows `show <item>` looks in: all of them, unless the noun can read one item alone."""
        return self.rows(svc, scope, progress)

    @staticmethod
    def row_json(r) -> dict:
        return dataclasses.asdict(r)

    def listed(self, rows: list) -> list:
        """`rows` without those the command leaves out whatever passes; `notes` says which."""
        return rows

    def to_json(self, svc, scope: Scope, all_rows: list, passing: Sequence, shown: Sequence) -> str:
        return json.dumps([self.row_json(r) for r in shown], indent=2)

    def item_json(self, svc, r) -> dict:
        return dataclasses.asdict(r)

    def detail(self, svc, scope: Scope, r) -> list[str]:
        """Lines printed after `show`'s field block."""
        return []

    def find(self, svc, item: str, rows: list):
        """The row `show <item>` names, or a Miss."""
        found = resolve(item, list(dict.fromkeys(self.ident(r) for r in rows)), self.kinds)
        return found if isinstance(found, Miss) else next(r for r in rows if self.ident(r) == found)

    def kinds_named(self, svc, name: str) -> set[str]:
        """The kinds that may have an item `name` anywhere in the store: a cheap look that may name
        too many, never too few. For a noun with kinds."""
        raise NotImplementedError

    def empty_note(self, svc, scope: Scope, r) -> str | None:
        """For an item that is known but has nothing to show: why, for stderr."""
        return None

    def omitted_note(self, scope: Scope) -> str | None:
        """What `show` leaves out of the item under this Scope, for stderr, or None."""
        return None

    def emptied(self, r):
        """The row of a known item the filtered rows lack, from its row in the whole store. None
        for a noun that needs no look there."""
        return None

    def absence(self, svc, r) -> tuple[str, str, float]:
        """For `emptied`'s note, from an item's row in the whole store: ("not ...", "last ...",
        epoch)."""
        raise NotImplementedError

    def split(self, svc, scope: Scope, r, by: str, progress):
        """The rows of `show --by` for one item."""
        return svc.item_breakdown(scope.period, self.ident(r), by, progress, self.noun)

    def detail_note(self, row) -> str | None:
        """The stderr line that explains the figures of `detail`, if they need one."""
        return None

    def notes(self, scope: Scope, all_rows: list, passing: Sequence, shown: Sequence) -> list[str]:
        """Lines for stderr before the table. `passing` are the rows of `all_rows` that pass the
        value filters, `shown` those of them that `--top` leaves."""
        return []

    def cut_note(self, scope: Scope, passing: Sequence, shown: Sequence) -> list[str]:
        """The line that says `--top` left rows out, for `notes`."""
        if len(shown) == len(passing):
            return []
        that = " that pass the value filters" if scope.value_filters else ""
        return [f"claude-cost: showing {len(shown)} of {len(passing)} {self.plural}{that}; "
                "use --top N for more or --all for every one"]

    def closing_notes(self, scope: Scope, all_rows: list, shown: Sequence) -> list[str]:
        """Lines for stderr after the table."""
        return []

    def footer(self, svc, scope: Scope) -> list[str]:
        """Lines for stdout after the table."""
        return []

    def miss_note(self, svc, item: str) -> str | None:
        """A better message than "no item named" for a name that did not resolve, or None."""
        return None


def _date(d: date | None) -> str | None:
    return d.isoformat() if d else None


class SpotlightsReport(Report):
    noun = "spotlight"
    plural = "Spotlights"
    all_time = True                 # Spotlight totals are lifetime: no Period
    default_sort = "total"
    columns = (
        Column("id", "id", TEXT, lambda r: r.id),
        Column("name", "name", TEXT, lambda r: r.name),
        Column("key", "key", TEXT, lambda r: r.key or "—"),
        Column("kind", "kind", TEXT, lambda r: r.kind, 6),
        Column("locked", "locked", NUMBER, lambda r: "locked" if r.locked else "", 6),
        Column("total", "total", NUMBER, lambda r: f"${r.total:.2f}", 10, value_type=MONEY),
        Column("sessions", "sessions", NUMBER, lambda r: str(r.sessions), value_type=COUNT),
        Column("includes", "includes", NUMBER, lambda r: str(r.includes), value_type=COUNT),
    )

    def rows(self, svc, scope: Scope, progress) -> list:
        return svc.spotlights()

    @staticmethod
    def row_json(s) -> dict:
        return {"id": s.id, "name": s.name, "key": s.key, "kind": s.kind, "locked": s.locked,
                "total": round(s.total, 4), "requests": s.requests, "sessions": s.sessions,
                "includes": s.includes, "first_activity": _date(s.first_activity),
                "last_activity": _date(s.last_activity)}


class ExtensionsReport(Report):
    noun = "extensions"
    plural = "Extensions"
    kinds = EXTENSION_KINDS
    session_filters = ("sessions", "projects", "started_since")
    default_sort = "cost"
    by = tuple(explore.ITEM_BREAKDOWNS)  # the Breakdowns `show --by` accepts
    columns = (
        Column("kind", "kind", TEXT, lambda r: r.kind, 5),
        Column("name", "name", TEXT, lambda r: r.name),
        # an MCP result cost is an Estimated figure: shown with a leading ~
        Column("cost", "cost", NUMBER, lambda r: f"{'~' if r.kind == 'mcp' else ''}${r.cost:.2f}", 10,
               value_type=MONEY),
        Column("requests", "requests", NUMBER, lambda r: str(r.requests), value_type=COUNT),
        Column("share", "share", NUMBER, lambda r: f"{r.share:.1%}", 6, value_type=SHARE),
        Column("invocations", "invocations", NUMBER, lambda r: str(r.invocations), value_type=COUNT),
        Column("avg/invocation", "avg_per_invocation", NUMBER,
               lambda r: "—" if r.avg_per_invocation is None
               else f"{'~' if r.kind == 'mcp' else ''}${r.avg_per_invocation:.2f}",
               value_type=MONEY, can_be_unknown=True),
    )

    def rows(self, svc, scope: Scope, progress) -> list:
        return svc.top_extensions(scope.period, scope.kinds, None, progress)

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return r.kind, r.name

    @staticmethod
    def emptied(r):
        return dataclasses.replace(r, cost=0.0, requests=0, share=0.0, invocations=0, avg_per_invocation=None)

    def kinds_named(self, svc, name: str) -> set[str]:
        return svc.extension_kinds_named(name)

    def absence(self, svc, r) -> tuple[str, str, float]:
        return "not used", "last used", svc.extension_last_used(r.kind, r.name)


@dataclass
class DrainLine:
    """One finding as a `drains list` row: its figures, with requests and sessions counted."""
    id: str
    kind: str
    title: str
    attributed: float
    avoidable: float | None         # the lower bound: what `--sort avoidable` ranks by (ADR-0006)
    avoidable_high: float | None
    estimated: bool
    requests: int
    sessions: int
    finding: Any = dataclasses.field(repr=False, default=None)


def drain_json(f) -> dict:
    """A finding as JSON: avoidable stays a low-high range, never totalled."""
    return {"id": f.id, "kind": f.kind, "title": f.title, "attributed": f.attributed,
            "avoidable_low": f.avoidable,
            "avoidable_high": None if f.avoidable is None else
            (f.avoidable if f.avoidable_high is None else f.avoidable_high),
            "estimated": f.estimated, "requests": len(f.requests), "sessions": len(f.sessions),
            "formula": f.formula, "detail": f.detail}


def finding_detail(f) -> list[str]:
    """A finding's formula, detail and table rows, as `drains show` prints them."""
    lines = [f.formula + (f" [{f.detail}]" if f.detail else "")] if f.formula else []
    if f.table:  # one line per row; a collapsible cell shows its summary
        lines += ["  ".join(c if isinstance(c, str) else c.summary for c in row) for row in f.table.rows]
    return lines


class DrainsReport(Report):
    noun = "drains"
    plural = "Drains and Opportunities"
    session_filters = ("sessions", "projects", "started_since")
    judges_by_history = True        # learned figures and Unused startup item verdicts stay unfiltered
    by = tuple(explore.ITEM_BREAKDOWNS)  # the Breakdowns `show --by` accepts
    default_sort = DETECTOR_ORDER   # Drains before Opportunities, as `rows` returns them
    columns = (
        Column("id", "id", TEXT, lambda r: r.id),
        Column("kind", "kind", TEXT, lambda r: r.kind, 11),
        Column("title", "title", TEXT, lambda r: r.title),
        Column("attributed", "attributed", NUMBER, lambda r: f"${r.attributed:.2f}", 10, value_type=MONEY),
        Column("avoidable", "avoidable", NUMBER,
               lambda r: "n/a" if r.avoidable is None else format_avoidable(r.avoidable, r.avoidable_high, r.estimated),
               9, value_type=MONEY, can_be_unknown=True, compared_as="lower bound"),
        Column("requests", "requests", NUMBER, lambda r: str(r.requests), value_type=COUNT),
        Column("sessions", "sessions", NUMBER, lambda r: str(r.sessions), value_type=COUNT),
    )

    def rows(self, svc, scope: Scope, progress, only: tuple[str, ...] | None = None) -> list[DrainLine]:
        """The findings covering a counted Request (`known`: all); all of them in all time without
        Session filters."""
        since, until = scope.bounds
        found = svc.findings(since, until, progress=progress, within=scope.selection, only=only)
        rows = [DrainLine(f.id, f.kind, f.title, f.attributed, f.avoidable, f.avoidable_high, f.estimated,
                          len(f.requests), len(f.sessions), f)
                for kind in (DRAIN, OPPORTUNITY) for f in found if f.kind == kind]
        if scope.selection is None and scope.period == ALL_TIME:
            return rows
        listed = Listed(r for r in rows if r.requests)
        listed.known = rows
        return listed

    def show_rows(self, svc, scope: Scope, item: str, progress) -> list[DrainLine]:
        return self.rows(svc, scope, progress, only=(item,))  # no other detector runs

    def find(self, svc, item: str, rows: list):
        found = resolve(item, [("", d.id) for d in all_findings()], ())  # every id, run or not
        return found if isinstance(found, Miss) else next(r for r in getattr(rows, "known", rows) if r.id == item)

    def notes(self, scope: Scope, all_rows: list, passing: Sequence, shown: Sequence) -> list[str]:
        if all_rows:
            return []
        under = " under the Session filters" if scope.filters.narrows else ""
        return [f"claude-cost: no Drains or Opportunities cover a Request {_counted_when(scope.period)}{under}"]

    def omitted_note(self, scope: Scope) -> str | None:
        if not scope.filters.narrows:
            return None
        return ("claude-cost: the detail line and table cover every Request, so they are left out "
                "with Session filters")

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return "", r.id

    @staticmethod
    def row_json(r) -> dict:
        return {k: v for k, v in drain_json(r.finding).items() if k not in ("formula", "detail")}

    @staticmethod
    def item_json(svc, r) -> dict:
        return drain_json(r.finding)

    def detail(self, svc, scope: Scope, r) -> list[str]:
        return finding_detail(r.finding)

    def empty_note(self, svc, scope: Scope, r) -> str | None:
        """Every finding can be shown whatever it covers, so one with no Requests is empty only when
        it has some in all time."""
        if r.requests or (scope.period == ALL_TIME and not scope.filters.narrows):
            return None
        ever = svc.finding(r.id).requests
        if not ever:
            return None
        return nothing_note(svc, scope, r.id, "has no Requests", "last active", max(c.ts for c in ever))

    @staticmethod
    def split(svc, scope: Scope, r, by: str, progress):
        return svc.finding_breakdown(r.finding, by, progress)


class PricesReport(Report):
    """The price table: one row per model and effective date. `show` takes a model id and prints all its rows."""
    noun = "prices"
    all_time = True
    dated = False
    has_model = True
    all_rows = True                 # `show` prints every row of the item, not one block
    roots = False                   # prices read no Data root
    default_sort = "model"
    columns = (
        Column("model", "model", TEXT, lambda r: r.model, 22),
        Column("from", "effective_from", TEXT, lambda r: r.effective_from.isoformat(), 10),
        Column("input", "input", NUMBER, lambda r: f"{r.input:.4g}"),
        Column("output", "output", NUMBER, lambda r: f"{r.output:.4g}"),
        Column("write5m", "cache_write_5m", NUMBER, lambda r: f"{r.cache_write_5m:.4g}"),
        Column("write1h", "cache_write_1h", NUMBER, lambda r: f"{r.cache_write_1h:.4g}"),
        Column("read", "cache_read", NUMBER, lambda r: f"{r.cache_read:.4g}"),
        Column("note", "tier_note", TEXT,
               lambda r: " ".join(x for x in (r.tier_note, "(config)" if r.source == "config" else "") if x)),
    )
    heading = "Prices in effect ($ per million tokens)"

    def rows(self, svc, scope: Scope, progress) -> list:
        return svc.price_table()

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return "", r.model

    @staticmethod
    def row_json(r) -> dict:
        return {**dataclasses.asdict(r), "effective_from": r.effective_from.isoformat()}

    def to_json(self, svc, scope: Scope, all_rows: list, passing: Sequence, shown: Sequence) -> str:
        return json.dumps({"prices": [self.row_json(r) for r in shown], "unpriced": svc.unpriced_models()}, indent=2)

    def footer(self, svc, scope: Scope) -> list[str]:
        unpriced = svc.unpriced_models()
        return [f"web search: ${pricing.web_search_fee(scope.today):g} per search (not tokens)",
                "Unpriced models found: " + (", ".join(unpriced) if unpriced else "none")]

    def miss_note(self, svc, item: str) -> str | None:
        if item in svc.unpriced_models():
            return (f"{item} appears in your transcripts but has no price, so its requests cost $0; "
                    f'add [prices."{item}"] with input and output to config.toml')
        return None


def fmt_recorded_tokens(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def fmt_tokens(n: int) -> str:
    """An estimated token figure."""
    return "~" + fmt_recorded_tokens(n)


def fmt_count(n: int | None) -> str:
    """A usage figure; a dash where use cannot be seen (never 0, which would read as unused)."""
    return "—" if n is None else str(n)


@dataclass
class StartupLine(ItemRow):
    day: str = ""                   # `last_loaded` as a date in the configured timezone


class StartupRows(list):
    """The rows of `startup list`, with the ledger they came from (its totals and Unaccounted tokens)."""
    ledger: Any


def startup_item_json(r: ItemRow, day: Callable[[float], str]) -> dict:
    part = lambda p: {"name": p.name, "est_tokens": p.tokens, "est_cost": p.cost}
    tool = lambda p: {**part(p), "uses": p.uses,
                      "last_used": None if p.last_used is None else day(p.last_used)}
    # `loaded` and `used` are deprecated (#294), gone in the next major: use `sessions_loaded`, `sessions_used`
    return {"kind": r.kind, "name": r.name, "est_tokens": r.tokens, "est_tokens_min": r.tokens_min,
            "est_tokens_max": r.tokens_max, "est_cost": r.cost, "est_main_cost": r.main_cost,
            "est_subagent_cost": r.subagent_cost, "loaded": r.loaded, "used": r.used,
            "sessions_loaded": r.loaded, "sessions_used": r.used,
            "uses": r.uses, "last_loaded": day(r.last_loaded),
            **({"instructions": part(r.instructions) if r.instructions else None,
                "tools": [tool(t) for t in r.tools]} if r.kind == "mcp" else {}),
            **({"parts": [part(p) for p in r.parts]} if r.kind == "reminders" else {})}


def startup_json(report, total: int, rows: Sequence[ItemRow], period: Period, day: Callable[[float], str],
                 **filters) -> str:
    """The `startup` JSON document; `filters` go next to `period`."""
    return json.dumps({
        "period": {"start": period.first, "end": period.last},
        **filters,
        "totals": {"est_cost": report.total_cost, "est_main_cost": report.main_cost,
                   "est_subagent_cost": report.subagent_cost},
        "est_unaccounted_tokens": report.unaccounted_median,
        "items_total": total,
        "items": [startup_item_json(r, day) for r in rows]}, indent=2)


class StartupReport(Report):
    noun = "startup"
    kinds = STARTUP_KINDS
    session_filters = ("sessions", "projects", "started_since")
    default_sort = "cost"
    default_top = STARTUP_TOP
    table_when_empty = False        # an empty Period prints the note on stderr, not a bare header
    by = tuple(explore.ITEM_BREAKDOWNS)  # Session included: a split loads its Requests once
    split_has_tokens = True
    plural = "startup items"
    columns = (
        Column("kind", "kind", TEXT, lambda r: r.kind, 12),
        Column("name", "name", TEXT, lambda r: r.name),
        Column("tokens", "tokens", NUMBER, lambda r: fmt_tokens(r.tokens), 7, value_type=TOKENS),
        Column("cost", "cost", NUMBER, lambda r: f"~${r.cost:.2f}", 8, value_type=MONEY),
        Column("main cost", "main_cost", NUMBER, lambda r: f"~${r.main_cost:.2f}", 8, old_sort_key="main",
               value_type=MONEY),
        Column("subagent cost", "subagent_cost", NUMBER, lambda r: f"~${r.subagent_cost:.2f}", 8,
               old_sort_key="subagent", value_type=MONEY),
        Column("sessions loaded", "sessions_loaded", NUMBER, lambda r: str(r.loaded), 6,
               sort_field="loaded", old_sort_key="loaded", value_type=COUNT),
        Column("sessions used", "sessions_used", NUMBER, lambda r: fmt_count(r.used), 4,
               sort_field="used", old_sort_key="used", value_type=COUNT, can_be_unknown=True,
               help_note="never used: --max-sessions-used 0"),
        Column("uses", "uses", NUMBER, lambda r: fmt_count(r.uses), 5, value_type=COUNT, can_be_unknown=True,
               named_first=True),
        Column("last loaded", "last_loaded", NUMBER, lambda r: r.day, left=True,
               sort_field="day"),   # not the epoch: rows showing one day tie
    )

    def rows(self, svc, scope: Scope, progress) -> StartupRows:
        ledger = svc.startup(scope.period, scope.kinds, progress)
        rows = StartupRows(
            StartupLine(**{f.name: getattr(r, f.name) for f in dataclasses.fields(ItemRow)},
                        day=svc.local_time(r.last_loaded).date().isoformat()) for r in ledger.rows)
        rows.ledger = ledger
        return rows

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return r.kind, r.name

    @staticmethod
    def item_json(svc, r) -> dict:
        return startup_item_json(r, lambda epoch: svc.local_time(epoch).date().isoformat())

    @staticmethod
    def emptied(r):
        seen = lambda count: None if count is None else 0  # None: use cannot be seen
        return dataclasses.replace(r, tokens=0, tokens_min=0, tokens_max=0, cost=0.0, main_cost=0.0,
                                   subagent_cost=0.0, tools=(), instructions=None, parts=(), loaded=0,
                                   used=seen(r.used), uses=seen(r.uses))

    def kinds_named(self, svc, name: str) -> set[str]:
        return svc.startup_kinds_named(name)

    @staticmethod
    def absence(svc, r) -> tuple[str, str, float]:
        return "not loaded", "last loaded", r.last_loaded

    def detail(self, svc, scope: Scope, r) -> list[str]:
        """An MCP server's parts (its instructions, then each tool) or the reminders' (each type)."""
        if r.kind == "reminders":
            return ["", format_table(PART_COLUMNS, r.parts)] if r.parts else []
        if r.kind != "mcp":
            return []
        parts = ([r.instructions] if r.instructions else []) + list(r.tools)
        last_used = lambda p: "—" if p.last_used is None else svc.local_time(p.last_used).date().isoformat()
        columns = (*PART_COLUMNS, Column("uses", "uses", NUMBER, lambda p: fmt_count(p.uses), 5),
                   Column("last used", "last_used", NUMBER, last_used, left=True))
        return ["", format_table(columns, parts)]

    def detail_note(self, r) -> str | None:
        if sum(p.tokens for p in r.parts) == r.tokens:  # only the reminders have parts
            return None
        return ("claude-cost: the parts' costs add up to the item's; their tokens do not, as each is a median "
                "over the starts that loaded it") if r.parts else None

    def to_json(self, svc, scope: Scope, all_rows: StartupRows, passing: Sequence, shown: Sequence) -> str:
        return startup_json(all_rows.ledger, len(passing), shown, scope.period,
                            lambda epoch: svc.local_time(epoch).date().isoformat(),
                            period_label=scope.preset, kinds=list(scope.kinds), sort=scope.sort_json,
                            value_filters=scope.value_filters_json,
                            data_roots=list(scope.roots), **scope.filters.json(scope.accepts))

    def notes(self, scope: Scope, all_rows: StartupRows, passing: Sequence, shown: Sequence) -> list[str]:
        if not all_rows:
            return [f"claude-cost: no startup items in {scope.period}"]
        return self.cut_note(scope, passing, shown)

    def closing_notes(self, scope: Scope, all_rows: StartupRows, shown: Sequence) -> list[str]:
        if not (shown or (scope.value_filters and all_rows)):  # filtered out: the figure still stands
            return []
        return [f"claude-cost: unaccounted tokens {fmt_tokens(all_rows.ledger.unaccounted_median)} per start"]


@dataclass
class PluginLine(PluginRow):
    day: str = ""                   # `last_loaded` as a date in the configured timezone


def plugin_json(r: PluginLine) -> dict:
    # `loaded` and `used` are deprecated (#294), gone in the next major: use `sessions_loaded`, `sessions_used`
    return {"plugin": r.plugin, "items": r.items, "est_tokens": r.tokens, "est_cost": r.cost,
            "est_main_cost": r.main_cost, "est_subagent_cost": r.subagent_cost, "loaded": r.loaded,
            "used": r.used, "sessions_loaded": r.loaded, "sessions_used": r.used,
            "uses": r.uses, "last_loaded": r.day}


class StartupPluginsReport(StartupReport):
    """`startup list --by plugin`: one row per Plugin, and `(none)` for the items of no Plugin."""
    plural = "Plugins"
    columns = (
        Column("plugin", "plugin", TEXT, lambda r: r.plugin),
        Column("items", "items", NUMBER, lambda r: str(r.items), 5, value_type=COUNT, only_with="--by plugin"),
        *(c for c in StartupReport.columns if c.key not in ("kind", "name")),
    )

    def __init__(self, include_none: bool = False):
        self.include_none = include_none
        self.hidden: list[str] = []  # the stderr lines about the row left out

    def rows(self, svc, scope: Scope, progress) -> StartupRows:
        ledger = svc.startup(scope.period, scope.kinds, progress, by="plugin")
        every = [PluginLine(**{**dataclasses.asdict(r), "plugin": r.plugin or explore.NONE},
                            day=svc.local_time(r.last_loaded).date().isoformat()) for r in ledger.rows]
        rows = StartupRows(every)
        rows.ledger = ledger
        return rows

    def listed(self, rows: list) -> list:
        # after the value filters, so a `(none)` row that fails them is not mentioned
        shown, self.hidden = hide_none(rows, self.include_none, value=lambda r: r.plugin,
                                       count=lambda r: r.items, unit="item", estimated=True)
        return shown

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return "", r.plugin

    def to_json(self, svc, scope: Scope, all_rows: StartupRows, passing: Sequence, shown: Sequence) -> str:
        ledger = all_rows.ledger  # its totals cover every item, a `(none)` row left out included
        return json.dumps({
            "period": {"start": scope.period.first, "end": scope.period.last}, "period_label": scope.preset,
            "kinds": list(scope.kinds), "sort": scope.sort_json, "value_filters": scope.value_filters_json,
            "data_roots": list(scope.roots),
            **scope.filters.json(scope.accepts),
            "totals": {"est_cost": ledger.total_cost, "est_main_cost": ledger.main_cost,
                       "est_subagent_cost": ledger.subagent_cost},
            "est_unaccounted_tokens": ledger.unaccounted_median,
            "plugins_total": len(passing), "plugins": [plugin_json(r) for r in shown]}, indent=2)

    def notes(self, scope: Scope, all_rows: StartupRows, passing: Sequence, shown: Sequence) -> list[str]:
        if not all_rows.ledger.rows:
            return [f"claude-cost: no startup items in {scope.period}"]
        hidden = self.hidden
        if hidden and not passing and len(all_rows) > 1:  # Plugins there are, but none of them passes
            hidden = [hidden[0], f"claude-cost: only the {explore.NONE} row passes the value filters; "
                                 "--include-none prints it"]
        return ["claude-cost: text a Plugin's hooks add at the start is not counted", *hidden,
                *self.cut_note(scope, passing, shown)]


@dataclass
class SessionLine:
    id: str
    name: str
    project: str                # where its first counted Request was filed, else its first ever
    started: datetime           # the first and last Request ever, not only in the Period
    last_activity: datetime
    cost: float
    requests: int
    share: float                # of the Period's total spend
    parent: str | None
    link: str | None            # "side" | "fork"
    main_peak_context: int | None = None  # the largest context of its own Requests in the Period


@dataclass
class ProjectLine:
    name: str
    path: str | None            # None when no working directory was recorded
    key: str                    # the folder name Claude Code encodes it as
    sessions: int               # Sessions with a Request in the Period
    last_activity: datetime
    cost: float
    requests: int
    share: float


class Listed(list):
    """The rows of a `list`: items with Requests in the Period. `known` also has those without."""
    known: Any


def _when(t: datetime) -> str:
    return f"{t:%Y-%m-%d %H:%M}"


class ActivityReport(Report):
    """What `session` and `project` share: rows built from `QueryService.activity`, found by lookup."""
    plural: str
    session_filters = ("projects", "started_since")
    show_takes_filters = False
    default_sort = "cost"
    default_top = 30

    def lines(self, svc, counted: dict, ever: dict, total: float) -> dict:
        """Item id -> row for every item of `ever` (item id -> its `Activity` rows without the Session
        filters, for the lifetime facts); `counted` holds those the figures count, under the filters."""
        raise NotImplementedError

    def group_of(self, activity) -> str:
        raise NotImplementedError

    def _grouped(self, activity) -> dict[str, list]:
        groups: dict[str, list] = {}
        for a in activity:
            groups.setdefault(self.group_of(a), []).append(a)
        return groups

    def rows(self, svc, scope: Scope, progress) -> Listed:
        progress(f"Ranking {self.plural}", None)
        activity = svc.activity(scope.period)
        counted = self._grouped(activity)
        ever = self._grouped(scope.lifetime) if scope.lifetime else counted
        known = self.lines(svc, counted, ever, sum(a.cost for a in activity))
        rows = Listed(sorted((r for r in known.values() if r.requests),
                             key=lambda r: (-r.cost, self.ident(r))))
        rows.known = known
        return rows

    @staticmethod
    def row_json(r) -> dict:
        return {k: v.isoformat(timespec="seconds") if isinstance(v, datetime) else v
                for k, v in dataclasses.asdict(r).items()}

    def item_json(self, svc, r) -> dict:
        return self.row_json(r)

    def notes(self, scope: Scope, all_rows: list, passing: Sequence, shown: Sequence) -> list[str]:
        if not all_rows:
            under = " under the Session filters" if scope.filters.narrows else ""
            return [f"claude-cost: no {self.plural} with Requests in {scope.period}{under}"]
        return self.cut_note(scope, passing, shown)

    def empty_note(self, svc, scope: Scope, r) -> str | None:
        if r.requests:
            return None
        return (f"no Requests in {scope.period}; "
                f"last active {_when(r.last_activity)}")


class SessionsReport(ActivityReport):
    noun = "session"
    plural = "Sessions"
    by = tuple(k for k in explore.ITEM_BREAKDOWNS if k != "session")
    columns = (
        Column("id", "id", TEXT, lambda r: r.id),
        Column("name", "name", TEXT, lambda r: r.name),
        Column("project", "project", TEXT, lambda r: r.project),
        Column("started", "started", NUMBER, lambda r: _when(r.started), left=True),
        Column("last activity", "last_activity", NUMBER, lambda r: _when(r.last_activity), left=True),
        Column("cost", "cost", NUMBER, lambda r: f"${r.cost:.2f}", 10, value_type=MONEY),
        Column("requests", "requests", NUMBER, lambda r: str(r.requests), value_type=COUNT),
        Column("share", "share", NUMBER, lambda r: f"{r.share:.1%}", 6, value_type=SHARE),
        Column("main peak context", "main_peak_context", NUMBER,
               lambda r: "—" if r.main_peak_context is None else fmt_recorded_tokens(r.main_peak_context),
               value_type=TOKENS, can_be_unknown=True),
    )

    def rows(self, svc, scope: Scope, progress) -> Listed:
        rows = super().rows(svc, scope, progress)
        peaks = svc.main_peak_contexts(scope.period)
        for r in rows.known.values():
            r.main_peak_context = peaks.get(r.id)
        return rows

    def group_of(self, activity) -> str:
        return activity.session_id

    def lines(self, svc, counted: dict, ever: dict, total: float) -> dict:
        labels, names = svc.session_labels(), svc.project_names()
        out = {}
        for sid, lifetime in ever.items():
            acts = counted.get(sid, [])
            inside = [a for a in acts if a.requests]
            project = (min(inside, key=lambda a: a.first_counted) if inside else lifetime[0]).project
            cost = sum(a.cost for a in acts)
            out[sid] = SessionLine(
                sid, labels.get(sid, sid), names.get(project, project),
                svc.local_time(lifetime[0].first), svc.local_time(max(a.last for a in lifetime)), cost,
                sum(a.requests for a in acts), cost / total if total else 0.0,
                *(svc.graph.link(sid) or (None, None)))
        return out

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return "", r.id

    def find(self, svc, item: str, rows: Listed):
        sid = find_session(svc, item)
        return sid if isinstance(sid, Miss) else rows.known[sid]


class ProjectsReport(ActivityReport):
    noun = "project"
    plural = "Projects"
    by = tuple(k for k in explore.ITEM_BREAKDOWNS if k != "project")
    columns = (
        Column("name", "name", TEXT, lambda r: r.name),
        Column("path", "path", TEXT, lambda r: r.path or "—"),
        Column("sessions", "sessions", NUMBER, lambda r: str(r.sessions), value_type=COUNT),
        Column("last activity", "last_activity", NUMBER, lambda r: _when(r.last_activity), left=True),
        Column("cost", "cost", NUMBER, lambda r: f"${r.cost:.2f}", 10, value_type=MONEY),
        Column("requests", "requests", NUMBER, lambda r: str(r.requests), value_type=COUNT),
        Column("share", "share", NUMBER, lambda r: f"{r.share:.1%}", 6, value_type=SHARE),
    )

    def __init__(self, home: Path):
        self.home = home

    def group_of(self, activity) -> str:
        return activity.project

    def lines(self, svc, counted: dict, ever: dict, total: float) -> dict:
        names, paths = svc.project_names(), svc.project_paths()
        out = {}
        for key, lifetime in ever.items():
            acts = counted.get(key, [])
            cost = sum(a.cost for a in acts)
            out[key] = ProjectLine(
                names.get(key, key), paths.get(key) or None, key, sum(1 for a in acts if a.requests),
                svc.local_time(max(a.last for a in lifetime)), cost, sum(a.requests for a in acts),
                cost / total if total else 0.0)
        return out

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return "", r.key

    def find(self, svc, item: str, rows: Listed):
        key = find_project(svc, item, self.home)
        return key if isinstance(key, Miss) else rows.known[key]


class PeriodError(ValueError):
    """A bad `--period`/`--since`/`--until` combination or value; the command exits 2."""


def parse_time_option(flag: str, text: str, today: date, tz: tzinfo | None, days_back: bool = False) -> date:
    """The value of a flag that takes a date or a date with a time (see `localtime.parse_time`)."""
    try:
        return localtime.parse_time(text, today, tz, days_back)
    except ValueError:
        forms = localtime.TIME_FORMS + (", or Nd (days back)" if days_back else "")
        raise PeriodError(f"{flag} must be {forms}, got {text!r}") from None


def parse_start(flag: str, text: str, now: datetime, tz: tzinfo | None) -> date:
    """The value of a flag that says where to start (`--since`): also `Nd`, and never in the future."""
    today = localtime.today(now, tz)
    start = parse_time_option(flag, text, today, tz, days_back=True)
    if isinstance(start, datetime):
        if start.timestamp() > now.timestamp():
            raise PeriodError(f"{flag} {start.isoformat()} is in the future")
    elif start > today:
        raise PeriodError(f"{flag} {start} is after today ({today})")
    return start


def check_period_options(noun: str, preset: str | None, since: str | None, until: str | None,
                         verb: str = "list") -> None:
    """The checks that need no data. `preset` is None when `--period` was not given."""
    example = f"claude-cost {noun} {verb} --since 2026-10-01 --until 2026-10-31"
    if preset is not None and (since is not None or until is not None):
        raise PeriodError(f"--period cannot be combined with --since or --until; "
                          f"use one or the other. Example: {example}")
    if until is not None and since is None:
        raise PeriodError(f"--until needs --since. Example: {example}")


def resolve_period_options(preset: str | None, since: str | None, until: str | None,
                           now: datetime, tz: tzinfo | None) -> tuple[Period, str]:
    """(Period, label) from the period options: a preset (default if None), or `--since` to `--until`
    (default the end of today), labelled "custom". A date counts its whole day; a time is an exact
    moment, left out at the end."""
    today = localtime.today(now, tz)
    if since is None and until is None:
        preset = preset or DEFAULT_PERIOD_MODE
        return (ALL_TIME if preset == ALL_PERIOD else resolve_periods(preset, today)[0]), preset
    start = parse_start("--since", since, now, tz)
    end = parse_time_option("--until", until, today, tz) if until is not None else today
    period = Period.of(start, end)
    if _ends_after(today, period, tz):
        raise PeriodError(f"--until {period.last} is after today ({today}); use a date up to today")
    if period.since is None and period.until is None:
        if period.end < period.start:
            raise PeriodError(f"custom period ends ({period.end}) before it starts ({period.start}); "
                              "--until must not be before --since")
    else:
        lo, hi = period.bounds(tz)
        if hi <= lo:
            raise PeriodError(f"custom period does not end after it starts: --until {period.last} "
                              f"must be after --since {period.first}")
    return period, CUSTOM_MODE


def _ends_after(today: date, period: Period, tz: tzinfo | None) -> bool:
    """True when the Period ends after `today`. An exact end may be the midnight that ends today,
    which is as far as `--until` today reaches."""
    if period.until is not None:
        return period.until.timestamp() > localtime.day_end(today, tz)
    return period.end > today


PART_COLUMNS = (
    Column("part", "name", TEXT, lambda p: p.name),
    Column("tokens", "tokens", NUMBER, lambda p: fmt_tokens(p.tokens), 7),
    Column("cost", "cost", NUMBER, lambda p: f"~${p.cost:.2f}", 8))


def sort_keys(report: Report) -> list[str]:
    return [c.sort_key for c in report.columns]


def find_column(report: Report, key: str) -> Column | None:
    """The column `--sort key` names: by header or JSON key (`avg/invocation`, `avg_per_invocation`),
    or by its deprecated key."""
    return next((c for c in report.columns if key in (c.name, c.key, c.sort_key, c.old_sort_key)), None)


class SortError(ValueError):
    """A bad `--sort` value; the command exits 2."""


def sort_flags(specs: Sequence[str]) -> str:
    return " ".join(f"--sort {shlex.quote(spec)}" for spec in specs)


def one_key_each(report: Report, specs: Sequence[str]) -> list[str]:
    """`specs` rewritten for an error to suggest: commas split, a bare asc or desc given to the key before
    it (dropped when there is none), each column once."""
    found: dict[str, str] = {}  # column key, or the unknown text, to its spec
    for spec in specs:
        parts: list[str] = []
        for part in filter(None, (p.strip() for p in spec.split(","))):
            if part not in DIRECTIONS:
                parts.append(part)
            elif parts and ":" not in parts[-1]:
                parts[-1] += f":{part}"
        for part in parts:
            name, colon, direction = part.partition(":")
            col = find_column(report, name)
            if col and name == col.old_sort_key:
                part = col.sort_key + colon + direction
            found.setdefault(col.key if col else part, part)
    return list(found.values())


def parse_sort(report: Report, specs: Sequence[str]) -> list[tuple[Column, str]]:
    """(column, direction) per `--sort KEY[:asc|:desc]`, ranking first; [] when there is none. Needs no data."""
    for spec in specs:
        if "," in spec:
            keys_meant = one_key_each(report, specs)
            limit = f", at most {MAX_SORT_KEYS} keys" if len(keys_meant) > MAX_SORT_KEYS else ""
            raise SortError(f"--sort takes one key, got {spec!r}; repeat the flag{limit}: "
                            f"{sort_flags(keys_meant[:MAX_SORT_KEYS]) or '--sort KEY'}")
    if len(specs) > MAX_SORT_KEYS:
        raise SortError(f"--sort takes at most {MAX_SORT_KEYS} keys, got {len(specs)}; drop the extra ones")
    keys: list[tuple[Column, str]] = []
    for spec in specs:
        name, colon, direction = spec.partition(":")
        col = find_column(report, name)
        if col is None:
            raise SortError(f"unknown sort key {name!r}; choose from {', '.join(sort_keys(report))}")
        if colon and direction not in DIRECTIONS:
            raise SortError(f"unknown sort direction {direction!r} in {spec!r}; choose from {', '.join(DIRECTIONS)}")
        if any(col == seen for seen, _ in keys):
            raise SortError(f"sort key {col.sort_key!r} is given twice; give each key once")
        keys.append((col, direction or col.natural))
    return keys


class ValueFilterError(ValueError):
    """A bad value filter; the command exits 2."""


def value_columns(report: Report) -> list[Column]:
    return [c for c in report.columns if c.value_type]


def parse_value_filters(report: Report, limits: Mapping[str, str]) -> tuple[ValueFilter, ...]:
    """The filters of `limits` (flag to the text typed), in column order. Needs no data."""
    def read(flag: str, kind: ValueType) -> Decimal | None:
        text = limits.get(flag)
        if text is None:
            return None
        if not re.fullmatch(kind.pattern, text):
            raise ValueFilterError(f"{flag} takes {kind.accepts}; got {text!r}")
        return kind.number(text)

    found = []
    for col in value_columns(report):
        lower, upper = f"--min-{col.field}", f"--max-{col.field}"
        low, high = read(lower, col.value_type), read(upper, col.value_type)
        include_unknown = col.include_unknown_flag in limits
        if include_unknown and low is None and high is None:
            raise ValueFilterError(f"{col.include_unknown_flag} needs {lower} or {upper}; add one or drop it")
        if low is not None and high is not None and low > high:
            raise ValueFilterError(f"{lower} {limits[lower]} is above {upper} {limits[upper]}, so no row can pass; "
                                   "lower the minimum or raise the maximum")
        if low is not None or high is not None:
            found.append(ValueFilter(col, low, high, include_unknown))
    return tuple(found)


def sort_rows(rows: list, col: Column, order: str) -> list:
    """Sort by a column; a missing value (None or "") goes last in either order. Stable, so ties keep the order
    given: sorting by the last key first makes the first key rank first."""
    value = col.value
    present = [r for r in rows if value(r) not in (None, "")]
    missing = [r for r in rows if value(r) in (None, "")]
    return sorted(present, key=value, reverse=order == "desc") + missing


def one_line(text: str) -> str:
    """A text cell: any run of whitespace, line breaks included, as one space."""
    return " ".join(text.split())


def format_table(columns: Sequence[Column], rows: Sequence) -> str:
    cells = [[one_line(c.text(r)) for c in columns] for r in rows]
    widths = [max([c.width, len(c.name)] + [len(row[i]) for row in cells]) for i, c in enumerate(columns)]
    fmt = lambda values: "  ".join(f"{v:{c.align}{w}}" for v, c, w in zip(values, columns, widths)).rstrip()
    return "\n".join([fmt([c.name for c in columns])] + [fmt(row) for row in cells])


def open_scope(report: Report, progress, *, open_service: Callable[[Any], Any], now: Callable[[], datetime],
               preset: str | None, since: str | None, until: str | None, kinds: tuple[str, ...] | None,
               sorts: tuple[SortKey, ...], selected: Sequence[DataRootInfo], err,
               model: str = "all", verb: str = "list",
               value_filters: tuple[ValueFilter, ...] | None = None,
               values: FilterValues = FilterValues()) -> tuple[Any, Scope]:
    """The start `list` and `show` share: check the Period options, open the service, resolve the Period and
    the Session filters, and print the filter lines on stderr. With filters the service returned is narrowed
    by them: `open_service(progress, filters)`, after the values are looked up in the one without. Raises
    PeriodError before anything is read when an option is wrong, UnknownValue for a value naming nothing."""
    if not report.all_time:
        check_period_options(report.noun, preset, since, until, verb)
    svc = open_service(progress)
    if report.all_time:
        period, preset = None, preset or DEFAULT_PERIOD_MODE
    else:
        period, preset = resolve_period_options(preset, since, until, now(), svc.tz)
    filters, idle, lifetime, selection = SessionFilters(), [], (), None
    all_idle = False  # every value of one filter has a note of its own
    if values != FilterValues():  # looked up, and lifetime facts read, before anything is narrowed
        given = {}
        if values.started_since is not None:
            given["started_since"] = parse_start("--started-since", values.started_since, now(), svc.tz)
        progress("Looking up the Session filters", None)
        lifetime = tuple(svc.activity(period))
        when = _counted_when(period)
        if values.sessions:
            found = find_sessions(svc, values.sessions, lifetime)
            if isinstance(found, Miss):
                raise UnknownValue(found)
            given["sessions"] = found
            notes = idle_notes(svc, "Session", {s: s for s in found}, when, lifetime, given.get("started_since"))
            idle, all_idle = idle + notes, all_idle or len(notes) == len(found)
        if values.projects:
            keys = [find_project(svc, text, values.home, activity=lifetime) for text in values.projects]
            if miss := next((k for k in keys if isinstance(k, Miss)), None):
                raise UnknownValue(miss)
            names = svc.project_names()
            given["projects"] = tuple(sorted((Project(k, names.get(k, k)) for k in set(keys)),
                                             key=lambda p: p.name))
            notes = idle_notes(svc, "Project", dict(given["projects"]), when, lifetime, given.get("started_since"))
            idle, all_idle = idle + notes, all_idle or len(notes) == len(given["projects"])
        filters = SessionFilters(**given)
        if report.judges_by_history:
            selection = open_service(progress, filters)
        else:
            svc.close()
            svc = open_service(progress, filters)
        # the others word it themselves; an idle filter's own notes already explain an empty result
        if verb == "list" and not isinstance(report, ActivityReport) and not all_idle:
            idle += _nothing_together(svc, filters, when, lifetime)
        progress(None)  # before the lines below, which a bar would run into
    scope = Scope(period, preset, (kinds or report.kinds) or None, report.kinds, sorts,
                  tuple(r.name for r in selected) if report.roots else (),
                  filters=filters, lifetime=lifetime, selection=selection, value_filters=value_filters,
                  accepts=report.session_filters if verb == "list" or report.show_takes_filters else (),
                  **({"model": model, "today": svc.today(now()), "dated": False} if report.has_model else {}))
    for line in (*scope.header_lines(), last_ingest_line(svc), *idle):
        print(line, file=err)
    return svc, scope


def run_list(report: Report, *, open_service: Callable[[Any], Any], now: Callable[[], datetime],
             preset: str | None, kinds: tuple[str, ...] | None, sort: Sequence[str] | None,
             top: int | None, as_json: bool, selected: Sequence[DataRootInfo], out, err,
             show_all: bool = False,
             reporting: Callable[[], Any] = lambda: contextlib.nullcontext(quiet),
             since: str | None = None, until: str | None = None,
             filters: FilterValues = FilterValues(), limits: Mapping[str, str] | None = None) -> int:
    """`<noun> list`. A bad `--sort` or value filter exits 2 before anything is read. `limits` maps
    each value filter flag given to the text typed ("" for a flag that takes none)."""
    try:
        keys = parse_sort(report, sort or ())
        value_filters = parse_value_filters(report, limits or {}) if value_columns(report) else None
    except (SortError, ValueFilterError) as e:
        print(f"claude-cost: {e}", file=err)
        return 2
    for spec, (col, _) in zip(sort or (), keys):
        if (name := spec.partition(":")[0]) == col.old_sort_key:
            print(f"claude-cost: sort key {name!r} is deprecated; use {col.sort_key!r}", file=err)
    default = find_column(report, report.default_sort)  # None: the order `rows` returns
    if not keys and default:
        keys = [(default, default.natural)]
    sorts = tuple(SortKey(c.sort_key, o) for c, o in keys) or (SortKey(report.default_sort, None),)
    try:
        with reporting() as progress:
            svc, scope = open_scope(report, progress, open_service=open_service, now=now, preset=preset,
                                    since=since, until=until, kinds=kinds, sorts=sorts,
                                    selected=selected, err=err, values=filters, value_filters=value_filters)
            all_rows = report.rows(svc, scope, progress)
    except PeriodError as e:
        print(f"claude-cost: {e}", file=err)
        return 2
    except UnknownValue as e:
        print(f"claude-cost: {e}", file=err)
        return e.miss.exit_code
    # the one place rows are filtered: it chooses what is listed and changes no figure
    matching = [r for r in all_rows if all(f.passes(r) for f in value_filters)] if value_filters else all_rows
    listable = report.listed(all_rows)
    passing = report.listed(matching)  # second, so that the noun's note is about these
    rows = passing
    for col, direction in reversed(keys):
        rows = sort_rows(rows, col, direction)
    limit = None if show_all else top or report.default_top
    if limit:
        rows = rows[:limit]
    for line in report.notes(scope, all_rows, passing, rows):
        print(line, file=err)
    if value_filters and (note := unknown_note(value_filters, listable)):
        print(note, file=err)
    if all_rows and not matching:  # a row that passes and is left out has its own note
        print(f"claude-cost: none of the {len(listable) or len(all_rows)} {report.plural} {_counted_when(scope.period)} "
              "passes the value filters", file=err)
    if as_json:
        print(report.to_json(svc, scope, all_rows, passing, rows), file=out)
    elif rows or report.table_when_empty:
        if report.heading:
            print(report.heading, file=out)
        print(format_table(report.columns, rows), file=out)
        for line in report.footer(svc, scope):
            print(line, file=out)
    if not as_json:
        for line in report.closing_notes(scope, all_rows, rows):
            print(line, file=err)
    return 0


@dataclass(frozen=True)
class Miss:
    """A name that did not resolve to one item: what to exit with and what to tell the user."""
    exit_code: int
    message: str


def resolve(text: str, candidates: Sequence[tuple[str, str]], kinds: Sequence[str]) -> tuple[str, str] | Miss:
    """Find the one `(kind, name)` that `text` names. A `kind/` prefix counts only when it names a known kind
    (so `plugin:skill` and absolute paths stay bare names); a bare name matches exactly, case-sensitively.
    Several kinds sharing a name exit 2 with their `kind/name` forms; no match exits 1 with similar names.
    Nouns without kinds pass `kinds=()` and candidates `("", id)`."""
    kind, _, rest = text.partition("/")
    qualified = kind in kinds and bool(rest)
    wanted_kind, name = (kind, rest) if qualified else (None, text)
    shown = lambda c: f"{c[0]}/{c[1]}" if c[0] else c[1]
    pool = [c for c in candidates if wanted_kind in (None, c[0])]
    hits = [c for c in pool if c[1] == name] or ([c for c in candidates if c[1] == text] if qualified else [])
    if len(hits) == 1:
        return hits[0]
    if hits:
        return Miss(2, f"{text!r} names more than one item; use one of: " + ", ".join(sorted(map(shown, hits))))
    similar = difflib.get_close_matches(name, [c[1] for c in pool], n=5, cutoff=0.5)
    similar += [c[1] for c in pool if name.lower() in c[1].lower() and c[1] not in similar]
    near = sorted({shown(c) for c in pool if c[1] in similar[:5]})
    return Miss(1, f"no item named {text!r}" + (f"; similar: {', '.join(near)}" if near else ""))


def find_sessions(svc, texts: Sequence[str], activity: Sequence) -> tuple[str, ...] | Miss:
    """The Sessions that `texts` name, each by its id or the id of any of its transcripts, without
    repeats. A Session is known when `activity` (`svc.activity()`, `svc` without Session filters)
    has it: a Request in the Data roots counted, whenever it was. A Miss names every unknown id."""
    known = {a.session_id for a in activity}
    unknown = [t for t in texts if svc.graph.session_of(t) not in known]
    if unknown:
        return Miss(1, f"no Session with id {' or '.join(map(repr, unknown))} as of the last ingest "
                       f"{svc.local_time(svc.last_ingest_epoch()):%Y-%m-%d %H:%M}; "
                       "if it is a new session, run: claude-cost ingest")
    return tuple(sorted({svc.graph.session_of(t) for t in texts}))


def find_session(svc, text: str) -> str | Miss:
    """The one Session that `text` names (see `find_sessions`)."""
    found = find_sessions(svc, [text], svc.activity())
    return found if isinstance(found, Miss) else found[0]


def idle_notes(svc, noun: str, named: dict[str, str], when: str, activity: Sequence,
               started_since: date | None = None) -> list[str]:
    """One note per selected Session or Project (`noun`; `named` maps each id or key to what to
    call it) that nothing is counted of, with when it was last active: its Sessions all began before
    `started_since`, or it has no Request in the Period, which `when` words."""
    field_name = {"Session": "session_id", "Project": "project"}[noun]
    lo = None if started_since is None else Period.of(started_since, date.max).bounds(svc.tz)[0]
    starts: dict[str, float] = {}  # a Session's first Request, over all its Projects
    for a in activity:
        starts[a.session_id] = min(a.first, starts.get(a.session_id, a.first))
    notes = []
    for ident, name in named.items():
        acts = [a for a in activity if getattr(a, field_name) == ident]
        kept = [a for a in acts if lo is None or starts[a.session_id] >= lo]
        if not kept:
            began = (f"Session {name} started {_when(svc.local_time(starts[ident]))}, before --started-since"
                     if noun == "Session" else f"every Session of Project {name} started before --started-since")
            notes.append(f"claude-cost: {began}; "
                         f"last active {_when(svc.local_time(max(a.last for a in acts)))}")
        elif not any(a.requests for a in kept):
            since = " from Sessions that --started-since keeps" if noun == "Project" and lo is not None else ""
            notes.append(f"claude-cost: no Requests of {noun} {name}{since} {when}; "
                         f"last active {_when(svc.local_time(max(a.last for a in acts)))}")
    return notes


def _nothing_together(svc, filters: SessionFilters, when: str, activity: Sequence) -> list[str]:
    """The note for filters that select no Request of the Period together, with when each named
    Session and Project was last active."""
    if not filters.narrows:
        return []
    keys = None if filters.projects is None else {p.key for p in filters.projects}
    lo = None if filters.started_since is None else Period.of(filters.started_since, date.max).bounds(svc.tz)[0]
    starts: dict[str, float] = {}
    for a in activity:
        starts[a.session_id] = min(a.first, starts.get(a.session_id, a.first))
    if any(a.requests for a in activity
           if (filters.sessions is None or a.session_id in filters.sessions)
           and (keys is None or a.project in keys) and (lo is None or starts[a.session_id] >= lo)):
        return []
    named = [("Session", "session_id", s, s) for s in filters.sessions or ()]
    named += [("Project", "project", p.key, p.name) for p in filters.projects or ()]
    last = lambda acts: _when(svc.local_time(max(a.last for a in acts)))
    if not named:
        return [f"claude-cost: no Requests under the Session filters {when}"
                + (f"; last active {last(activity)}" if activity else "")]
    each = ", ".join(f"{noun} {name} {last([a for a in activity if getattr(a, field_name) == ident])}"
                     for noun, field_name, ident, name in named)
    return [f"claude-cost: no Requests under the Session filters together {when}; last active: {each}"]


class UnknownValue(Exception):
    """A Session filter value that names nothing; carries the Miss to report."""

    def __init__(self, miss: Miss):
        super().__init__(miss.message)
        self.miss = miss


def _path_forms(path: str) -> set[str]:
    return {os.path.abspath(path), os.path.realpath(path)}


def find_project(svc, text: str, home: Path, activity: Sequence | None = None) -> str | Miss:
    """The key of the Project that `text` names: its printed name, then its folder's path
    (absolute, `~`, or relative starting `.`), then the encoded folder name. Known
    as in `find_session`; `activity` is `svc.activity()` when the caller has it."""
    known = list(dict.fromkeys(a.project for a in (svc.activity() if activity is None else activity)))
    names, paths = svc.project_names(), svc.project_paths()
    hits = [k for k in known if names.get(k, k) == text]
    if not hits and (text in ("~", ".", "..") or text.startswith(("/", "~/", "./", "../"))):
        path = str(home / text[2:]) if text == "~" or text.startswith("~/") else text
        wanted = _path_forms(path)
        hits = [k for k in known if paths.get(k) and wanted & _path_forms(paths[k])]
        if not hits:  # a Project with no folder of its own still answers to the one its key encodes
            encoded = {project_key(w) for w in wanted}
            hits = [k for k in known if k in encoded and (not paths.get(k) or project_key(paths[k]) != k)]
    if not hits:
        hits = [text] if text in known else []
    if len(hits) == 1:
        return hits[0]
    if not hits:  # a shorter name than the printed one can fit several Projects
        hits = [k for k in known if paths.get(k) and text in short_names(paths[k])]
        hits = [k for k in hits if not in_worktree_folder(paths[k])] or hits  # as when naming them
        if len(hits) < 2:
            similar = difflib.get_close_matches(text, [names.get(k, k) for k in known], n=5, cutoff=0.5)
            return Miss(1, f"no Project {text!r}" + (f"; similar: {', '.join(similar)}" if similar else "")
                        + "; list them with: claude-cost project list --period all --all")
    shared = [paths.get(k) for k in hits]
    choices = sorted(shlex.quote(paths[k] if paths.get(k) and shared.count(paths[k]) == 1 else k) for k in hits)
    return Miss(2, "\n  ".join([f"{text!r} names more than one Project; use one of:", *choices]))


def breakdown_columns(by: str, estimated: bool, names: dict[str, str] | None = None,
                      tokens: bool = False, project_names: dict[str, str] | None = None) -> tuple[Column, ...]:
    """The columns of `show --by`: the split value, then cost, requests and share of the item's cost.
    `names` (Sessions) adds the readable name after the id; `tokens` (a Startup item) adds its tokens.
    `project_names` (Projects) shows each encoded folder name as its Project name."""
    return (Column(by, "value", TEXT, lambda r: (project_names or {}).get(r.value, r.value)),
            *((Column("name", "name", TEXT, lambda r: names.get(r.value, r.value)),) if names is not None else ()),
            *((Column("tokens", "est_tokens", NUMBER, lambda r: fmt_tokens(r.est_tokens), 7),) if tokens else ()),
            Column("cost", "cost", NUMBER, lambda r: f"{'~' if estimated else ''}${r.cost:.2f}", 10),
            Column("requests", "requests", NUMBER, lambda r: str(r.requests)),
            Column("share", "share", NUMBER, lambda r: f"{r.share:.1%}", 6))


def hide_none(rows: Sequence, include: bool, *, value: Callable[[Any], str], count: Callable[[Any], int],
              unit: str, estimated: bool) -> tuple[list, list[str]]:
    """`rows` without the `(none)` row unless `include` (ADR-0017), and the stderr lines that say so.
    A row has a `cost`; `value` reads what it is a row of, `count` how many `unit`s it stands for."""
    hidden = [] if include else [r for r in rows if value(r) == explore.NONE]
    shown = [r for r in rows if include or value(r) != explore.NONE]
    notes = [f"Not shown: {explore.NONE} {'~' if estimated else ''}${r.cost:.2f}, "
             f"{count(r)} {unit}{'' if count(r) == 1 else 's'}" for r in hidden]
    if hidden and not shown:
        notes.append(f"claude-cost: every row is {explore.NONE}; --include-none prints it")
    return shown, notes


def _counted_when(period: Period | None) -> str:
    """The time a command counts, as its notes word it."""
    return f"in {period}" if period else "in all time"


def nothing_note(svc, scope: Scope, shown: str, lacks: str, verb: str, epoch: float) -> str:
    """Why a known item is empty: what it lacks under which Period and filters, and when it last did not."""
    when = _counted_when(scope.period)
    under = " under the Session filters" if scope.filters.narrows else ""
    return f"{shown} {lacks} {when}{under}; {verb} {_when(svc.local_time(epoch))}"


def _look_up(report: Report, item: str, whole, scope: Scope, progress):
    """What `item` names in the whole store of the selected Data roots; `whole` is a service without
    the Session filters."""
    everything = dataclasses.replace(scope, period=ALL_TIME, filters=SessionFilters())
    return report.find(whole, item, report.rows(whole, everything, progress))


def _ambiguity(report: Report, item: str, svc, scope: Scope, open_service: Callable[[Any], Any],
               progress) -> Miss | None:
    """For a bare name that one kind has in the filtered rows: the Miss when the whole store has it
    in several. The rows of all time are read only when a second kind may have it."""
    if scope.period == ALL_TIME and not scope.filters.narrows:
        return None
    whole = open_service(progress) if scope.filters.narrows else svc
    if len(report.kinds_named(whole, item)) < 2:
        return None
    known = _look_up(report, item, whole, scope, progress)
    return known if isinstance(known, Miss) else None


def _find_in_store(report: Report, item: str, svc, scope: Scope, open_service: Callable[[Any], Any],
                   progress) -> tuple[Any, str | None]:
    """For a name the filtered rows lack: (the emptied row, its note) when the whole store of the
    selected Data roots has the item, else (the Miss the whole store gives, None)."""
    whole = open_service(progress) if scope.filters.narrows else svc  # without the Session filters
    known = _look_up(report, item, whole, scope, progress)
    if isinstance(known, Miss):
        return known, None
    row = report.emptied(known)
    return row, nothing_note(whole, scope, "/".join(report.ident(row)), *report.absence(whole, known))


def run_show(report: Report, item: str, *, open_service: Callable[[Any], Any], now: Callable[[], datetime],
             preset: str | None, as_json: bool, selected: Sequence[DataRootInfo], out, err,
             reporting: Callable[[], Any] = lambda: contextlib.nullcontext(quiet),
             since: str | None = None, until: str | None = None, by: str | None = None,
             include_none: bool = False, filters: FilterValues = FilterValues()) -> int:
    """`<noun> show <item>`: one item as a `field: value` block, plus the noun's detail, or one JSON object.
    With `by`, one row per value of that dimension instead (cost, requests, share)."""
    try:
        with reporting() as progress:
            svc, scope = open_scope(report, progress, open_service=open_service, now=now, preset=preset,
                                    since=since, until=until, kinds=None, sorts=(),
                                    selected=selected, err=err, model=item, verb="show", values=filters)
            rows = report.show_rows(svc, scope, item, progress)
            row, empty = report.find(svc, item, rows), None
            if isinstance(row, Miss) and row.exit_code == 1 and type(report).emptied is not Report.emptied:
                row, empty = _find_in_store(report, item, svc, scope, open_service, progress)
            elif report.kinds and not isinstance(row, Miss) and report.ident(row)[1] == item:  # a bare name
                row = _ambiguity(report, item, svc, scope, open_service, progress) or row
            if not isinstance(row, Miss):
                found, empty = report.ident(row), empty or report.empty_note(svc, scope, row)
                if by:
                    split = () if empty else report.split(svc, scope, row, by, progress)
                    names = svc.session_labels() if by == "session" else None
                    project_names = svc.project_names() if by == "project" else {}
    except PeriodError as e:
        print(f"claude-cost: {e}", file=err)
        return 2
    except UnknownValue as e:
        print(f"claude-cost: {e}", file=err)
        return e.miss.exit_code
    if isinstance(row, Miss):
        note = report.miss_note(svc, item) if row.exit_code == 1 else None
        print(f"claude-cost: {note or row.message}", file=err)
        return row.exit_code
    if empty:
        print(f"claude-cost: {empty}", file=err)
    elif not by and (omitted := report.omitted_note(scope)):
        print(omitted, file=err)
    if by:
        shown = f"{found[0]}/{found[1]}" if found[0] else found[1]
        estimated = report.split_has_tokens or found[0] == "mcp"
        hidden = []
        if by in NONE_BREAKDOWNS:
            split, hidden = hide_none(split, include_none, value=lambda r: r.value,
                                      count=lambda r: r.requests, unit="request", estimated=estimated)
            for line in hidden:
                print(line, file=err)
        if by == "session" and len(split) > explore.ROW_CAP:
            print(f"claude-cost: showing the top {explore.ROW_CAP} of {len(split)} sessions", file=err)
            split = split[:explore.ROW_CAP]
        if as_json:
            print(json.dumps([{by: project_names.get(r.value, r.value),
                               **({"key": r.value} if by == "project" else {}),
                               **({"name": names.get(r.value, r.value)} if names is not None else {}),
                               **({"est_tokens": r.est_tokens} if report.split_has_tokens else {}),
                               "cost": round(r.cost, 4), "requests": r.requests,
                               "share": round(r.share, 4)} for r in split], indent=2), file=out)
        elif split:
            columns = breakdown_columns(by, estimated, names, report.split_has_tokens, project_names)
            print(format_table(columns, split), file=out)
        elif not empty and not hidden:
            when = scope.period or "the period"
            print(f"claude-cost: no spend for {shown} in {when}", file=err)
        return 0
    if report.all_rows:
        item_rows = [r for r in rows if report.ident(r) == found]
        if as_json:
            print(json.dumps({report.noun: [report.row_json(r) for r in item_rows]}, indent=2), file=out)
        else:
            print(format_table(report.columns, item_rows), file=out)
        return 0
    if as_json:
        print(json.dumps(report.item_json(svc, row), indent=2), file=out)
        return 0
    if empty:
        return 0
    if note := report.detail_note(row):
        print(note, file=err)
    for c in report.columns:
        print(f"{c.name}: {one_line(c.text(row))}", file=out)
    for line in report.detail(svc, scope, row):
        print(line, file=out)
    return 0
