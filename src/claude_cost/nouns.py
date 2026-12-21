"""The noun runner: one place for what every reporting noun's `list` shares (sorting, `--top`, the
filter lines on stderr, the text table and `--json`). A noun supplies a `Report`; the runner does the rest
(ADR-0017). `list` and `show` for `extensions` and `startup` so far; later nouns build on the same shapes."""
from __future__ import annotations

import contextlib
import dataclasses
import difflib
import json
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Protocol, Sequence

from . import explore, localtime, pricing
from .progress import quiet
from .query import CUSTOM_MODE, DEFAULT_PERIOD_MODE, EXTENSION_KINDS, Period, resolve_periods
from .findings.core import DRAIN, OPPORTUNITY, format_avoidable
from .roots import DataRootInfo
from .startup import DEFAULT_TOP as STARTUP_TOP
from .startup import KINDS as STARTUP_KINDS
from .startup import ItemRow

NUMBER, TEXT = "desc", "asc"  # a column's natural order: numbers high to low, text A to Z


@dataclass(frozen=True)
class Column:
    name: str                       # the table header and the `--sort` key
    key: str                        # the row field it reads (and the `--json` key)
    natural: str                    # NUMBER or TEXT
    text: Callable[[Any], str]      # the cell in the text table
    width: int = 0                  # minimum cell width
    left: bool = False              # left-align a column whose natural order is NUMBER

    @property
    def align(self) -> str:
        return "<" if self.natural == TEXT or self.left else ">"


def roots_line(names: Sequence[str]) -> str:
    """The last filter line of every echo, even with one Data root."""
    return "Data roots: " + ", ".join(names)


@dataclass(frozen=True)
class Scope:
    """Everything a command line chose, read once: the same value drives the query and the stderr lines,
    so what is printed cannot drift from what was counted."""
    period: Period | None           # None: the noun counts all time
    preset: str
    kinds: tuple[str, ...] | None   # None: the noun has no kinds
    all_kinds: tuple[str, ...]
    sort: str | None                # None: `show`, which ranks nothing
    order: str | None
    roots: tuple[str, ...]          # names of the Data roots counted; () prints no line (`prices` reads none)
    model: str | None = None        # "all" or an id; None: the noun has no model filter
    today: date | None = None
    dated: bool = True              # False: no Period line (`prices` has no Period at all)
    until: date | None = None       # all time up to this day (`drains --until` alone); period is None

    @property
    def bounds(self) -> tuple[date | None, date | None]:
        """(first day, last day) counted; None is open: all time has neither."""
        return (self.period.start, self.period.end) if self.period else (None, self.until)

    def header_lines(self) -> list[str]:
        lines = [] if not self.dated else [
            f"Period: {self.period.start} to {self.period.end} ({self.preset})" if self.period
            else f"Period: up to {self.until} ({self.preset})" if self.until else "Period: all time"]
        if self.kinds is not None:
            lines.append("Kinds: " + ("all" if set(self.kinds) == set(self.all_kinds) else ",".join(self.kinds)))
        if self.sort:
            lines.append(f"Sort: {self.sort} {self.order}")
        if self.model is not None:
            lines.append(f"Model: {self.model}")
        if self.roots:
            lines.append(roots_line(self.roots))
        return lines


class Report(Protocol):
    noun: str
    kinds: tuple[str, ...]          # () when the noun has none
    columns: tuple[Column, ...]
    default_sort: str

    def rows(self, svc, scope: Scope, progress) -> list: ...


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

    def rows(self, svc, scope: Scope, progress) -> list:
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
    by = tuple(explore.ITEM_BREAKDOWNS)  # the Breakdowns `show --by` accepts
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

    def rows(self, svc, scope: Scope, progress) -> list:
        return svc.top_extensions(scope.period, scope.kinds, None, progress)

    @staticmethod
    def ident(r) -> tuple[str, str]:
        return r.kind, r.name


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
    """A finding's formula, detail and table rows, as the bare `drains` prints them."""
    lines = [f.formula + (f" [{f.detail}]" if f.detail else "")] if f.formula else []
    if f.table:  # one line per row; a collapsible cell shows its summary
        lines += ["  ".join(c if isinstance(c, str) else c.summary for c in row) for row in f.table.rows]
    return lines


class DrainsReport:
    noun = "drains"
    kinds = ()
    all_time_default = True         # no `--period`, `--since` or `--until`: every request
    by = tuple(explore.ITEM_BREAKDOWNS)  # the Breakdowns `show --by` accepts
    default_sort = "kind"           # Drains before Opportunities; the stable sort keeps detector order
    columns = (
        Column("id", "id", TEXT, lambda r: r.id),
        Column("kind", "kind", TEXT, lambda r: r.kind, 11),
        Column("title", "title", TEXT, lambda r: r.title),
        Column("attributed", "attributed", NUMBER, lambda r: f"${r.attributed:.2f}", 10),
        Column("avoidable", "avoidable", NUMBER,
               lambda r: "n/a" if r.avoidable is None else format_avoidable(r.avoidable, r.avoidable_high, r.estimated),
               9),
        Column("requests", "requests", NUMBER, lambda r: str(r.requests)),
        Column("sessions", "sessions", NUMBER, lambda r: str(r.sessions)),
    )

    def rows(self, svc, scope: Scope, progress) -> list[DrainLine]:
        since, until = scope.bounds
        found = svc.findings(since, until, progress=progress)
        return [DrainLine(f.id, f.kind, f.title, f.attributed, f.avoidable, f.avoidable_high, f.estimated,
                          len(f.requests), len(f.sessions), f)
                for kind in (DRAIN, OPPORTUNITY) for f in found if f.kind == kind]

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

    @staticmethod
    def split(svc, r, by: str, progress):
        return svc.finding_breakdown(r.finding, by, progress)


class PricesReport:
    """The price table: one row per model and effective date. `show` takes a model id and prints all its rows."""
    noun = "prices"
    kinds = ()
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

    def to_json(self, svc, scope: Scope, all_rows: list, shown: Sequence) -> str:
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


def fmt_tokens(n: int) -> str:
    return f"~{n / 1000:.1f}k" if n >= 1000 else f"~{n}"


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
    return {"kind": r.kind, "name": r.name, "est_tokens": r.tokens, "est_tokens_min": r.tokens_min,
            "est_tokens_max": r.tokens_max, "est_cost": r.cost, "est_main_cost": r.main_cost,
            "est_subagent_cost": r.subagent_cost, "loaded": r.loaded, "used": r.used,
            "uses": r.uses, "last_loaded": day(r.last_loaded),
            **({"instructions": part(r.instructions) if r.instructions else None,
                "tools": [part(t) for t in r.tools]} if r.kind == "mcp" else {})}


def startup_json(report, rows: Sequence[ItemRow], period: Period, day: Callable[[float], str],
                 **filters) -> str:
    """The `startup` JSON document; `filters` go next to `period`."""
    return json.dumps({
        "period": {"start": period.start.isoformat(), "end": period.end.isoformat()},
        **filters,
        "totals": {"est_cost": report.total_cost, "est_main_cost": report.main_cost,
                   "est_subagent_cost": report.subagent_cost},
        "est_unaccounted_tokens": report.unaccounted_median,
        "items_total": len(report.rows),
        "items": [startup_item_json(r, day) for r in rows]}, indent=2)


class StartupReport:
    noun = "startup"
    kinds = STARTUP_KINDS
    default_sort = "cost"
    default_top = STARTUP_TOP
    by = tuple(b for b in explore.ITEM_BREAKDOWNS if b != "session")  # a Startup item is priced per slice, not per Session
    columns = (
        Column("kind", "kind", TEXT, lambda r: r.kind, 12),
        Column("name", "name", TEXT, lambda r: r.name),
        Column("tokens", "tokens", NUMBER, lambda r: fmt_tokens(r.tokens), 7),
        Column("cost", "cost", NUMBER, lambda r: f"~${r.cost:.2f}", 8),
        Column("main", "main_cost", NUMBER, lambda r: f"~${r.main_cost:.2f}", 8),
        Column("subagent", "subagent_cost", NUMBER, lambda r: f"~${r.subagent_cost:.2f}", 8),
        Column("loaded", "loaded", NUMBER, lambda r: str(r.loaded), 6),
        Column("used", "used", NUMBER, lambda r: fmt_count(r.used), 4),
        Column("uses", "uses", NUMBER, lambda r: fmt_count(r.uses), 5),
        Column("last loaded", "last_loaded", NUMBER, lambda r: r.day, left=True),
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

    def detail(self, svc, scope: Scope, r) -> list[str]:
        """An MCP server's parts: its instructions, then each tool."""
        if r.kind != "mcp":
            return []
        parts = ([r.instructions] if r.instructions else []) + list(r.tools)
        return ["", format_table(PARTS, parts)]

    def to_json(self, svc, scope: Scope, all_rows: StartupRows, shown: Sequence) -> str:
        return startup_json(all_rows.ledger, shown, scope.period,
                            lambda epoch: svc.local_time(epoch).date().isoformat(),
                            kinds=list(scope.kinds), sort=scope.sort, order=scope.order)

    def notes(self, scope: Scope, all_rows: StartupRows, shown: Sequence) -> list[str]:
        if not all_rows:
            return [f"claude-cost: no startup items in {scope.period.start} to {scope.period.end}"]
        if len(shown) < len(all_rows):
            return [f"claude-cost: showing {len(shown)} of {len(all_rows)} startup items; "
                    "use --top N for more or --all for every one"]
        return []

    def closing_notes(self, all_rows: StartupRows, shown: Sequence) -> list[str]:
        if not shown:
            return []
        return [f"claude-cost: unaccounted tokens {fmt_tokens(all_rows.ledger.unaccounted_median)} per start"]


class PeriodError(ValueError):
    """A bad `--period`/`--since`/`--until` combination or value; the command exits 2."""


def parse_until(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise PeriodError(f"--until must be a date like 2026-10-31, got {text!r}") from None


def check_period_options(noun: str, preset: str | None, since: str | None, until: str | None,
                         verb: str = "list", until_alone: bool = False) -> None:
    """The checks that need no data. `preset` is None when `--period` was not given. A noun whose
    `--until` may stand alone (drains) passes `until_alone`."""
    example = f"claude-cost {noun} {verb} --since 2026-10-01 --until 2026-10-31"
    if preset is not None and (since is not None or until is not None):
        raise PeriodError(f"--period cannot be combined with --since or --until; "
                          f"use one or the other. Example: {example}")
    if until is not None and since is None and not until_alone:
        raise PeriodError(f"--until needs --since. Example: {example}")


def resolve_period_options(preset: str | None, since: str | None, until: str | None,
                           today: date) -> tuple[Period, str]:
    """(Period, label) from the period options: a preset (default if None), or whole local days
    `--since` to `--until` (default today), both ends included, labelled "custom"."""
    if since is None and until is None:
        preset = preset or DEFAULT_PERIOD_MODE
        return resolve_periods(preset, today)[0], preset
    try:
        start = localtime.parse_since(since, today)
    except ValueError:
        raise PeriodError(f"--since must be a date like 2026-10-01 or days like 7d, got {since!r}") from None
    end = parse_until(until) if until is not None else today
    if start > today:
        raise PeriodError(f"--since {start} is after today ({today})")
    try:
        return resolve_periods(CUSTOM_MODE, today, custom=Period(start, end))[0], CUSTOM_MODE
    except ValueError as e:
        raise PeriodError(str(e)) from None


def parse_open_until(until: str | None, today: date) -> date | None:
    """`--until` of a noun counting all time up to it: a date, not after today."""
    end = parse_until(until) if until is not None else None
    if end is not None and end > today:
        raise PeriodError(f"--until {end} is after today ({today}); use a date up to today")
    return end


PARTS = type("Parts", (), {"columns": (
    Column("part", "name", TEXT, lambda p: p.name),
    Column("tokens", "tokens", NUMBER, lambda p: fmt_tokens(p.tokens), 7),
    Column("cost", "cost", NUMBER, lambda p: f"~${p.cost:.2f}", 8))})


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


def open_ended(report: Report, preset: str | None, since: str | None) -> bool:
    """True when a noun that counts all time by default was given no preset and no `--since`: it counts
    everything, up to `--until` if given."""
    return getattr(report, "all_time_default", False) and preset is None and since is None


def _roots(report, selected: Sequence[DataRootInfo]) -> tuple[str, ...]:
    return tuple(r.name for r in selected) if getattr(report, "roots", True) else ()


def _prices_scope(report, model: str, svc, today) -> dict:
    """The Scope fields only `prices` uses: its model, today and that it has no Period line."""
    return {"model": model, "today": today(svc), "dated": False} if getattr(report, "has_model", False) else {}


def run_list(report: Report, *, open_service: Callable[[Any], Any], today: Callable[[Any], date], preset: str | None,
             kinds: tuple[str, ...] | None, sort: str | None, order: str | None, top: int | None,
             as_json: bool, selected: Sequence[DataRootInfo], out, err, show_all: bool = False,
             reporting: Callable[[], Any] = lambda: contextlib.nullcontext(quiet),
             since: str | None = None, until: str | None = None) -> int:
    """`<noun> list`. An unknown sort key exits 2 before anything is read."""
    sort = sort or report.default_sort
    if sort not in sort_keys(report):
        print(f"claude-cost: unknown sort key {sort!r}; choose from {', '.join(sort_keys(report))}", file=err)
        return 2
    col = next(c for c in report.columns if c.name == sort)
    all_time = getattr(report, "all_time", False)
    try:
        if not all_time:
            check_period_options(report.noun, preset, since, until,
                                 until_alone=getattr(report, "all_time_default", False))
        with reporting() as progress:
            svc = open_service(progress)
            end = None
            if open_ended(report, preset, since):
                period, preset = None, "custom" if until is not None else "all time"
                end = parse_open_until(until, today(svc))
            else:
                period, preset = ((None, preset) if all_time
                                  else resolve_period_options(preset, since, until, today(svc)))
            scope = Scope(period, preset, (kinds or report.kinds) if report.kinds else None, report.kinds, sort,
                          order or col.natural, _roots(report, selected), until=end,
                          **_prices_scope(report, "all", svc, today))
            for line in scope.header_lines():
                print(line, file=err)
            all_rows = report.rows(svc, scope, progress)
    except PeriodError as e:
        print(f"claude-cost: {e}", file=err)
        return 2
    rows = sort_rows(report, all_rows, scope.sort, scope.order)
    limit = None if show_all else top or getattr(report, "default_top", None)
    if limit:
        rows = rows[:limit]
    for line in getattr(report, "notes", lambda *a: [])(scope, all_rows, rows):
        print(line, file=err)
    if as_json:
        print(report.to_json(svc, scope, all_rows, rows) if hasattr(report, "to_json")
              else json.dumps([getattr(report, "row_json", dataclasses.asdict)(r) for r in rows], indent=2),
              file=out)
    elif rows or not hasattr(report, "notes"):
        if hasattr(report, "heading"):
            print(report.heading, file=out)
        print(format_table(report, rows), file=out)
        for line in getattr(report, "footer", lambda *a: [])(svc, scope):
            print(line, file=out)
    if not as_json:
        for line in getattr(report, "closing_notes", lambda *a: [])(all_rows, rows):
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


def breakdown_columns(by: str, estimated: bool, names: dict[str, str] | None = None) -> Any:
    """The columns of `show --by`: the split value, then cost, requests and share of the item's cost.
    `names` (Sessions) adds the readable name after the id."""
    return type("Breakdown", (), {"columns": (
        Column(by, "value", TEXT, lambda r: r.value),
        *((Column("name", "name", TEXT, lambda r: names.get(r.value, r.value)),) if names is not None else ()),
        Column("cost", "cost", NUMBER, lambda r: f"{'~' if estimated else ''}${r.cost:.2f}", 10),
        Column("requests", "requests", NUMBER, lambda r: str(r.requests)),
        Column("share", "share", NUMBER, lambda r: f"{r.share:.1%}", 6))})


def run_show(report, item: str, *, open_service: Callable[[Any], Any], today: Callable[[Any], date], preset: str | None,
             as_json: bool, selected: Sequence[DataRootInfo], out, err,
             reporting: Callable[[], Any] = lambda: contextlib.nullcontext(quiet),
             since: str | None = None, until: str | None = None, by: str | None = None) -> int:
    """`<noun> show <item>`: one item as a `field: value` block, plus the noun's detail, or one JSON object.
    With `by`, one row per value of that dimension instead (cost, requests, share)."""
    all_time = getattr(report, "all_time", False)
    try:
        if not all_time:
            check_period_options(report.noun, preset, since, until, "show",
                                 until_alone=getattr(report, "all_time_default", False))
        with reporting() as progress:
            svc = open_service(progress)
            end = None
            if open_ended(report, preset, since):
                period, preset = None, "custom" if until is not None else "all time"
                end = parse_open_until(until, today(svc))
            else:
                period, preset = ((None, preset or DEFAULT_PERIOD_MODE) if all_time
                                  else resolve_period_options(preset, since, until, today(svc)))
            scope = Scope(period, preset, report.kinds or None, report.kinds, None, None,
                          _roots(report, selected), until=end, **_prices_scope(report, item, svc, today))
            for line in scope.header_lines():
                print(line, file=err)
            rows = report.rows(svc, scope, progress)
            found = resolve(item, list(dict.fromkeys(report.ident(r) for r in rows)), report.kinds)
            if not isinstance(found, Miss) and by:
                row = next(r for r in rows if report.ident(r) == found)
                split = (report.split(svc, row, by, progress) if hasattr(report, "split")
                         else svc.item_breakdown(period, found, by, progress, report.noun == "startup"))
                names = svc.session_labels() if by == "session" else None
    except PeriodError as e:
        print(f"claude-cost: {e}", file=err)
        return 2
    if isinstance(found, Miss):
        note = getattr(report, "miss_note", lambda *a: None)(svc, item) if found.exit_code == 1 else None
        print(f"claude-cost: {note or found.message}", file=err)
        return found.exit_code
    if by:
        shown = f"{found[0]}/{found[1]}" if found[0] else found[1]
        if by == "session" and len(split) > explore.ROW_CAP:
            print(f"claude-cost: showing the top {explore.ROW_CAP} of {len(split)} sessions", file=err)
            split = split[:explore.ROW_CAP]
        if as_json:
            print(json.dumps([{by: r.value, **({"name": names.get(r.value, r.value)} if names is not None else {}),
                               "cost": round(r.cost, 4), "requests": r.requests,
                               "share": round(r.share, 4)} for r in split], indent=2), file=out)
        elif split:
            print(format_table(breakdown_columns(by, report.noun == "startup" or found[0] == "mcp", names), split), file=out)
        else:
            when = f"{period.start} to {period.end}" if period else "the period"
            print(f"claude-cost: no spend for {shown} in {when}", file=err)
        return 0
    if getattr(report, "all_rows", False):
        item_rows = [r for r in rows if report.ident(r) == found]
        if as_json:
            print(json.dumps({report.noun: [report.row_json(r) for r in item_rows]}, indent=2), file=out)
        else:
            print(format_table(report, item_rows), file=out)
        return 0
    row = next(r for r in rows if report.ident(r) == found)
    if as_json:
        print(json.dumps(report.item_json(svc, row) if hasattr(report, "item_json")
                         else dataclasses.asdict(row), indent=2), file=out)
        return 0
    for c in report.columns:
        print(f"{c.name}: {c.text(row)}", file=out)
    for line in getattr(report, "detail", lambda *a: [])(svc, scope, row):
        print(line, file=out)
    return 0
