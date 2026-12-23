"""Explore: slice spend by any dimension (filters) and group it by one (group-by).

A **dimension** (`Dimension`, registered in `DIMENSIONS`) says which value(s) each Request has
on some axis. To add one (Drain/Opportunity, ...): subclass `Dimension` with a `key`, `label`
and either an `sql` ("SELECT message_id, value FROM ...") or a `load(conn, ids)` returning
`{message_id: [values]}` for those message ids (all of them when `ids` is None), then call `register(MyDimension())`. It is then a filter and a
group-by with no further wiring (web form, URL and CSV are generated from the registry).

Semantics:
- Filters on different dimensions AND together; several values of one dimension OR.
- A request may have several values on a dimension (tool): it then counts in each
  group (`overlapping`), while the total counts it once.
- Cost component and Cache event split a request's cost across their values; filtering
  by them also restricts the cost counted to the selected parts.
"""
from __future__ import annotations

import csv
import functools
import io
import json
import sqlite3
import statistics
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, tzinfo
from typing import Callable, Iterable

from .findings import all_findings
from .localtime import Period, local_day
from .progress import quiet
from . import startup
from .spotlights import match_score
from .sql import AGENT_TYPES_SQL, COMPONENTS, SESSION_ID_SQL, SESSION_JOIN

NONE = "(none)"
EXTENSION_KINDS = ("skill", "agent", "mcp")  # the Extension kinds, in toggle order
COMPONENT_KEYS = COMPONENTS
_KEYS = tuple(k for _, k in COMPONENT_KEYS)
DEFAULT_GROUP = "date"
ROW_CAP = 200  # rows a page shows; the rest is reached by narrowing the filters
SESSION_SORTS = ("session", "project", "last_activity", "cost", "requests", "share")
BREAKDOWN_SORTS = ("value", "cost", "requests", "share")
DESC_FIRST = ("last_activity", "cost", "requests", "share")  # columns whose first click sorts descending


def _resolve_sort(sort: str | None, allowed: tuple[str, ...], default: str) -> tuple[str, str]:
    """(key, effective sort): `sort` is a key, with `-` in front for descending."""
    sort = sort or default
    key = sort.lstrip("-") if sort.startswith("-") else sort
    if key not in allowed:
        raise ValueError(f"sort must be one of {', '.join(allowed)} (with - in front for descending)")
    return key, sort


def _sorted(rows: list, key_of: Callable, tiebreak: Callable, descending: bool) -> list:
    rows.sort(key=tiebreak)  # stable: ties keep a fixed order whichever way the key goes
    rows.sort(key=key_of, reverse=descending)
    return rows


@dataclass
class Item:
    """One Request in the slice; `components` are its costs by Cost component column."""
    message_id: str
    ts_epoch: float
    day: date
    components: dict[str, float]
    full: dict[str, float] | None = None  # `components` before the Extension filter narrowed them

    @property
    def cost(self) -> float:
        return sum(self.components.values())

    @property
    def basis(self) -> dict[str, float]:
        return self.full or self.components


@dataclass(frozen=True)
class Portion:
    """A part of a request's cost that is not whole columns: `input_side` of its input-side
    components (input, cache writes, cache read) and `other` of the rest (output, web search).
    An MCP server's share is `Portion(share, 0)`; what the shares leave over is the rest."""
    input_side: float
    other: float

    def factor(self, column: str) -> float:
        return self.other if column in OTHER_COLUMNS else self.input_side


OTHER_COLUMNS = ("cost_output", "cost_web_search")

# (value, what it covers: cost-component columns, a Portion, or None = the whole request)
Part = tuple[str, "tuple[str, ...] | Portion | None"]


class Dimension:
    key = ""
    label = ""
    sql: str | None = None  # SELECT message_id, value ... (several rows per message id = several values)
    missing = NONE  # value of a request the loader has nothing for
    overlapping = False  # a request can have several values
    chronological = False  # order groups by value, not by cost
    filterable = True  # offered in the filter popover and accepted from the URL
    groupable = True  # offered as a Breakdown group-by
    narrows = False  # a Breakdown grouped by it lists only the values its own filter selects

    def load(self, conn: sqlite3.Connection, ids: list[str] | None = None) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        if self.sql:
            sql, args = self.sql, ()
            if ids is not None:
                sql = (f"WITH d(message_id, value) AS ({sql}) SELECT message_id, value FROM d "
                       "WHERE message_id IN (SELECT value FROM json_each(?))")
                args = (json.dumps(ids),)
            for mid, value in conn.execute(sql, args):
                out.setdefault(mid, []).append(value)
        return out

    def load_with(self, conn: sqlite3.Connection, findings: Callable[[], list] | None,
                  labels: dict[str, str] | None, ids: list[str] | None = None) -> dict[str, list[str]]:
        """`load`, for dimensions that also need the findings (`findings()` -> list[Finding])
        or the Session labels (logical Session id -> label)."""
        return self.load(conn, ids)

    def bulk(self, conn: sqlite3.Connection, items: list[Item]) -> dict[str, list] | None:
        """The groups of a dimension that prices the whole slice at once, as value -> [cost,
        requests]; None for one that gives each Request its values (`parts`)."""
        return None

    def select(self, data: dict[str, list[str]], spec: "ExploreSpec") -> dict[str, list[str]]:
        """The loaded values as `spec` selects them (the Extension kind toggles); all by default."""
        return data

    def overlaps(self, spec: "ExploreSpec") -> bool:
        return self.overlapping

    def parts(self, item: Item, data: dict[str, list[str]]) -> list[Part]:
        return [(v, None) for v in data.get(item.message_id) or [self.missing]]

    def matches(self, value: str, selected: tuple[str, ...]) -> bool:
        return value in selected

    def restrict(self, item: Item, data: dict[str, list[str]],
                 selected: tuple[str, ...]) -> Item | None:
        """The item as the filter leaves it (cost possibly narrowed), or None when excluded."""
        hit = [keys for v, keys in self.parts(item, data) if self.matches(v, selected)]
        if not hit:
            return None
        if any(k is None for k in hit):
            return item
        kept = {c for keys in hit if isinstance(keys, tuple) for c in keys}
        portions = [keys for keys in hit if isinstance(keys, Portion)]
        comps = {c: (v if c in kept else v * min(1.0, sum(p.factor(c) for p in portions)))
                 for c, v in item.components.items()}
        if not sum(comps.values()):
            return None
        full = item.basis if portions else item.full  # only a Portion's narrowing is undone later
        return Item(item.message_id, item.ts_epoch, item.day, comps, full)

    def cost_of(self, item: Item, keys: "tuple[str, ...] | Portion | None") -> float:
        if keys is None:
            return item.cost
        if isinstance(keys, Portion):
            return sum(v * keys.factor(c) for c, v in item.basis.items())
        return sum(item.components[k] for k in keys)


DATE_PRESETS = {"last-7": "Last 7 days", "last-30": "Last 30 days", "last-90": "Last 90 days",
                "this-week": "This week", "last-week": "Last week",
                "this-month": "This month", "last-month": "Last month"}


def resolve_date(value: str, today: date) -> str:
    """A Date filter value as a day (YYYY-MM-DD) or an inclusive range (A..B): a preset token
    (`last-7`, `this-week`, ...) is resolved against `today` (weeks start on Monday)."""
    if value not in DATE_PRESETS:
        return value
    if value.startswith("last-") and value[5:].isdigit():
        lo, hi = today - timedelta(days=int(value[5:]) - 1), today
    elif value == "this-week":
        lo, hi = today - timedelta(days=today.weekday()), today
    elif value == "last-week":
        hi = today - timedelta(days=today.weekday() + 1)
        lo = hi - timedelta(days=6)
    elif value == "this-month":
        lo, hi = today.replace(day=1), today
    else:  # last-month
        hi = today.replace(day=1) - timedelta(days=1)
        lo = hi.replace(day=1)
    return f"{lo.isoformat()}..{hi.isoformat()}"


class DateDimension(Dimension):
    key, label, chronological = "date", "Date", True

    def parts(self, item, data):
        return [(item.day.isoformat(), None)]

    def matches(self, value, selected):
        """A selected entry is a day (YYYY-MM-DD) or an inclusive range (A..B)."""
        for sel in selected:
            lo, _, hi = sel.partition("..")
            if lo <= value <= (hi or lo):
                return True
        return False


class SplitDimension(Dimension):
    """Values that divide a request's cost between them (Cost component, Cache event)."""

    def parts(self, item, data):
        return [(v, keys) for v, keys in self.split(item, data)
                if sum(item.components[k] for k in keys) > 0]

    def split(self, item: Item, data: dict[str, list[str]]) -> list[tuple[str, tuple[str, ...]]]:
        raise NotImplementedError


class ComponentDimension(SplitDimension):
    key, label = "component", "Cost component"

    def split(self, item, data):
        return [(name, (col,)) for name, col in COMPONENT_KEYS]


class CacheEventDimension(SplitDimension):
    """Cold/Warm write (from `request_cache`), cache read, and everything else as uncached."""
    key, label = "cache_event", "Cache event"
    sql = "SELECT message_id, event FROM request_cache"

    def split(self, item, data):
        event = (data.get(item.message_id) or ["none"])[0]
        writes = ("cost_cache_write_5m", "cost_cache_write_1h")
        out = [("cache read", ("cost_cache_read",)), ("web search", ("cost_web_search",))]
        if event in ("cold", "warm"):
            out += [("uncached", ("cost_input", "cost_output")), (f"{event} write", writes)]
        else:  # no write event (an Advisor call has none): its writes stay in the total as uncached
            out.append(("uncached", ("cost_input", "cost_output") + writes))
        return out


class FindingDimension(Dimension):
    """Requests a Drain or Opportunity covers; the value is the finding's title."""
    overlapping = True

    def __init__(self, key: str, label: str, kind: str):
        self.key, self.label, self.kind = key, label, kind

    def titles(self) -> list[str]:
        return [d.title for d in all_findings() if d.kind == self.kind]

    def needs(self, spec: ExploreSpec, every: bool) -> set[str]:
        """The ids of the findings to load: of this kind, those the filter selects, or all of them
        for `every` (grouped by, or listing the options) and for a filter on "(none)"."""
        selected = spec.filters.get(self.key, ())
        every = every or self.missing in selected
        return {d.id for d in all_findings() if d.kind == self.kind and (every or d.title in selected)}

    def load_with(self, conn, findings, labels, ids=None):
        out: dict[str, list[str]] = {}
        for f in findings() if findings else []:
            if f.kind == self.kind:
                for r in f.requests:
                    out.setdefault(r.message_id, []).append(f.title)
        return out


class SessionNameDimension(Dimension):
    """Sessions whose label or id contains the selected text (case-insensitive). Loaded as
    `label\\nid`, since the label is not in the store."""
    key, label, groupable = "session_name", "Session name", False
    sql = f"SELECT r.message_id, {SESSION_ID_SQL} FROM requests r {SESSION_JOIN}"

    def load_with(self, conn, findings, labels, ids=None):
        labels = labels or {}
        return {mid: [f"{labels.get(sid, sid)}\n{sid}" for sid in sids]
                for mid, sids in self.load(conn, ids).items()}

    def matches(self, value, selected):
        name, _, sid = value.rpartition("\n")
        return any(t.lower() in name.lower() or t.lower() in sid.lower() for t in selected)


def split_extension(value: str) -> tuple[str, str]:
    """An Extension value `kind:name` as (kind, name); `(none)` has no kind."""
    kind, sep, name = value.partition(":")
    return (kind, name) if sep and kind in EXTENSION_KINDS else ("", value)


class ExtensionDimension(Dimension):
    """A skill, an agent or an MCP server; the value is `kind:name`. The spec's kind toggles
    choose which kinds a request is counted under, and a request no selected kind claims is
    "(none)". An MCP server's value carries its share of the request after a tab
    (`mcp:server<TAB>share`); the share is a Portion of the request's input-side cost."""
    key, label, narrows = "extension", "Extension", True
    missing = NONE
    sql = ("SELECT message_id, 'skill:' || skill FROM request_attribution UNION ALL "
           "SELECT message_id, 'mcp:' || server || char(9) || share FROM request_mcp UNION ALL "
           "SELECT a.message_id, 'agent:' || t.agent_type FROM request_surface a "
           "JOIN requests r ON r.message_id = a.message_id "
           f"JOIN ({AGENT_TYPES_SQL}) t ON t.stem = r.session_id AND t.agent_id = a.agent_id")

    def select(self, data, spec):
        kept = {}
        for mid, values in data.items():
            values = [v for v in values if split_extension(v)[0] in spec.kinds]
            if values:
                kept[mid] = values
        return kept

    def overlaps(self, spec):
        return len(spec.kinds) > 1

    def parts(self, item, data):
        values = data.get(item.message_id) or []
        out: list[Part] = []
        shared = 0.0
        for v in values:
            name, _, share = v.partition("\t")
            if share:
                out.append((name, Portion(float(share), 0.0)))
                shared += float(share)
            else:
                out.append((name, None))
        if any(keys is None for _, keys in out):
            return out
        rest = Portion(max(0.0, 1.0 - shared), 1.0)
        if self.cost_of(item, rest) > 1e-12:
            out.append((NONE, rest if out else None))
        return out


NOT_STARTUP = "(not startup context)"


class StartupItemDimension(Dimension):
    """What each Startup item cost in the slice, as `kind:name`; the rest of the spend is
    "(not startup context)", so the rows add up to the total. A group-by only: it prices the
    slice's Requests together, with their costs as the other filters left them."""
    key, label, filterable = "startup_item", "Startup item", False

    def bulk(self, conn, items):
        priced = startup.price_slice(conn, {i.message_id: i.components for i in items})
        groups = {f"{kind}:{name}": [cost, n] for (kind, name), (cost, n) in priced.items.items()}
        left = [i.cost - priced.charged.get(i.message_id, 0.0) for i in items]
        other = [v for v in left if v > 1e-12]
        groups[NOT_STARTUP] = [sum(other), len(other)]
        return groups


def split_startup_item(value: str) -> tuple[str, str]:
    """A Startup item value `kind:name` as (kind, name); the rest of the spend has no kind."""
    kind, sep, name = value.partition(":")
    return (kind, name) if sep and kind in startup.KINDS else ("", value)


def _scalar(key: str, label: str, sql: str, **attrs) -> Dimension:
    return type(f"{key}_dimension", (Dimension,), {"key": key, "label": label, "sql": sql, **attrs})()


# Subagent type: the transcript's agent type, "(main)" for requests made by the Session itself
_SUBAGENT_SQL = (
    "SELECT a.message_id, COALESCE(s.agent_type, '(unknown)') FROM request_surface a "
    "JOIN requests r ON r.message_id = a.message_id "
    "LEFT JOIN (SELECT f.file_stem AS stem, sf.agent_id AS agent_id, MAX(sf.agent_type) AS agent_type "
    "FROM subagent_files sf CROSS JOIN ingest_files f ON f.path = sf.path "  # see sql.AGENT_TYPES_SQL
    "GROUP BY f.file_stem, sf.agent_id) s ON s.stem = r.session_id AND s.agent_id = a.agent_id "
    "WHERE a.agent_id IS NOT NULL")

DIMENSIONS: dict[str, Dimension] = {}


def register(dim: Dimension) -> Dimension:
    DIMENSIONS[dim.key] = dim
    return dim


for _d in (
    DateDimension(),
    _scalar("data_root", "Data root", "SELECT message_id, data_root FROM requests"),
    _scalar("surface", "Surface", "SELECT message_id, surface FROM request_surface"),
    _scalar("project", "Project", "SELECT message_id, project FROM requests"),
    _scalar("git_branch", "Git branch",
            "SELECT message_id, git_branch FROM request_dims WHERE git_branch != ''"),
    _scalar("session", "Session",
            f"SELECT r.message_id, {SESSION_ID_SQL} FROM requests r {SESSION_JOIN}",
            filterable=False, groupable=False),  # the Sessions page lists it; Session name filters it
    SessionNameDimension(),
    _scalar("subagent_type", "Subagent type", _SUBAGENT_SQL, missing="(main)"),
    _scalar("model", "Model", "SELECT message_id, model FROM requests"),
    _scalar("effort", "Effort", "SELECT message_id, effort FROM request_dims WHERE effort != ''"),
    _scalar("speed", "Speed", "SELECT message_id, speed FROM request_attrs"),
    ComponentDimension(),
    CacheEventDimension(),
    FindingDimension("drain", "Drain", "drain"),
    FindingDimension("opportunity", "Opportunity", "opportunity"),
    _scalar("tool", "Tool", "SELECT message_id, tool FROM request_tools", overlapping=True),
    ExtensionDimension(),
    StartupItemDimension(),
):
    register(_d)


def breakdowns() -> dict[str, Dimension]:
    """The dimensions a Breakdown can split by: all but Session, which the Sessions page lists."""
    return {k: d for k, d in DIMENSIONS.items() if d.groupable}


def _days(values: tuple[str, ...]) -> tuple[date, date] | None:
    """The first and last day Date filter values can keep; None for none or a malformed one."""
    if not values:
        return None
    try:
        bounds = [(lo, hi or lo) for lo, _, hi in (v.partition("..") for v in values)]
        if any(date.fromisoformat(d).isoformat() != d for pair in bounds for d in pair):
            return None  # only YYYY-MM-DD compares as the filter's text match does
        return (date.fromisoformat(min(lo for lo, _ in bounds)),
                date.fromisoformat(max(hi for _, hi in bounds)))
    except ValueError:  # malformed: unbounded, as the other groupings treat it
        return None


@dataclass(frozen=True)
class ExploreSpec:
    """A view: the group-by and the filters. `from_query`/`to_query` are the URL encoding
    (`?group=model&project=a&project=b`: one query parameter per dimension key)."""
    group: str = DEFAULT_GROUP
    filters: dict[str, tuple[str, ...]] = field(default_factory=dict)
    sort: str | None = None  # a column key, `-` in front for descending; None = the page default
    kinds: tuple[str, ...] = EXTENSION_KINDS  # the Extension kinds counted (`kind=` in the URL)
    # Date filter values the findings are judged over (`judged=` in the URL); () follows the Date filter.
    judged: tuple[str, ...] = ()

    @classmethod
    def from_query(cls, pairs) -> "ExploreSpec":
        group, filters, sort, kinds, judged = DEFAULT_GROUP, {}, None, (), ()
        skills_only = False  # an old link to the retired Skill dimension: count skills alone
        groupable = breakdowns()
        for key, value in pairs:
            if (key, value) == ("group", "skill"):
                key, value, skills_only = "group", "extension", True
            elif (key, value) == ("skill", "(no skill)"):
                key, value, skills_only = "extension", NONE, True
            elif key == "skill" and value != "":
                key, value = "extension", f"skill:{value}"
            if key == "group":
                if value not in groupable:
                    raise ValueError(f"group must be one of {', '.join(groupable)}")
                group = value
            elif key == "judged" and value:
                judged += (value,)
            elif key == "sort":
                sort = value or None  # validated against the page's columns when it runs
            elif key == "kind":
                if value not in EXTENSION_KINDS:
                    raise ValueError(f"kind must be one of {', '.join(EXTENSION_KINDS)}")
                kinds += (value,)
            elif key in DIMENSIONS and DIMENSIONS[key].filterable and value != "":
                if value not in filters.setdefault(key, ()):
                    filters[key] = filters[key] + (value,)
        chosen = tuple(k for k in EXTENSION_KINDS if k in kinds) or EXTENSION_KINDS
        if skills_only:
            chosen = ("skill",)
        return cls(group, filters, sort, chosen, judged)

    def to_query(self) -> list[tuple[str, str]]:
        return ([("group", self.group)] + [(k, v) for k in DIMENSIONS for v in self.filters.get(k, ())]
                + ([("sort", self.sort)] if self.sort else [])
                + ([("kind", k) for k in self.kinds] if self.kinds != EXTENSION_KINDS else [])
                + [("judged", v) for v in self.judged])

    def resolved(self, today: date) -> "ExploreSpec":
        """The spec with Date presets turned into ranges, for running; the original keeps the tokens."""
        run = lambda values: tuple(resolve_date(v, today) for v in values)
        filters = {**self.filters, "date": run(self.filters["date"])} if "date" in self.filters else self.filters
        return replace(self, filters=filters, judged=run(self.judged))

    def date_range(self) -> tuple[date, date] | None:
        """The first and last day the (resolved) Date filter can keep; None without one."""
        return _days(self.filters.get("date", ()))

    @property
    def window(self) -> tuple[str, ...]:
        """The Date filter values the findings are judged over; "all" is all time."""
        return self.judged or self.filters.get("date") or ("all",)

    def judged_range(self) -> tuple[date, date] | None:
        """The first and last day of the (resolved) window; None for all time."""
        return _days(self.window)

    def drill(self, dim: str, value: str) -> "ExploreSpec":
        """The filters plus `dim = value`: the slice behind one Breakdown row, listed on Sessions."""
        # a link that narrows the Date filter keeps the window the row was judged over
        finds = not {"drain", "opportunity"}.isdisjoint(self.filters)
        judged = self.window if finds and dim == "date" else self.judged
        return ExploreSpec(DEFAULT_GROUP, {**self.filters, dim: (value,)}, kinds=self.kinds, judged=judged)

    def without_dim(self, dim: str) -> "ExploreSpec":
        return ExploreSpec(self.group, {k: v for k, v in self.filters.items() if k != dim}, self.sort,
                           self.kinds, () if dim == "date" else self.judged)

    def without(self, dim: str, value: str) -> "ExploreSpec":
        rest = tuple(v for v in self.filters.get(dim, ()) if v != value)
        filters = {k: v for k, v in self.filters.items() if k != dim}
        if rest:
            filters[dim] = rest
        return ExploreSpec(self.group, filters, self.sort, self.kinds, () if dim == "date" else self.judged)


def avg_per_invocation(cost: float, invocations: int) -> float | None:
    """Cost per Skill invocation; None when there were none."""
    return cost / invocations if invocations else None


@dataclass(frozen=True)
class SkillInvocation:
    """One Skill invocation: the skill, the Request it belongs to ("" when none) and its start."""
    skill: str
    message_id: str
    ts_epoch: float


@dataclass(frozen=True)
class ExploreRow:
    value: str
    cost: float
    requests: int
    share: float  # of the slice's total cost, 0..1
    invocations: int | None = None  # Extension grouping only
    avg_cost: float | None = None  # cost per invocation; None without invocations
    # Project rows only: (Data root, cost, requests) per root the Project's spend is owned
    # under, in root-path order; empty for other groups.
    by_root: tuple[tuple[str, float, int], ...] = ()


@dataclass(frozen=True)
class ExploreResult:
    group: str
    label: str
    rows: tuple[ExploreRow, ...]
    total_cost: float
    total_requests: int
    overlapping: bool  # a request can be in several rows, so rows may add up to more than the total
    sort: str = ""  # the effective sort, e.g. "-cost"
    invocation_columns: bool = False  # rows carry invocations and avg_cost (Extension grouping)

    @property
    def shown(self) -> tuple[ExploreRow, ...]:
        return self.rows[:ROW_CAP]


@dataclass(frozen=True)
class ExploreRequest:
    message_id: str
    ts_epoch: float
    day: date  # local day
    session_id: str
    project: str
    model: str
    cost: float


@dataclass(frozen=True)
class SessionRow:
    """One logical Session of the Sessions page."""
    session_id: str
    name: str
    project: str
    last_activity: datetime  # latest request, local time
    cost: float
    requests: int
    share: float  # of the slice's total cost, 0..1


@dataclass(frozen=True)
class SessionsResult:
    rows: tuple[SessionRow, ...]  # in the requested sort
    total_cost: float
    total_requests: int
    sort: str = ""  # the effective sort, e.g. "-last_activity"

    @property
    def shown(self) -> tuple[SessionRow, ...]:
        return self.rows[:ROW_CAP]


def span(tz: tzinfo | None, spec: ExploreSpec, period: Period | None = None) -> tuple[float, float] | None:
    """The epochs [lo, hi) outside which nothing is kept: the Date filter's first to last day, within
    `period`; None when neither bounds them."""
    days = spec.date_range()
    found = [p.bounds(tz) for p in (period, Period(*days) if days else None) if p]
    return (max(lo for lo, _ in found), min(hi for _, hi in found)) if found else None


def _items(conn: sqlite3.Connection, tz: tzinfo | None, bounds: tuple[float, float] | None = None,
           ids: Iterable[str] | None = None) -> list[Item]:
    """The Requests in `bounds` and among `ids`; None does not narrow."""
    where, args = [], []
    if bounds is not None:
        where.append("ts_epoch >= ? AND ts_epoch < ?")
        args += bounds
    if ids is not None:
        where.append("message_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(list(ids)))
    cols = ", ".join(_KEYS)
    sql = (f"SELECT message_id, ts_epoch, {cols} FROM requests "
           + (f"WHERE {' AND '.join(where)} " if where else "") + "ORDER BY ts_epoch, message_id")
    return [Item(r["message_id"], r["ts_epoch"], local_day(r["ts_epoch"], tz), {k: r[k] for k in _KEYS})
            for r in conn.execute(sql, args)]


def _restrict(item: Item, spec: ExploreSpec, data) -> Item | None:
    """The item as the spec's filters leave it, or None when they exclude it. The Extension filter
    goes last, so a Portion is taken of what the column filters leave."""
    for key, selected in sorted(spec.filters.items(), key=lambda kv: kv[0] == "extension"):
        item = DIMENSIONS[key].restrict(item, data[key], selected)  # type: ignore[assignment]
        if item is None:
            return None
    return item


def _slice(conn, tz, spec: ExploreSpec, extra: tuple[str, ...] = (), findings=None,
           labels=None, period: Period | None = None, only: list[str] | None = None,
           lookup: Iterable[str] = ()):
    """Items left by the filters, the loaded data of every dimension used, and the Requests read,
    by message id. Only the Requests of `period` and the Date filter (and of `only`, when given) are
    read; `lookup` adds Requests to look up wherever they are, which are never among the items."""
    used = {spec.group, *spec.filters, *extra}
    if findings is not None:  # several finding dimensions share one pipeline run
        days = spec.judged_range() or ()  # "unused" is judged over the window's first to last day (#272)
        judged = frozenset().union(*(DIMENSIONS[k].needs(spec, k == spec.group or k in extra) for k in used
                                   if isinstance(DIMENSIONS[k], FindingDimension)))
        findings = functools.cache(functools.partial(findings, *days, only=judged))
    bounds = span(tz, spec, period)
    selected = _items(conn, tz, bounds, only)
    by_id = {i.message_id: i for i in selected}
    ids = None
    if bounds is not None or only is not None:
        outside = set(lookup) - by_id.keys()
        if outside:
            by_id.update((i.message_id, i) for i in _items(conn, tz, ids=outside))
        ids = list(by_id)
    data = {k: DIMENSIONS[k].select(DIMENSIONS[k].load_with(conn, findings, labels, ids), spec) for k in used}
    items = [kept for item in selected if (kept := _restrict(item, spec, data)) is not None]
    return items, data, by_id


def run(conn, tz, spec: ExploreSpec, findings=None, labels=None,
        invocations=None, period: Period | None = None, only: list[str] | None = None) -> ExploreResult:
    dim = DIMENSIONS[spec.group]
    key, sort = _resolve_sort(spec.sort, BREAKDOWN_SORTS, "-value" if dim.chronological else "-cost")
    split = spec.group == "project"
    items, data, by_id = _slice(conn, tz, spec, extra=("data_root",) if split else (),
                                findings=findings, labels=labels, period=period, only=only,
                                lookup=[i.message_id for i in invocations or () if i.message_id])
    groups: dict[str, list] = {}
    roots: dict[str, dict[str, list]] = {}
    bulk = dim.bulk(conn, items)
    if bulk is not None:
        # an item the filters left no cost has no row: none is ever charged for output, for one
        groups = {v: g for v, g in bulk.items() if g[1] and (g[0] > 1e-12 or v == NOT_STARTUP)}
    else:
        for item in items:
            selected = spec.filters.get(spec.group, ())
            for value, keys in dim.parts(item, data[spec.group]):
                if dim.narrows and selected and not dim.matches(value, selected):
                    continue
                g = groups.setdefault(value, [0.0, 0])
                g[0] += dim.cost_of(item, keys)
                g[1] += 1
                if split:
                    root = (data["data_root"].get(item.message_id) or [NONE])[0]
                    r = roots.setdefault(value, {}).setdefault(root, [0.0, 0])
                    r[0] += dim.cost_of(item, keys)
                    r[1] += 1
    total = sum(i.cost for i in items)
    runs = None
    if invocations is not None:
        # Each invocation stands in as the Request it belongs to, dated by its own timestamp, so
        # every filter applies to it as to a Request; one with no Request keeps only Date. The
        # Skill filter matches the invoked skill, not the Request that made the call.
        wanted = spec.filters.get(spec.group)
        stand_spec = spec.without_dim(spec.group) if wanted else spec
        runs = {}
        for inv in invocations:
            if wanted and inv.skill not in wanted:
                continue
            base = by_id.get(inv.message_id) or Item("", inv.ts_epoch, local_day(inv.ts_epoch, tz), {})
            stand_in = Item(base.message_id, inv.ts_epoch, local_day(inv.ts_epoch, tz), base.components)
            if _restrict(stand_in, stand_spec, data) is not None:
                runs[inv.skill] = runs.get(inv.skill, 0) + 1
        for skill in runs:  # invoked in the slice without cost attributed to it
            groups.setdefault(skill, [0.0, 0])
    rows = [ExploreRow(v, c, n, c / total if total else 0.0,
                       *((runs.get(v, 0), avg_per_invocation(c, runs.get(v, 0)))
                         if runs is not None else (None, None)),
                       by_root=tuple((p, rc, rn) for p, (rc, rn) in sorted(roots.get(v, {}).items())))
            for v, (c, n) in groups.items()]
    _sorted(rows, lambda r: getattr(r, key), lambda r: r.value, sort.startswith("-"))
    return ExploreResult(spec.group, dim.label, tuple(rows), total, len(items), dim.overlaps(spec), sort,
                         runs is not None)


@dataclass(frozen=True)
class StartupSliceRow(ExploreRow):
    """A row of one Startup item's split: `est_tokens` is the median of the item's tokens over the
    Streams of the slice that carried it."""
    est_tokens: int = 0


# `--by` values of `show` and the dimension each splits by
ITEM_BREAKDOWNS = {"root": "data_root", "project": "project", "date": "date", "model": "model",
                   "subagent": "subagent_type", "branch": "git_branch", "surface": "surface",
                   "component": "component", "session": "session"}


def _split(conn, tz, filters: dict, by: str, findings=None,
           period: Period | None = None, only: list[str] | None = None) -> tuple[ExploreRow, ...]:
    """The rows of a `show --by` split over the requests `filters` keep. `session` takes its rows
    from the Sessions listing (value: the Session id), costliest first."""
    if by != "session":
        return run(conn, tz, ExploreSpec(ITEM_BREAKDOWNS[by], filters), findings,
                   period=period, only=only).rows
    listed = sessions(conn, tz, datetime.fromtimestamp, {}, ExploreSpec(filters=filters, sort="-cost"),
                      findings, period, only)
    return tuple(ExploreRow(r.session_id, r.cost, r.requests, r.share) for r in listed.rows)


def item_breakdown(conn, tz, period, roots, item: tuple[str, str], by: str,
                   progress: Callable[[str, float | None], None] = quiet, noun: str = "extensions"
                   ) -> tuple[ExploreRow, ...]:
    """One item's cost and requests per value of `by` (a key of `ITEM_BREAKDOWNS`) over the Period's
    bounds, the rows the Explore page shows for the same filters. `item` is `(kind, name)`;
    `roots` are the Data root paths to count, None for every root the connection holds. `noun` says
    which `item` is: an `extensions` item or a `startup` one (a skill, agent or MCP server is both),
    or a `session` or `project` (`("", id or key)`)."""
    progress("Splitting by " + by, None)
    kind, name = item
    dim = ITEM_BREAKDOWNS[by]
    days = {"date": (f"{period.start}..{period.end}",)}
    if roots is not None:
        days["data_root"] = tuple(str(r) for r in roots)
    if noun in ("session", "project"):  # the item is a filter value: a Session id or a Project key
        return _split(conn, tz, {noun: (name,), **days}, by, period=period)
    if noun == "startup":
        return _startup_item_breakdown(conn, tz, period, dim, days, item)
    if kind not in EXTENSION_KINDS:
        raise ValueError(f"cannot break down a {kind!r} item")
    filters = {"extension": (f"{kind}:{name}",), **days}
    return _split(conn, tz, filters, by, period=period)


def finding_breakdown(conn, tz, finding, roots, by: str,
                      progress: Callable[[str, float | None], None] = quiet) -> tuple[ExploreRow, ...]:
    """The spend a Drain or Opportunity covers, per value of `by`: Explore's Drain (or Opportunity)
    filter over the requests `finding` (already found for the Period) covers."""
    progress("Splitting by " + by, None)
    filters = {finding.kind: (finding.title,)}
    if roots is not None:
        filters["data_root"] = tuple(str(r) for r in roots)
    return _split(conn, tz, filters, by, lambda **_: [finding],
                  only=[r.message_id for r in finding.requests])


def _startup_item_breakdown(conn, tz, period, dim, filters, item) -> tuple[ExploreRow, ...]:
    """A Startup item cannot be filtered on, only split by: the Requests are loaded once, the one
    item is priced on them and its cost grouped by `dim`; a value that charged it nothing has no row."""
    items, data, _ = _slice(conn, tz, ExploreSpec(dim, filters), period=period)
    dimension = DIMENSIONS[dim]
    groups: dict[tuple, list[Item]] = {}  # (value, the Cost component columns it covers) -> its Requests
    for request in items:
        for value, keys in dimension.parts(request, data[dim]):
            groups.setdefault((value, keys), []).append(request)
    whole = startup.price_item(conn, {i.message_id: i.components for i in items}, *item)
    found = []
    for (value, keys), requests_ in groups.items():
        priced = whole
        if keys is not None:  # a split by component prices each component's share of the Requests
            priced = startup.price_item(
                conn, {i.message_id: {k: i.components[k] for k in keys} for i in requests_}, *item)
        carried = [priced.requests[i.message_id] for i in requests_ if i.message_id in priced.requests]
        cost = sum(c for _, c in carried)
        if carried and cost > 1e-12:
            tokens = round(statistics.median(whole.tokens[s] for s in {s for s, _ in carried}))
            found.append((value, cost, len(carried), tokens))
    total = sum(cost for _, cost, _, _ in found)
    rows = [StartupSliceRow(v, c, n, c / total if total else 0.0, est_tokens=t) for v, c, n, t in found]
    if dimension.chronological:
        rows.sort(key=lambda r: r.value, reverse=True)
    else:
        _sorted(rows, lambda r: r.cost, lambda r: r.value, True)
    return tuple(rows)


def requests(conn, tz, spec: ExploreSpec, findings=None, labels=None, period: Period | None = None,
             only: list[str] | None = None) -> list[ExploreRequest]:
    # a listing of Requests has no group-by: loading one could run detectors for nothing
    items, data, _ = _slice(conn, tz, replace(spec, group=DEFAULT_GROUP), extra=("session", "project", "model"),
                            findings=findings, labels=labels, period=period, only=only)
    one = lambda key, item: (data[key].get(item.message_id) or [NONE])[0]  # noqa: E731
    return [ExploreRequest(i.message_id, i.ts_epoch, i.day, one("session", i), one("project", i),
                           one("model", i), i.cost) for i in items]


@dataclass(frozen=True)
class FilterOption:
    """One value a filter can take: `count` is the Sessions that have it in the narrowed slice."""
    value: str
    label: str
    count: int
    id: str = ""  # Session name suggestions: the Session the text came from
    meta: str = ""  # Session name suggestions: that Session's cost


def _session_name_options(conn, tz, spec, q, session_labels, findings, limit):
    """Suggestions for the Session name filter: Sessions (among the requests the other filters
    keep) whose label or id contains `q` (the Spotlight session search's match), costliest
    first. The value is the label, to be filled in."""
    narrowed = ExploreSpec(DEFAULT_GROUP, {k: v for k, v in spec.filters.items() if k != "session_name"},
                           kinds=spec.kinds, judged=spec.judged)
    items, data, _ = _slice(conn, tz, narrowed, extra=("session",), findings=findings,
                            labels=session_labels)
    cost: dict[str, float] = {}
    for item in items:
        sid = (data["session"].get(item.message_id) or [NONE])[0]
        cost[sid] = cost.get(sid, 0.0) + item.cost
    query = q.strip()
    found = [(sid, session_labels.get(sid, sid), c) for sid, c in cost.items()
             if match_score(query, session_labels.get(sid, sid)) is not None
             or match_score(query, sid) is not None]
    found.sort(key=lambda f: (-f[2], f[1], f[0]))
    return [FilterOption(name, name, 1, sid, f"${fmt_cost(c)}") for sid, name, c in found[:limit]]


def filter_options(conn, tz, spec: ExploreSpec, key: str, q: str = "",
                   value_names: Callable[[str], dict[str, str]] = lambda key: {}, findings=None,
                   limit: int = 100) -> list[FilterOption]:
    """The values of dimension `key` for the filter popover: the top `limit` by Session count
    among the requests the *other* filters keep, narrowed by `q` (case-insensitive, on the
    readable label or the value). Values `spec` already selects for `key` are always listed,
    at 0 when the other filters leave them nothing. `value_names(key)` maps a dimension's
    values to readable names (`"session"` gives the Session labels)."""
    # naming Sessions reads every Request, so only the Session name filter asks for the labels
    session_labels = value_names("session") if key == "session_name" or "session_name" in spec.filters else {}
    if key == "session_name":
        return _session_name_options(conn, tz, spec, q, session_labels, findings, limit)
    labels = value_names(key)
    selected = spec.filters.get(key, ())
    narrowed = ExploreSpec(DEFAULT_GROUP, {k: v for k, v in spec.filters.items() if k != key}, kinds=spec.kinds,
                           judged=spec.window)  # the Date options drop the Date filter, not the window
    items, data, _ = _slice(conn, tz, narrowed, extra=(key, "session"), findings=findings,
                            labels=session_labels)
    sessions: dict[str, set[str]] = {}
    for item in items:
        sid = (data["session"].get(item.message_id) or [NONE])[0]
        for value, _ in DIMENSIONS[key].parts(item, data[key]):
            sessions.setdefault(value, set()).add(sid)
    needle = q.strip().lower()
    options = [FilterOption(v, labels.get(v, v), len(s)) for v, s in sessions.items()
               if not needle or needle in labels.get(v, v).lower() or needle in v.lower()]
    options.sort(key=lambda o: (-o.count, o.label, o.value))
    options = options[:limit]
    have = {o.value for o in options}
    options += [FilterOption(v, labels.get(v, v), 0) for v in selected if v not in have]
    return options


def chip_summary(names: list[str]) -> str:
    """A chip's value text: `A, B`, or `A +N` once it has more than 2 values or 40 characters
    (a lone value is never cut)."""
    joined = ", ".join(names)
    return joined if len(names) == 1 or (len(names) == 2 and len(joined) <= 40) else f"{names[0]} +{len(names) - 1}"


@dataclass(frozen=True)
class Chip:
    key: str
    label: str  # the dimension's label
    text: str  # chip_summary of the readable values
    full: str  # `Label: A, B, C`, for the hover title


def chips(spec: ExploreSpec, names: dict[str, dict[str, str]]) -> list[Chip]:
    """One chip per applied filter, in registry order; `names[key]` maps values to readable names."""
    out = []
    for key, dim in DIMENSIONS.items():
        values = spec.filters.get(key)
        if values:
            shown = [f"“{v}”" for v in values] if key == "session_name" else [
                names.get(key, {}).get(v, v) for v in values]
            if key == "date":
                shown = [DATE_PRESETS.get(v) or v.replace("..", " – ") for v in values]
            out.append(Chip(key, dim.label, chip_summary(shown), f"{dim.label}: {', '.join(shown)}"))
    return out


def fmt_cost(cost: float) -> str:
    return f"{cost:.2f}"


def fmt_share(share: float) -> str:
    return f"{share * 100:.1f}"


def to_csv(result: ExploreResult) -> str:
    """The Explore table as CSV: same rows, same rounding (cost in $, share in %)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    split = {"extension": split_extension, "startup_item": split_startup_item}.get(result.group)
    w.writerow((["Kind", result.label] if split else [result.label]) + ["Cost", "Requests", "Share %"]
               + (["Invocations", "Avg / invocation"] if result.invocation_columns else []))
    for r in result.rows:
        w.writerow(list(split(r.value) if split else [r.value])
                   + [fmt_cost(r.cost), r.requests, fmt_share(r.share)]
                   + ([r.invocations, "" if r.avg_cost is None else fmt_cost(r.avg_cost)]
                      if result.invocation_columns else []))
    return buf.getvalue()


@dataclass
class _SessionTotals:
    project: str
    last_ts: float
    cost: float = 0.0
    requests: int = 0


def sessions(conn, tz, local_time: Callable[[float], datetime], labels: dict[str, str],
             spec: ExploreSpec, findings=None, period: Period | None = None,
             only: list[str] | None = None) -> SessionsResult:
    """One row per logical Session over the requests the filters keep, newest activity first by default."""
    key, sort = _resolve_sort(spec.sort, SESSION_SORTS, "-last_activity")
    reqs = requests(conn, tz, spec, findings, labels, period, only)
    acc: dict[str, _SessionTotals] = {}
    for r in reqs:
        t = acc.setdefault(r.session_id, _SessionTotals(r.project, r.ts_epoch))
        t.last_ts = max(t.last_ts, r.ts_epoch)
        t.cost += r.cost
        t.requests += 1
    total = sum(r.cost for r in reqs)
    rows = [SessionRow(sid, labels.get(sid, sid), t.project, local_time(t.last_ts), t.cost, t.requests,
                       t.cost / total if total else 0.0)
            for sid, t in acc.items()]
    _sorted(rows, lambda r: r.name if key == "session" else getattr(r, key),
            lambda r: r.session_id, sort.startswith("-"))
    return SessionsResult(tuple(rows), total, len(reqs), sort)


def sessions_to_csv(result: SessionsResult) -> str:
    """The Sessions table as CSV: same rows, same rounding (cost in $, share in %)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Session", "Session id", "Project", "Last activity", "Cost", "Requests", "Share %"])
    for r in result.rows:
        w.writerow([r.name, r.session_id, r.project, f"{r.last_activity:%Y-%m-%d %H:%M}",
                    fmt_cost(r.cost), r.requests, fmt_share(r.share)])
    return buf.getvalue()
