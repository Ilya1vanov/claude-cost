"""Query service: the one interface the web server and CLI use for every number."""
from __future__ import annotations

import bisect
import contextlib
import dataclasses
import json
import sqlite3
import uuid
from dataclasses import dataclass, field
import calendar
from typing import Callable, Collection, Iterable, NamedTuple, Sequence
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from . import cache, computed_results
from . import compact as compact_mod
from . import explore
from . import startup as startup_ledger
from . import findings as findings_mod
from . import pricing, session_filters, session_graph, spotlights, store
from . import timeline_rows as timeline_rows_mod
from .findings import cold_resume as cold_resume_mod
from .localtime import ALL_TIME, Period, local_day, today, zone_in_effect
from .progress import quiet
from .projects import project_display_names, project_paths
from .session_filters import LearnedFigureError, SessionFilters
from .sql import (COMPONENTS, CONTEXT_SQL, COST_SQL, NOT_ADVISOR_SQL, SESSION_ID_SQL,
                  SESSION_JOIN, RUN_IN_BOUNDS_SQL)



@dataclass(frozen=True)
class DaySpend:
    day: date
    cost: float
    requests: int


@dataclass(frozen=True)
class SessionSummary:
    session_id: str  # the logical Session: its earliest transcript's id
    cost: float
    requests: int
    transcripts: tuple[str, ...]  # every transcript grouped into this Session
    # cost/requests above include the Session's Subagents; these are the Subagent part
    subagent_cost: float = 0.0
    subagent_requests: int = 0
    # Side session / Fork link to the parent Session (None = top-level)
    parent_session_id: str | None = None
    link_kind: str | None = None  # "side" | "fork"


@dataclass(frozen=True)
class Activity:
    """What one Session did in one Project: `cost` and `requests` in the Period asked for, `first`
    and `last` Request times (epoch seconds) over the whole store, `first_counted` in that Period."""
    session_id: str
    project: str  # the Project key
    cost: float
    requests: int
    first: float
    last: float
    first_counted: float | None = None  # the first Request `requests` counts; None when it counts none


@dataclass(frozen=True)
class SubagentSummary:
    session_id: str  # the parent logical Session
    agent_id: str
    agent_type: str | None  # None when the metadata file is missing
    is_fork: bool
    tool_use_id: str | None  # id of the parent's Agent tool call (None for forks and nested agents)
    parent_agent_id: str | None  # set on nested Subagents
    description: str | None
    cost: float
    requests: int


@dataclass
class _DayAcc:
    """One Spotlight day while it is being summed."""
    cost: float = 0.0
    by_session: dict = field(default_factory=dict)
    by_run: dict = field(default_factory=dict)  # (session, agent) -> cost
    components: dict = field(default_factory=lambda: {n: 0.0 for n, _ in COMPONENTS})


@dataclass(frozen=True)
class SpotlightSession:
    session_id: str
    label: str
    cost: float  # includes the Session's Subagents
    subagent_cost: float
    requests: int
    joined_as: str  # "Key match" | "Picked" | "Fork" | "Side session of <label>"
    also_in: tuple[str, ...]  # other Spotlights that count this Session fully too
    picked: bool  # a Picked session, also when it joined as Key match
    key_matched: bool  # an Auto-spotlight's Key match: shown as a fixed chip
    removable: bool  # a direct member (picked or Key match): the Remove control applies
    via: str | None = None  # the included Spotlight that brought it in, when it did
    parent_id: str | None = None  # its parent Session when that is in the Spotlight, else None (a root)
    depth: int = 0  # nesting level in the Session tree
    subtree_cost: float = 0.0  # own cost plus every descendant's
    also_in_ids: tuple[str, ...] = ()  # ids of the Spotlights in also_in, same order


@dataclass(frozen=True)
class SessionCandidate:
    """A Session the picker offers for a Spotlight."""
    session_id: str
    label: str
    cost: float
    kind: str | None  # "Fork" | "Side session" | None
    suggested: bool   # an unpicked Fork of a member


@dataclass(frozen=True)
class SpotlightRelated:
    """A Fork of a member that is not counted ("related, excluded")."""
    session_id: str
    label: str
    cost: float
    parent_id: str


@dataclass(frozen=True)
class SubagentDay:
    """A day's Subagent spend in one figure."""
    total: float
    runs: int         # distinct Subagent runs with spend that day
    top_type: str     # the type with the most cost (not the most runs); "unknown" when the type is missing
    all_same: bool    # every run that day has top_type


@dataclass(frozen=True)
class SpotlightDay:
    day: date
    cost: float
    sessions: dict[str, float]    # Session id -> cost that day (Subagents included)
    subagent: SubagentDay | None  # None when no Subagent spend that day
    components: dict[str, float]  # Cost component name -> cost that day


@dataclass(frozen=True)
class SpotlightSubagent:
    session_id: str
    agent_id: str
    agent_type: str | None
    description: str | None
    cost: float


@dataclass(frozen=True)
class SpotlightSummary:
    name: str
    kind: str  # "picked" | "auto"
    total: float  # lifetime cost; Spotlight totals overlap and must never be added together
    requests: int
    sessions: int
    first_activity: date | None
    last_activity: date | None
    includes: int = 0  # how many Spotlights it includes
    id: str = ""  # stable identity (ADR-0004); the name is an editable label
    key: str = ""  # an Auto-spotlight's key, '' for a user-defined Spotlight
    locked: bool = False  # a Locked auto-spotlight: sessions carrying its key are only suggested


@dataclass(frozen=True)
class SpotlightIncluded:
    """An Included spotlight as its includer's page lists it."""
    name: str
    kind: str  # "picked" | "auto"
    cost: float  # that Spotlight's own total
    sessions: int
    id: str = ""


class _SessionAggregate(NamedTuple):
    cost: float  # lifetime
    requests: int
    first: float  # ts of the first and last Request
    last: float
    period_cost: float


class _SpotlightLoad(NamedTuple):
    """What `_details` loads once for all the Spotlights it details."""
    infos: dict[str, spotlights.SessionInfo]
    defs: list[spotlights.Definition]
    member: dict[str, spotlights.Membership]
    agg: dict[str, _SessionAggregate]
    rows: list
    summaries: dict[str, SessionSummary]  # by Session id, the members only
    subagents: list[SubagentSummary]


@dataclass(frozen=True)
class SpotlightRank:
    """A dashboard row: spend inside the Period, next to the lifetime figures."""
    summary: SpotlightSummary
    period_cost: float


@dataclass(frozen=True)
class SpotlightDismissed:
    """A Dismissed session of an Auto-spotlight, listed so it can be restored."""
    session_id: str
    label: str
    cost: float


@dataclass(frozen=True)
class SpotlightSuggested:
    """A Suggested session of an Auto-spotlight: where it carries the key, not counted until accepted."""
    session_id: str
    label: str
    cost: float
    field: str    # "title" | "branch" | "worktree" | "prompt"
    snippet: str


@dataclass(frozen=True)
class SuggestionGroup:
    """Pending suggestions for one key; `spotlight_id` is None while the key has no Auto-spotlight."""
    key: str
    spotlight_id: str | None
    name: str
    suggested: tuple[SpotlightSuggested, ...]


@dataclass(frozen=True)
class SessionSuggestion:
    """A key a Session is suggested for, and where the Session carries it."""
    key: str
    spotlight_id: str | None
    name: str
    field: str
    snippet: str


@dataclass(frozen=True)
class SpotlightDetail:
    summary: SpotlightSummary
    sessions: tuple[SpotlightSession, ...]
    subagents: tuple[SpotlightSubagent, ...]
    related: tuple[SpotlightRelated, ...]
    days: tuple[SpotlightDay, ...]  # lifetime, first to last activity, days without spend included
    components: dict[str, float]  # lifetime cost per Cost component
    picked: tuple[str, ...]
    included: tuple[SpotlightIncluded, ...] = ()
    dismissed: tuple[SpotlightDismissed, ...] = ()
    suggested: tuple[SpotlightSuggested, ...] = ()


@dataclass(frozen=True)
class TimelinePoint:
    message_id: str
    ts: float  # epoch seconds
    model: str
    context_tokens: int  # prompt size: input + cache read + cache writes
    cost: float
    gap_seconds: float | None  # idle time since the previous request (None for the first)
    idle: bool  # gap_seconds > the timeline_idle_gap_seconds threshold
    cache_event: str  # cold | warm | none (a Cold write is marked)
    cold_resume: bool = False  # Cold resume per its configured thresholds
    threshold: int | None = None  # Compact threshold of this request's model (None: unknown)
    effort: str = ""  # Effort the request was made with ("" when not recorded)


@dataclass(frozen=True)
class ModelEffort:
    """One model + Effort combination a timeline's requests used."""
    model: str
    effort: str  # "" when not recorded
    requests: int
    cost: float


@dataclass(frozen=True)
class CompactionMark:
    ts: float
    trigger: str  # manual | auto
    pre_tokens: int
    post_tokens: int
    before_index: int  # number of timeline points before the compaction
    threshold: int | None = None  # Compact threshold of the model it ran on
    late: bool = False  # Late compact: came after a request above the threshold


@dataclass(frozen=True)
class SettingChange:
    """A request whose model or Effort differs from the previous request's in its Stream."""
    before_index: int  # index of the request it happens before
    ts: float  # that request's time
    from_model: str
    from_effort: str  # "" when not recorded
    to_model: str
    to_effort: str


@dataclass(frozen=True)
class SubagentLaunch:
    agent_id: str
    agent_type: str | None
    description: str | None
    is_fork: bool
    ts: float  # its first request
    before_index: int
    cost: float
    requests: int  # its own timeline: SessionTimeline(session_id, agent_id=agent_id)


@dataclass(frozen=True)
class SideSessionMark:
    session_id: str  # the Side session's own timeline
    ts: float
    before_index: int
    cost: float
    requests: int
    kind: str = "side"  # "side" | "fork"


@dataclass(frozen=True)
class AdvisorCall:
    """An Advisor call on a timeline: model and cost only, it is not a point of the Stream."""
    message_id: str
    parent_message_id: str
    ts: float  # of its parent request
    model: str
    cost: float


@dataclass(frozen=True)
class SessionTimeline:
    """How a Session's (or one Subagent's) cost built up, request by request."""
    session_id: str
    agent_id: str | None  # set for a Subagent's timeline
    cost: float  # of the requests on this timeline
    points: tuple[TimelinePoint, ...]
    compactions: tuple[CompactionMark, ...]
    subagents: tuple[SubagentLaunch, ...]  # launched from this timeline (direct children)
    side_sessions: tuple[SideSessionMark, ...]
    parent_session_id: str | None = None  # of a Side session / Fork
    link_kind: str | None = None
    # Session timeline only: the Session with all its Subagents, as Top sessions counts it
    total_cost: float | None = None
    total_requests: int | None = None
    subagent_cost: float = 0.0
    setting_changes: tuple[SettingChange, ...] = ()
    advisor_calls: tuple[AdvisorCall, ...] = ()  # in `cost`, not in `points`
    # The Timeline: rows (tagged by `kind`) in time order. Read from the transcripts, so only
    # filled when asked for (`session_timeline(with_rows=True)`).
    rows: tuple[timeline_rows_mod.Row, ...] = ()

    @property
    def requests(self) -> int:
        """Requests behind `cost`: the points plus the Advisor calls."""
        return len(self.points) + len(self.advisor_calls)

    @property
    def combinations(self) -> tuple[ModelEffort, ...]:
        """The model + Effort combinations of this timeline's own requests and Advisor calls, in order of first use."""
        requests: dict[tuple[str, str], int] = {}
        costs: dict[tuple[str, str], float] = {}
        for p in self.points:
            key = (p.model, p.effort)
            requests[key] = requests.get(key, 0) + 1
            costs[key] = costs.get(key, 0.0) + p.cost
        for a in self.advisor_calls:  # the advisor's own model, effort not recorded
            key = (a.model, "")
            requests[key] = requests.get(key, 0) + 1
            costs[key] = costs.get(key, 0.0) + a.cost
        return tuple(ModelEffort(m, e, requests[m, e], costs[m, e]) for m, e in requests)

    @property
    def sequence(self) -> tuple[tuple[str, TimelinePoint | CompactionMark], ...]:
        """(kind, item) pairs, kind "request" or "compaction": the requests with each
        compaction placed where it happened, in time order."""
        out: list[tuple[str, TimelinePoint | CompactionMark]] = []
        pending = list(self.compactions)
        for i, p in enumerate(self.points):
            while pending and pending[0].before_index <= i:
                out.append(("compaction", pending.pop(0)))
            out.append(("request", p))
        return tuple(out + [("compaction", c) for c in pending])


CONCURRENCY_SLOT_SECONDS = 5 * 60  # the clock-aligned slot Concurrency is counted in
PERIOD_MODES = ("last7", "week", "month")
DEFAULT_PERIOD_MODE = PERIOD_MODES[0]
CUSTOM_MODE = "custom"


@dataclass(frozen=True)
class ComponentSpend:
    name: str
    current: float
    baseline: float
    current_per_turn: float | None = None  # None when the period has no Turns
    baseline_per_turn: float | None = None


@dataclass(frozen=True)
class Usage:
    """What a Period used: Sessions with spend, Turns the user typed, Requests billed and the
    Subagent runs among them."""
    sessions: int
    turns: int | None  # None when the period starts before Turn coverage (pruned transcripts)
    requests: int
    subagents: int = 0  # distinct Subagent runs with requests, nested ones included
    # Concurrency: Sessions active per 5-minute slot, over slots with at least one active Session
    # (a Subagent's request counts for its Session). None when the period has no requests.
    avg_concurrency: float | None = None
    peak_concurrency: int | None = None
    sessions_with_subagents: int = 0  # distinct Sessions with at least one Subagent request

    @property
    def share_sessions_with_subagents(self) -> float | None:
        """Sessions with Subagents ÷ Sessions; None without Sessions."""
        return self.sessions_with_subagents / self.sessions if self.sessions else None

    @property
    def subagents_per_session(self) -> float | None:
        """Subagents ÷ Sessions, the same two counts as the strip; None without Sessions."""
        return self.subagents / self.sessions if self.sessions else None


@dataclass(frozen=True)
class RankedSpend:
    key: str  # Session id or project name
    cost: float
    requests: int
    # Top sessions only: the Session's label, its Subagents (included in cost) and the Side
    # sessions / Forks started from it (not included)
    label: str = ""
    subagents: int = 0
    subagent_cost: float = 0.0
    side_sessions: int = 0
    forks: int = 0


@dataclass(frozen=True)
class SkillSpend:
    """One Skill's row of the top-skills query (the Dashboard card)."""
    skill: str
    cost: float
    requests: int
    share: float  # cost / the Period's total spend, requests without a Skill included
    invocations: int
    avg_per_invocation: float | None  # None when there were no invocations


@dataclass(frozen=True)
class ExtensionSpend:
    """One Extension's row of the top-extensions query (the Dashboard card, Explore,
    `claude-cost extensions list`)."""
    kind: str  # "skill" or "agent"
    name: str
    cost: float
    requests: int
    share: float  # cost / the Period's total spend
    invocations: int
    avg_per_invocation: float | None  # None when there were no invocations


EXTENSION_KINDS = explore.EXTENSION_KINDS


@dataclass(frozen=True)
class PeriodComparison:
    mode: str
    current: Period
    baseline: Period  # same number of elapsed days as `current` (clamped to the month length)
    partial: bool  # the current calendar period has not finished yet
    elapsed_days: int
    period_days: int  # length of the full current period
    current_cost: float
    baseline_cost: float
    components: tuple[ComponentSpend, ...]
    top_sessions: tuple[RankedSpend, ...]
    top_projects: tuple[RankedSpend, ...]
    usage_current: Usage = Usage(0, 0, 0)
    usage_baseline: Usage = Usage(0, 0, 0)

    @property
    def delta_cost(self) -> float:
        return self.current_cost - self.baseline_cost

    @property
    def delta_pct(self) -> float | None:
        """None when the baseline is zero (a percentage is undefined)."""
        return self.delta_cost / self.baseline_cost * 100 if self.baseline_cost else None


@dataclass(frozen=True)
class CacheSession:
    """A Session's Cache loss in a Period; its Subagents' requests count toward it."""
    session_id: str
    label: str
    cache_loss: float
    cost: float  # the Session's Cost in the Period
    share: float | None  # cache_loss / cost (None if no Cost)


TOP_CACHE_SESSIONS = 5


@dataclass(frozen=True)
class CacheStats:
    """Cache behaviour over one Period. Costs are $; hit ratio is by tokens (None if no tokens)."""
    hit_ratio: float | None  # cache read / (cache read + cache write + uncached input)
    cold_cost: float
    warm_cost: float
    write_5m_cost: float
    write_1h_cost: float
    rebuilds: int  # requests whose write was Cold
    cache_loss: float = 0.0  # $ Cold writes cost beyond reading the same tokens
    cache_loss_share: float | None = None  # cache_loss / the Period's total Cost (None if no Cost)
    top_sessions: tuple[CacheSession, ...] = ()  # the top TOP_CACHE_SESSIONS by Cache loss; none with no Cold writes


@dataclass(frozen=True)
class CacheCard:
    mode: str
    current: CacheStats
    baseline: CacheStats

    def _delta(self, field: str) -> float | None:
        a, b = getattr(self.current, field), getattr(self.baseline, field)
        return None if a is None or b is None else a - b

    @property
    def delta_hit_ratio(self) -> float | None:
        return self._delta("hit_ratio")

    @property
    def delta_cache_loss_share(self) -> float | None:
        return self._delta("cache_loss_share")


@dataclass(frozen=True)
class CacheEventSpend:
    event: str  # "cold write" | "warm write" | "cache read"
    cost: float
    tokens: int
    requests: int


COMPARISON_MODES = ("week", "month")


@dataclass(frozen=True)
class ComparisonEntry:
    period: Period  # the full calendar period
    cost: float
    daily: list[float]  # cost per day of period; stops at today for a period still running
    partial: bool
    delta_cost: float  # vs the Baseline (0 for the Baseline itself)
    delta_pct: float | None  # None when the Baseline cost is zero


@dataclass(frozen=True)
class Comparison:
    mode: str
    baseline: date  # start of the Baseline period
    entries: tuple[ComparisonEntry, ...]  # earliest first
    day_count: int  # length of the longest selected period (the chart's x axis)


def calendar_period(mode: str, start: date) -> Period:
    """The full calendar week (Monday start) or month beginning at `start`."""
    if mode == "week" and start.weekday() == 0:
        return Period(start, start + timedelta(6))
    if mode == "month" and start.day == 1:
        return Period(start, start.replace(day=calendar.monthrange(start.year, start.month)[1]))
    raise ValueError(f"{start} is not the start of a {mode}")


def resolve_periods(mode: str, today: date, include_today: bool = True,
                    custom: Period | None = None) -> tuple[Period, Period, int]:
    """(current, baseline, full period length). Partial calendar periods compare on equal elapsed days.

    `custom` (required for mode "custom") is a run of whole local days: its Baseline is the run of
    the same length just before it, and it is never partial."""
    if mode == CUSTOM_MODE:
        if custom is None:
            raise ValueError("custom period needs start and end dates")
        if custom.end < custom.start:
            raise ValueError(f"custom period ends ({custom.end}) before it starts ({custom.start})")
        if custom.start > today:
            raise ValueError(f"custom period starts ({custom.start}) after today ({today})")
        if custom.end > today:
            raise ValueError(f"custom period ends ({custom.end}) after today ({today})")
        n = custom.days
        return custom, Period(custom.start - timedelta(n), custom.start - timedelta(1)), n
    if mode == "last7":
        end = today if include_today else today - timedelta(days=1)
        return Period(end - timedelta(6), end), Period(end - timedelta(13), end - timedelta(7)), 7
    if mode == "week":
        start = today - timedelta(days=today.weekday())  # Monday
        prev = start - timedelta(days=7)
        elapsed = (today - start).days
        return Period(start, today), Period(prev, prev + timedelta(elapsed)), 7
    if mode == "month":
        start = today.replace(day=1)
        prev = (start - timedelta(days=1)).replace(day=1)
        prev_end = min(prev + timedelta(today.day - 1), (start - timedelta(days=1)))
        return Period(start, today), Period(prev, prev_end), calendar.monthrange(today.year, today.month)[1]
    raise ValueError(f"unknown period mode {mode!r}; expected one of {PERIOD_MODES}")


@dataclass(frozen=True)
class PriceRow:
    model: str  # model-name prefix
    effective_from: date
    input: float  # $ per million tokens
    output: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    tier_note: str  # e.g. "x2.0 above 100000 prompt tokens", "" when flat
    source: str  # "default" or "config"


@dataclass
class _TimelineData:
    """A Session's requests, Advisor calls, compactions, Subagents and linked Sessions, loaded
    once: its Timeline and each Subagent's are built from it without more queries."""
    session_id: str
    stems: list[str]
    requests: dict[str | None, list]  # agent id (None: the Session's own) -> rows, in time order
    advisors: dict[str | None, tuple[AdvisorCall, ...]]
    compactions: list
    starts: list[tuple[SubagentSummary, float]]  # each Subagent with its first request
    children: list[tuple[SessionSummary, float]]  # Side sessions and Forks, with first requests
    parent: SessionSummary | None
    analysis: compact_mod.CompactAnalysis


class QueryService:
    def __init__(self, conn: sqlite3.Connection, timezone: str | None = None,
                 price_table: dict | None = None, thresholds: dict[str, int] | None = None,
                 key_pattern: str | None = None,
                 compare_model: str = findings_mod.DEFAULT_COMPARE_MODEL,
                 roots: Sequence[str | Path] | None = None,
                 filters: SessionFilters = SessionFilters()):
        """`roots` is the root selection: the Data root paths to count; None means all. `filters`
        are the Session filters, with logical Session ids and Project keys.

        Both are fixed here: they shadow `requests` with temp views of only the counted rows (and
        likewise the stem-keyed tables), so every query on this connection (spend, Breakdowns,
        Comparison) reads them and none can leave them out. The views live as long as the connection.
        A root selection narrows the learned figures too; a service with Session filters raises
        `LearnedFigureError` on reading one (ADR-0021).
        """
        self._conn = conn
        self._batch = False
        self._scoped = roots is not None
        self._roots = None if roots is None else tuple(sorted(str(r) for r in roots))
        self._filters = filters
        self._graph: session_graph.SessionGraph | None = None
        self._tz: tzinfo | None = ZoneInfo(timezone) if timezone else None
        stems, sessions = None, None if filters.sessions is None else set(filters.sessions)
        if filters.started_since is not None:  # read before anything is narrowed to the Sessions
            started = self._started_since(filters.started_since)
            sessions = started if sessions is None else sessions & started
        if sessions is not None:  # a transcript merged into another Session stays out
            stems = sorted({t for s in sessions for t in self.graph.transcripts(s)
                            if self.graph.session_of(t) == s})
        projects = None if filters.projects is None else [p.key for p in filters.projects]
        session_filters.create_views(conn, roots, stems, projects)
        self._compare_model = compare_model
        self._thresholds = thresholds or {}
        self._key_pattern = key_pattern
        self._table = pricing.PRICE_TABLE if price_table is None else price_table
        self._infos: dict[str, spotlights.SessionInfo] | None = None
        self._hits: dict[str, dict[str, list[spotlights.KeyHit]]] | None = None
        self._carriers: dict[str, list[tuple[str, spotlights.KeyHit]]] | None = None

    def _started_since(self, start: date) -> set[str]:
        """The logical ids of the Sessions whose first Request in the selected Data roots, over all
        their transcripts and Subagents, is not before `start`. Read before the views exist."""
        roots = self._roots
        where = "" if roots is None else f"WHERE r.data_root IN ({','.join('?' * len(roots))}) "
        lo = Period.of(start, date.max).bounds(self._tz)[0]
        return {r["sid"] for r in self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid FROM requests r {SESSION_JOIN} {where}"
            "GROUP BY sid HAVING MIN(r.ts_epoch) >= ?", (*(roots or ()), lo))}

    @property
    def graph(self) -> session_graph.SessionGraph:
        """The session graph, loaded on first use and kept for the life of the service."""
        if self._graph is None:
            self._graph = session_graph.load(self._conn)
        return self._graph

    def _forget(self) -> None:
        """Drop what this service keeps of the data it read, so that the next read sees it as it is now."""
        self._graph = self._infos = self._hits = self._carriers = None

    def close(self) -> None:
        self._conn.close()

    def local_time(self, epoch: float) -> datetime:
        """An epoch timestamp as an aware datetime in the configured time zone."""
        return datetime.fromtimestamp(epoch, self._tz).astimezone(self._tz)

    def _local_day(self, epoch: float) -> date:
        return local_day(epoch, self._tz)

    @staticmethod
    def _filter(surface: str | None) -> tuple[str, list]:
        """WHERE clause (over `requests r`) for the Surface filter."""
        where, args = [], []
        if surface is not None:
            where.append("r.message_id IN (SELECT message_id FROM request_surface WHERE surface = ?)")
            args.append(surface)
        return (" WHERE " + " AND ".join(where)) if where else "", args

    def _narrowed(self, where: str, args: list, sessions: list[str] | None) -> tuple[str, list]:
        """`where` narrowed to `sessions`: on their transcripts (so the index on the Session is
        used) and on the logical Session (a transcript merged into another Session stays out)."""
        if sessions is None:
            return where, args
        stems = sorted({t for s in sessions for t in self.graph.transcripts(s)})
        cond = ("r.session_id IN (SELECT value FROM json_each(?)) "  # one variable, however many ids
                f"AND {SESSION_ID_SQL} IN (SELECT value FROM json_each(?))")
        return where + (" AND " if where else " WHERE ") + cond, [*args, json.dumps(stems), json.dumps(list(sessions))]

    def daily_spend(self, start: date, end: date, surface: str | None = None) -> list[DaySpend]:
        """Cost per local day for start..end inclusive; days without requests are zero.

        `surface` ("CLI", "Desktop", "SDK") restricts the requests counted.
        """
        totals: dict[date, list] = {}
        where, args = self._filter(surface)
        where += (" AND " if where else " WHERE ") + "r.ts_epoch >= ? AND r.ts_epoch < ?"
        for row in self._conn.execute(
                f"SELECT r.ts_epoch, {COST_SQL} AS cost FROM requests r{where}",
                [*args, *self._bounds(Period(start, end))]):
            t = totals.setdefault(self._local_day(row["ts_epoch"]), [0.0, 0])
            t[0] += row["cost"]
            t[1] += 1
        days = (end - start).days + 1
        return [DaySpend(d, *totals.get(d, (0.0, 0)))
                for d in (start + timedelta(n) for n in range(days))]

    def last_ingest_epoch(self) -> float | None:
        """When the store was last refreshed (epoch seconds), None if never."""
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = 'last_ingest_epoch'").fetchone()
        return float(row["value"]) if row else None

    def session_summaries(self, surface: str | None = None,
                          sessions: list[str] | None = None) -> list[SessionSummary]:
        """One row per Session (logical conversation), oldest first.

        Costs include the Session's Subagents. Side sessions and Forks carry their Parent
        session's id, from the Desktop store or copied history; everything else is top-level.
        `sessions` restricts the rows to those Sessions.
        """
        where, args = self._narrowed(*self._filter(surface), sessions)
        rows = self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid, "
            f"SUM({COST_SQL}) AS cost, COUNT(*) AS n, MIN(r.ts_epoch) AS first, "
            f"SUM(CASE WHEN a.agent_id IS NOT NULL THEN {COST_SQL} ELSE 0 END) AS sub_cost, "
            f"SUM(a.agent_id IS NOT NULL) AS sub_n "
            f"FROM requests r {SESSION_JOIN} "
            f"LEFT JOIN request_surface a ON a.message_id = r.message_id{where} "
            "GROUP BY sid ORDER BY first, sid", args).fetchall()
        graph = self.graph
        return [SessionSummary(r["sid"], r["cost"], r["n"], tuple(graph.transcripts(r["sid"])),
                               r["sub_cost"], r["sub_n"] or 0,
                               *(graph.link(r["sid"]) or (None, None))) for r in rows]

    def subagent_summaries(self, surface: str | None = None,
                           sessions: list[str] | None = None) -> list[SubagentSummary]:
        """One row per Subagent that made requests, with its own cost, oldest first.
        `sessions` restricts the rows to those Sessions' Subagents."""
        where, args = self._narrowed(*self._filter(surface), sessions)
        rows = self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid, a.agent_id AS agent_id, "
            "s.agent_type, COALESCE(s.is_fork, 0) AS is_fork, s.tool_use_id, s.parent_agent_id, "
            f"s.description, SUM({COST_SQL}) AS cost, COUNT(*) AS n, MIN(r.ts_epoch) AS first "
            f"FROM requests r JOIN request_surface a ON a.message_id = r.message_id "
            f"{SESSION_JOIN} "
            "LEFT JOIN (SELECT f.file_stem AS stem, sf.agent_id, MAX(sf.agent_type) AS agent_type, "
            "MAX(sf.is_fork) AS is_fork, MAX(sf.tool_use_id) AS tool_use_id, "
            "MAX(sf.parent_agent_id) AS parent_agent_id, MAX(sf.description) AS description "
            "FROM subagent_files sf CROSS JOIN ingest_files f ON f.path = sf.path "  # see sql.AGENT_TYPES_SQL
            "GROUP BY f.file_stem, sf.agent_id) s ON s.stem = r.session_id AND s.agent_id = a.agent_id "
            f"{where}{' AND' if where else ' WHERE'} a.agent_id IS NOT NULL "
            "GROUP BY r.session_id, a.agent_id ORDER BY first, sid, a.agent_id", args).fetchall()
        return [SubagentSummary(r["sid"], r["agent_id"], r["agent_type"], bool(r["is_fork"]),
                                r["tool_use_id"], r["parent_agent_id"], r["description"],
                                r["cost"], r["n"]) for r in rows]

    def compact_thresholds(self, progress: Callable[[str, float | None], None] = quiet
                           ) -> compact_mod.CompactAnalysis:
        """Compact threshold per model (global fallback), with cost-vs-T curve and payback.
        Learned on first read and kept as a Computed result, per root selection, prices and
        compact settings."""
        session_filters.require_unfiltered(self._conn)
        min_sample, step = self._threshold("compact_min_sample"), self._threshold("compact_step")
        inputs = {"roots": self._roots, "analysis": compact_mod.key(self._table, min_sample, step)}
        def learn():
            progress("Learning Compact thresholds", None)
            return compact_mod.analyze(self._conn, self._table, min_sample, step)
        return computed_results.fetch(self._conn, self._computed_key("compact_thresholds", [], inputs), learn)

    def _computed(self, method: str, args: list, compute: Callable):
        """The computed result of this query, or `compute()` stored for the next one."""
        return computed_results.fetch(self._conn, self._computed_key(method, args), compute)

    def _computed_key(self, method: str, args: list, inputs: dict | None = None) -> str:
        return computed_results.key(method, args, inputs or self._computed_inputs())

    def _computed_inputs(self) -> dict:
        """What a computed result depends on besides the data and its own arguments, for its key;
        Spotlights and `top_n` are not among it."""
        return {"roots": self._roots, "filters": dataclasses.asdict(self._filters), "zone": zone_in_effect(self._tz),
                "prices": pricing.fingerprint(self._table), "compare": self._compare_model,
                "thresholds": {n: self._threshold(n) for n in findings_mod.all_thresholds()}}

    def _threshold(self, name: str) -> int:
        return self._thresholds.get(name, findings_mod.all_thresholds()[name].default)

    def stale_after_seconds(self) -> int:
        """How old the last ingest may be before a page load re-ingests (config)."""
        return self._threshold("refresh_stale_seconds")

    def session_timeline(self, session_id: str, agent_id: str | None = None,
                         with_rows: bool = False) -> SessionTimeline | None:
        """Timeline of a Session's own requests (its Subagents are separate, marked as launches),
        or of one Subagent with `agent_id`. None when the Session or Subagent is unknown.
        `with_rows` also reads the transcripts for the Timeline rows (ADR 0005).
        Everything the Timeline and its Subagents' parts need is loaded once, so the queries
        do not depend on the number of Subagents."""
        data = self._timeline_data(session_id, agent_id)
        if data is None:
            return None
        timeline = self._timeline_of(data, agent_id)
        if timeline is None or not with_rows:
            return timeline
        stems = data.stems
        main_paths = [] if agent_id else self._main_paths(stems)
        content, prompts = timeline_rows_mod.read_content(
            self._copies(self._tree_message_ids(data, agent_id)), main_paths)
        return dataclasses.replace(
            timeline, rows=self._timeline_rows(timeline, data, main_paths, content, prompts))

    def _timeline_data(self, session_id: str, agent_id: str | None) -> _TimelineData | None:
        """What the Session's Timeline, and the Timelines of all its Subagents, are built from;
        None, before anything else is read, when `agent_id` has no requests in the Session."""
        stems = self.graph.transcripts(session_id)
        marks = ",".join("?" * len(stems))
        requests: dict[str | None, list] = {}
        advisors: dict[str | None, list[AdvisorCall]] = {}
        for r in self._conn.execute(
                f"SELECT r.message_id, r.ts_epoch, r.model, r.is_advisor, a.agent_id AS agent_id, "
                f"{CONTEXT_SQL} AS ctx, {COST_SQL} AS cost, COALESCE(c.event, 'none') AS event, "
                "COALESCE(d.effort, '') AS effort "
                f"FROM requests r {SESSION_JOIN} "
                "LEFT JOIN request_dims d ON d.message_id = r.message_id "
                "LEFT JOIN request_surface a ON a.message_id = r.message_id "
                "LEFT JOIN request_cache c ON c.message_id = r.message_id "
                f"WHERE r.session_id IN ({marks}) AND {SESSION_ID_SQL} = ? "
                "ORDER BY r.ts_epoch, r.message_id", (*stems, session_id)):
            if r["is_advisor"]:
                advisors.setdefault(r["agent_id"], []).append(AdvisorCall(
                    r["message_id"], r["message_id"].rsplit("#advisor-", 1)[0],
                    r["ts_epoch"], r["model"], r["cost"]))
            else:
                requests.setdefault(r["agent_id"], []).append(r)
        if not requests.get(agent_id):
            return None
        starts = [(a, requests[a.agent_id][0]["ts_epoch"])
                  for a in self.subagent_summaries(sessions=[session_id])
                  if a.agent_id in requests]
        child_ids = self.graph.children(session_id)
        children = set(child_ids)
        summaries = self.session_summaries(sessions=[session_id, *child_ids])
        firsts = self._first_timestamps(child_ids)
        return _TimelineData(
            session_id, stems, requests,
            {k: tuple(sorted(v, key=lambda c: (c.ts, c.parent_message_id,
                                               int(c.message_id.rsplit("-", 1)[1]))))
             for k, v in advisors.items()},
            self._conn.execute(f"SELECT * FROM compactions WHERE stem IN ({marks}) "
                               "ORDER BY ts_epoch, uuid", stems).fetchall(),
            starts, [(s, firsts[s.session_id]) for s in summaries
                     if s.session_id in children and s.session_id in firsts],
            next((s for s in summaries if s.session_id == session_id), None),
            self.compact_thresholds())

    def _timeline_of(self, data: _TimelineData, agent_id: str | None) -> SessionTimeline | None:
        """The Timeline of the Session (`agent_id` None) or of one of its Subagents, from `data`."""
        session_id = data.session_id
        rows = data.requests.get(agent_id)
        if not rows:
            return None
        idle_gap = self._threshold("timeline_idle_gap_seconds")
        cold_idle = self._threshold("cold_resume_idle_minutes")
        cold_ctx = self._threshold("cold_resume_min_context")
        points, prev = [], None
        for r in rows:
            gap = None if prev is None else r["ts_epoch"] - prev
            prev = r["ts_epoch"]
            points.append(TimelinePoint(
                r["message_id"], r["ts_epoch"], r["model"], r["ctx"], r["cost"], gap,
                gap is not None and gap > idle_gap, r["event"],
                cold_resume_mod.is_cold_resume(r["event"], gap, r["ctx"], cold_idle, cold_ctx),
                effort=r["effort"]))
        advisors = data.advisors.get(agent_id, ())
        analysis = data.analysis

        def threshold(model: str) -> int | None:
            t = analysis.for_model(model)
            return t.threshold if t else None
        points = [dataclasses.replace(p, threshold=threshold(p.model)) for p in points]
        times = [p.ts for p in points]

        def index(ts: float) -> int:
            return sum(1 for t in times if t < ts)

        compactions = tuple(self._mark(c, index(c["ts_epoch"]), points)
                            for c in data.compactions) if agent_id is None else ()
        launches = tuple(
            SubagentLaunch(a.agent_id, a.agent_type, a.description, a.is_fork, first, index(first),
                           a.cost, a.requests)
            for a, first in data.starts if a.parent_agent_id == agent_id)
        sides = tuple(SideSessionMark(s.session_id, first, index(first), s.cost, s.requests,
                                      s.link_kind)
                      for s, first in data.children) if agent_id is None else ()
        parent = data.parent
        return SessionTimeline(
            session_id, agent_id, sum(p.cost for p in points) + sum(a.cost for a in advisors),
            tuple(points), compactions, launches,
            sides, parent.parent_session_id if parent and agent_id is None else None,
            parent.link_kind if parent and agent_id is None else None,
            *((parent.cost, parent.requests, parent.subagent_cost)
              if parent and agent_id is None else ()),
            setting_changes=self._setting_changes(points), advisor_calls=advisors)

    def _first_timestamps(self, session_ids: list[str]) -> dict[str, float]:
        """Each Session's first request of its own (not a Subagent's), by Session id."""
        if not session_ids:
            return {}
        stems = sorted({t for s in session_ids for t in self.graph.transcripts(s)})
        return {r["sid"]: r["first"] for r in self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid, MIN(r.ts_epoch) AS first FROM requests r {SESSION_JOIN} "
            "LEFT JOIN request_surface a ON a.message_id = r.message_id "
            f"WHERE {NOT_ADVISOR_SQL} AND a.agent_id IS NULL "
            f"AND r.session_id IN ({','.join('?' * len(stems))}) "
            f"AND {SESSION_ID_SQL} IN ({','.join('?' * len(session_ids))}) GROUP BY sid",
            (*stems, *session_ids))}

    def _main_paths(self, stems: list[str]) -> list[str]:
        """The Session's own transcripts (not its Subagents')."""
        return [r["path"] for r in self._conn.execute(
            f"SELECT path FROM ingest_files WHERE file_stem IN ({','.join('?' * len(stems))}) "
            "AND path NOT IN (SELECT path FROM subagent_files) ORDER BY path", stems)]

    def _copies(self, ids: list[str]) -> dict[str, list[str]]:
        """Message id -> the transcript paths holding it, best copy first."""
        copies: dict[str, list[str]] = {}
        for i in range(0, len(ids), 500):  # stay under SQLite's variable limit
            chunk = ids[i:i + 500]
            for c in self._conn.execute(
                    "SELECT message_id, path FROM request_copies "
                    f"WHERE message_id IN ({','.join('?' * len(chunk))}) "
                    "ORDER BY is_copy, path", chunk):
                copies.setdefault(c["message_id"], []).append(c["path"])
        return copies

    @staticmethod
    def _tree_message_ids(data: _TimelineData, agent_id: str | None) -> list[str]:
        """The message ids of the Timeline's requests and of every Subagent under it, so one
        Timeline request reads each transcript once (ADR 0005)."""
        parent = {a.agent_id: a.parent_agent_id for a, _ in data.starts}

        def under(agent: str | None) -> bool:
            while agent is not None and agent != agent_id:
                agent = parent.get(agent)
            return agent_id is None or agent == agent_id
        return [r["message_id"] for agent, rows in data.requests.items() if under(agent)
                for r in rows]

    def _timeline_rows(self, t: SessionTimeline, data: _TimelineData, main_paths: list[str],
                       content: dict[str, timeline_rows_mod.Content],
                       prompts: list[timeline_rows_mod.PromptRow]) -> tuple:
        """Prompt and request rows: each request with its content, each prompt before the
        requests it answers. Prompts are the Session's own; a Subagent's stream has none."""
        requests = [
            timeline_rows_mod.RequestRow(
                p.ts, p.message_id, p.model, p.effort,
                content[p.message_id].text if p.message_id in content else "",
                content[p.message_id].tools if p.message_id in content else (),
                p.context_tokens, p.cost, p.gap_seconds, p.idle,
                p.cache_event == cache.COLD, p.cold_resume,
                p.threshold is not None and p.context_tokens > p.threshold, p.threshold,
                p.message_id in content)
            for p in t.points]
        requests += [timeline_rows_mod.AdvisorCallRow(a.ts, a.parent_message_id, a.model, a.cost)
                     for a in t.advisor_calls]
        events = self._event_rows(t, data.stems, main_paths)
        subagents = self._subagent_rows(t, data, content)
        return tuple(sorted([*prompts, *requests, *events, *subagents],
                            key=timeline_rows_mod.row_order))

    def _event_rows(self, t: SessionTimeline, stems: list[str], main_paths: list[str]) -> list:
        """Event rows from the timeline's marks. The Fork's opening row is the Session's own."""
        out: list = [timeline_rows_mod.SettingChangeRow(
            c.ts, c.from_model, c.from_effort, c.to_model, c.to_effort) for c in t.setting_changes]
        if t.compactions:  # the same rows, in the same order, as the compactions' query
            uuids = [r["uuid"] for r in self._conn.execute(
                f"SELECT uuid FROM compactions WHERE stem IN ({','.join('?' * len(stems))}) "
                "ORDER BY ts_epoch, uuid", stems)]
            summaries = timeline_rows_mod.read_summaries(main_paths, set(uuids))
            out += [timeline_rows_mod.CompactionRow(
                c.ts, c.trigger, c.pre_tokens, c.post_tokens, c.late, summaries.get(u, ""))
                for c, u in zip(t.compactions, uuids)]
        out += [timeline_rows_mod.IdleGapRow(prev.ts, p.gap_seconds)
                for prev, p in zip(t.points, t.points[1:]) if p.idle]
        labels = self.session_labels() if t.side_sessions or t.parent_session_id else {}
        out += [timeline_rows_mod.ChildSessionRow(
            self._fork_point(s.session_id, s.ts) if s.kind == "fork" else s.ts, s.session_id,
            labels.get(s.session_id, s.session_id), s.kind, s.requests, s.cost)
            for s in t.side_sessions]
        if t.link_kind == "fork" and t.points:
            out.append(timeline_rows_mod.ForkedFromRow(
                self._fork_point(t.session_id, t.points[0].ts), t.parent_session_id,
                labels.get(t.parent_session_id, t.parent_session_id)))
        return out

    def _fork_point(self, session_id: str, first_own: float) -> float:
        """Where a Fork left its Parent session: the last request of the copied history in its
        transcripts; `first_own` (its first own request) when it holds no copies (a Desktop link)."""
        stems = self.graph.transcripts(session_id)
        last = self._conn.execute(
            "SELECT MAX(c.ts_epoch) FROM request_copies c JOIN ingest_files f ON f.path = c.path "
            f"WHERE c.is_copy = 1 AND f.file_stem IN ({','.join('?' * len(stems))}) "
            "AND c.path NOT IN (SELECT path FROM subagent_files)", stems).fetchone()[0]
        return first_own if last is None else last

    def _subagent_rows(self, t: SessionTimeline, data: _TimelineData,
                       content: dict[str, timeline_rows_mod.Content]
                       ) -> list[timeline_rows_mod.SubagentRow]:
        """One block per direct child launch, holding the child's own rows (so nested Subagents
        resolve through the parent agent link, recursively), from the content already read."""
        blocks = []
        for a in t.subagents:
            child = self._timeline_of(data, a.agent_id)
            if child is None or not child.points:
                continue
            first = child.points[0]
            blocks.append(timeline_rows_mod.SubagentRow(
                a.ts, a.agent_id, a.agent_type, a.description, a.is_fork, first.model, first.effort,
                a.requests, max(p.context_tokens for p in child.points), a.cost,
                self._timeline_rows(child, data, [], content, [])))
        return blocks

    @staticmethod
    def _setting_changes(points: list[TimelinePoint]) -> tuple[SettingChange, ...]:
        """Model changes, and Effort changes between two recorded Efforts; both at once is one."""
        return tuple(
            SettingChange(i, b.ts, a.model, a.effort, b.model, b.effort)
            for i, (a, b) in enumerate(zip(points, points[1:]), 1)
            if a.model != b.model or (a.effort and b.effort and a.effort != b.effort))

    @staticmethod
    def _mark(c, before: int, points: list[TimelinePoint]) -> CompactionMark:
        prev = points[before - 1] if before else None  # the request just before it, and its model
        t = prev.threshold if prev else None
        return CompactionMark(c["ts_epoch"], c["trigger"], c["pre_tokens"], c["post_tokens"],
                              before, t, t is not None and prev.context_tokens > t)

    def period_comparison(self, mode: str, now: datetime, include_today: bool = True,
                          top_n: int = 10, custom: Period | None = None) -> PeriodComparison:
        """Spend for a Period against the baseline before it, in the service's time zone.

        `include_today` only affects `last7`; calendar periods always run through today.
        """
        today = self.today(now)
        cur, base, full = resolve_periods(mode, today, include_today, custom)
        cur_sums, base_sums = self._sums(cur), self._sums(base)
        use_cur, use_base = self._usage(cur), self._usage(base)

        def per_turn(value: float, u: Usage) -> float | None:
            return value / u.turns if u.turns else None
        components = tuple(ComponentSpend(name, cur_sums[col], base_sums[col],
                                          per_turn(cur_sums[col], use_cur),
                                          per_turn(base_sums[col], use_base))
                           for name, col in COMPONENTS)
        return PeriodComparison(
            mode, cur, base, cur.days < full and mode != "last7", cur.days, full,
            sum(cur_sums[c] for _, c in COMPONENTS), sum(base_sums[c] for _, c in COMPONENTS),
            components, self._top_sessions(cur, top_n),
            self._top("r.project", cur, top_n), use_cur, use_base)

    def _usage(self, p: Period) -> Usage:
        lo, hi = self._bounds(p)
        row = self._conn.execute(
            f"SELECT COUNT(DISTINCT {SESSION_ID_SQL}) AS s, COUNT(*) AS n, "
            "COUNT(DISTINCT CASE WHEN a.agent_id IS NOT NULL THEN r.session_id || '/' || a.agent_id END) AS sub, "
            f"COUNT(DISTINCT CASE WHEN a.agent_id IS NOT NULL THEN {SESSION_ID_SQL} END) AS sws "
            f"FROM requests r LEFT JOIN request_surface a ON a.message_id = r.message_id {SESSION_JOIN} WHERE r.ts_epoch >= ? AND r.ts_epoch < ?",
            (lo, hi)).fetchone()
        cov = self._conn.execute("SELECT value FROM meta WHERE key = 'turns_from'").fetchone()
        turns = None if cov and lo < float(cov["value"]) else self._conn.execute(
            "SELECT COUNT(*) FROM turns WHERE ts_epoch >= ? AND ts_epoch < ?", (lo, hi)).fetchone()[0]
        avg, peak = self._concurrency(lo, hi)
        return Usage(row["s"], turns, row["n"], row["sub"], avg, peak, row["sws"])

    def _concurrency(self, lo: float, hi: float) -> tuple[float | None, int | None]:
        """(average, peak) Sessions active per clock-aligned local 5-minute slot. A Session is
        active in a slot if it or one of its Subagents made a Request in it; slots with no
        active Session are left out of the average. Every UTC offset is a whole number of
        slots, so epoch slots are local clock slots, and a repeated DST hour stays two hours."""
        row = self._conn.execute(
            f"SELECT AVG(n) AS avg, MAX(n) AS peak FROM (SELECT COUNT(DISTINCT {SESSION_ID_SQL}) AS n "
            f"FROM requests r {SESSION_JOIN} WHERE {NOT_ADVISOR_SQL} AND r.ts_epoch >= ? "
            "AND r.ts_epoch < ? GROUP BY CAST(r.ts_epoch / ? AS INTEGER))", (lo, hi, CONCURRENCY_SLOT_SECONDS)).fetchone()
        return row["avg"], row["peak"]

    @property
    def tz(self) -> tzinfo | None:
        """The configured time zone; None: the system's."""
        return self._tz

    def project_names(self) -> dict[str, str]:
        """Project key -> display name, used wherever a Project is shown."""
        return project_display_names(self._conn)

    def _bounds(self, p: Period) -> tuple[float, float]:
        """Epoch range [start, end) of the Period, in the service's time zone."""
        return p.bounds(self._tz)

    def project_paths(self) -> dict[str, str]:
        """Project key -> its recorded working directory, "" when there is none."""
        return project_paths(self._conn)

    def activity(self, p: Period | None = None) -> list[Activity]:
        """One row per Session and Project with a Request in the selected Data roots, whenever it
        was; `p` limits what `cost` and `requests` count. Oldest first Request first."""
        lo, hi = self._bounds(p) if p else (float("-inf"), float("inf"))
        inside = "r.ts_epoch >= ? AND r.ts_epoch < ?"
        rows = self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid, r.project AS project, "
            f"SUM(CASE WHEN {inside} THEN {COST_SQL} ELSE 0 END) AS cost, SUM({inside}) AS n, "
            f"MIN(r.ts_epoch) AS first, MAX(r.ts_epoch) AS last, "
            f"MIN(CASE WHEN {inside} THEN r.ts_epoch END) AS first_counted FROM requests r {SESSION_JOIN} "
            "GROUP BY sid, r.project ORDER BY first, sid, r.project", (lo, hi, lo, hi, lo, hi))
        return [Activity(r["sid"], r["project"], r["cost"], r["n"], r["first"], r["last"], r["first_counted"])
                for r in rows]

    def main_peak_contexts(self, p: Period) -> dict[str, int]:
        """Session id -> the largest context of any one of its own Requests in the Period, without
        Subagents and Advisor calls; a Session with no such Request is absent. Read apart from
        `activity`, which the commands that never print it share."""
        return {r["sid"]: r["peak"] for r in self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid, MAX({CONTEXT_SQL}) AS peak FROM requests r {SESSION_JOIN} "
            "LEFT JOIN request_surface a ON a.message_id = r.message_id "
            f"WHERE r.ts_epoch >= ? AND r.ts_epoch < ? AND {NOT_ADVISOR_SQL} AND a.agent_id IS NULL "
            "GROUP BY sid", self._bounds(p))}

    def _sums(self, p: Period) -> dict[str, float]:
        lo, hi = self._bounds(p)
        cols = ", ".join(f"COALESCE(SUM({c}), 0) AS {c}" for _, c in COMPONENTS)
        row = self._conn.execute(
            f"SELECT {cols} FROM requests WHERE ts_epoch >= ? AND ts_epoch < ?", (lo, hi)).fetchone()
        return {c: row[c] for _, c in COMPONENTS}

    def session_spend(self, session_id: str, p: Period) -> tuple[float, int]:
        """A Session's cost and requests in the Period, Subagents included, as Top sessions counts them."""
        lo, hi = self._bounds(p)
        row = self._conn.execute(
            f"SELECT COALESCE(SUM({COST_SQL}), 0) AS cost, COUNT(*) AS n FROM requests r {SESSION_JOIN} "
            f"WHERE {SESSION_ID_SQL} = ? AND r.ts_epoch >= ? AND r.ts_epoch < ?",
            (session_id, lo, hi)).fetchone()
        return row["cost"], row["n"]

    def _top(self, key_sql: str, p: Period, n: int) -> tuple[RankedSpend, ...]:
        lo, hi = self._bounds(p)
        rows = self._conn.execute(
            f"SELECT {key_sql} AS k, SUM({COST_SQL}) AS cost, COUNT(*) AS n "
            f"FROM requests r {SESSION_JOIN} "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ? GROUP BY k ORDER BY cost DESC, k LIMIT ?",
            (lo, hi, n)).fetchall()
        return tuple(RankedSpend(r["k"], r["cost"], r["n"]) for r in rows)

    def _raw_invocations(self, lo: float, hi: float) -> list[tuple[str, float, str, str | None]]:
        """(skill name as written, start, session stem, agent id) of the invocations started in
        [lo, hi): Skill tool calls (any stream; the agent id is None for a typed command) and
        confirmed typed skill commands."""
        return [(r[0], r[1], r[2], r[3]) for r in self._conn.execute(
            "SELECT name, ts_epoch, stem, agent_id FROM tool_uses WHERE kind = 'skill' "
            "AND ts_epoch >= ? AND ts_epoch < ? "
            "UNION ALL SELECT name, ts_epoch, stem, NULL FROM skill_commands WHERE confirmed = 1 "
            "AND ts_epoch >= ? AND ts_epoch < ?", (lo, hi, lo, hi))]

    def _skill_name(self, name: str, qualified: dict[str, str]) -> str:
        """A typed name without a plugin prefix takes the plugin-qualified name of the one
        attributed skill with that suffix; it stays bare when it is attributed itself or when
        several skills share the suffix."""
        return name if ":" in name else qualified.get(name, name)

    def _invocation_events(self, lo: float, hi: float) -> list[explore.SkillInvocation]:
        """Skill invocations started in [lo, hi), without the Request each belongs to."""
        qualified = self._qualified_skills()
        return [explore.SkillInvocation(self._skill_name(name, qualified), "", ts)
                for name, ts, _, _ in self._raw_invocations(lo, hi)]

    def _qualified_skills(self) -> dict[str, str]:
        """Bare suffix -> the plugin-qualified attributed skill, for suffixes that name exactly one
        and are not an attributed skill themselves. Only the root selection's Requests count."""
        skills = [r[0] for r in self._conn.execute(
            "SELECT DISTINCT a.skill FROM request_attribution a "
            f"JOIN {session_filters.unfiltered(self._conn)} r ON r.message_id = a.message_id")]
        by_suffix: dict[str, list[str]] = {}
        for skill in skills:
            if ":" in skill:
                by_suffix.setdefault(skill.split(":", 1)[1], []).append(skill)
        bare = set(skills)
        return {suffix: found[0] for suffix, found in by_suffix.items()
                if len(found) == 1 and suffix not in bare}

    def _with_requests(self, lo: float, hi: float, kind: str = "skill") -> list[explore.SkillInvocation]:
        """The invocations in [lo, hi), each with the id of the Request it belongs to (a tool call:
        the latest of its stream at or before it; a typed command: the first of the session after
        it), "" when there is none. A stream is every copy of the Requests in one transcript file,
        keyed by file stem as the invocations are. `kind="mcp"` lists the MCP tool calls, named by
        server."""
        qualified = self._qualified_skills()
        raw = self._raw_invocations(lo, hi) if kind == "skill" else [
            tuple(r) for r in self._conn.execute(
                "SELECT name, ts_epoch, stem, agent_id FROM tool_uses WHERE kind = 'mcp' "
                "AND ts_epoch >= ? AND ts_epoch < ?", (lo, hi))]
        stems = sorted({stem for _, _, stem, _ in raw})
        streams: dict[tuple[str, str], tuple[list[float], list[str]]] = {}
        for i in range(0, len(stems), 500):
            chunk = stems[i:i + 500]
            for r in self._conn.execute(
                    "SELECT f.file_stem AS stem, COALESCE(s.agent_id, '') AS agent, c.ts_epoch, c.message_id "
                    "FROM request_copies c JOIN ingest_files f ON f.path = c.path "
                    "LEFT JOIN request_surface s ON s.message_id = c.message_id "
                    f"WHERE f.file_stem IN ({','.join('?' * len(chunk))}) "
                    "ORDER BY c.ts_epoch, c.message_id", chunk):
                times, ids = streams.setdefault((r["stem"], r["agent"]), ([], []))
                times.append(r["ts_epoch"])
                ids.append(r["message_id"])
        events = []
        for name, ts, stem, agent in raw:
            mid = ""
            times, ids = streams.get((stem, agent or ""), ([], []))
            if agent is None:  # a typed command: the request it starts
                i = bisect.bisect_left(times, ts)
            else:  # a Skill tool call: the request that made it
                i = bisect.bisect_right(times, ts) - 1
            if 0 <= i < len(ids):
                mid = ids[i]
            events.append(explore.SkillInvocation(
                self._skill_name(name, qualified) if kind == "skill" else name, mid, ts))
        return events

    def skill_invocations(self, p: Period) -> dict[str, int]:
        """Skill invocations started in the Period, by skill."""
        counts: dict[str, int] = {}
        for inv in self._invocation_events(*self._bounds(p)):
            counts[inv.skill] = counts.get(inv.skill, 0) + 1
        return counts

    def top_skills(self, p: Period, limit: int | None = None) -> tuple[SkillSpend, ...]:
        """Skills ranked by the cost of the Requests attributed to them in the Period, costliest
        first; "(no skill)" is left out. A skill invoked in the Period without attributed cost
        (a Subagent's) ranks last with none. `limit` keeps the first N."""
        lo, hi = self._bounds(p)
        total = self._conn.execute(
            f"SELECT COALESCE(SUM({COST_SQL}), 0) FROM requests r "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ?", (lo, hi)).fetchone()[0]
        rows = self._conn.execute(
            f"SELECT a.skill AS skill, SUM({COST_SQL}) AS cost, COUNT(*) AS n FROM requests r "
            "JOIN request_attribution a ON a.message_id = r.message_id "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ? GROUP BY a.skill "
            "ORDER BY cost DESC, a.skill", (lo, hi)).fetchall()
        runs = self.skill_invocations(p)
        spend = [(r["skill"], r["cost"], r["n"]) for r in rows]
        spend += [(s, 0.0, 0) for s in sorted(runs.keys() - {r["skill"] for r in rows})]
        return tuple(SkillSpend(s, c, n, c / total if total else 0.0, runs.get(s, 0),
                                explore.avg_per_invocation(c, runs.get(s, 0)))
                     for s, c, n in spend[:limit])

    def _top_agents(self, p: Period) -> list[tuple[str, float, int, int]]:
        """(Subagent type, cost, requests, runs) of the named, plugin and built-in Subagent types
        with requests in the Period, costliest first. A run is one Subagent transcript, counted in
        the Period of its first request; `fork` and unknown types are left out."""
        lo, hi = self._bounds(p)
        types = explore.AGENT_TYPES_SQL
        rows = self._conn.execute(
            f"SELECT t.agent_type AS agent, SUM({COST_SQL}) AS cost, COUNT(*) AS n "
            "FROM requests r JOIN request_surface a ON a.message_id = r.message_id "
            f"JOIN ({types}) t ON t.stem = r.session_id AND t.agent_id = a.agent_id "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ? GROUP BY t.agent_type", (lo, hi)).fetchall()
        runs = {r["agent"]: r["n"] for r in self._conn.execute(
            "SELECT agent_type AS agent, COUNT(*) AS n FROM ("
            "SELECT t.agent_type AS agent_type, MIN(r.ts_epoch) AS first_ts, r.message_id AS first_id "
            f"FROM {session_filters.unfiltered(self._conn)} r JOIN request_surface a ON a.message_id = r.message_id "
            f"JOIN ({types}) t ON t.stem = r.session_id AND t.agent_id = a.agent_id "
            f"WHERE {RUN_IN_BOUNDS_SQL} "
            "GROUP BY t.stem, t.agent_id, t.agent_type) "
            "WHERE first_ts >= ? AND first_ts < ? AND first_id IN (SELECT message_id FROM requests) "
            "GROUP BY agent_type", (lo, hi, lo, hi))}
        names = {r["agent"] for r in rows} | runs.keys()
        spend = {r["agent"]: (r["cost"], r["n"]) for r in rows}
        return [(a, *spend.get(a, (0.0, 0)), runs.get(a, 0)) for a in names]

    def _top_mcp(self, p: Period) -> list[tuple[str, float, int, int]]:
        """(server, MCP result cost, requests, tool calls) of the MCP servers with carried results
        or tool calls in the Period. Cost is each stored share of a Request's input-side cost."""
        lo, hi = self._bounds(p)
        spend = {r["server"]: (r["cost"], r["n"]) for r in self._conn.execute(
            "SELECT m.server AS server, SUM(m.share * (r.cost_input + r.cost_cache_write_5m "
            "+ r.cost_cache_write_1h + r.cost_cache_read)) AS cost, COUNT(*) AS n "
            "FROM request_mcp m JOIN requests r ON r.message_id = m.message_id "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ? GROUP BY m.server", (lo, hi))}
        calls = {r["name"]: r["n"] for r in self._conn.execute(
            "SELECT name, COUNT(*) AS n FROM tool_uses WHERE kind = 'mcp' "
            "AND ts_epoch >= ? AND ts_epoch < ? GROUP BY name", (lo, hi))}
        return [(s, *spend.get(s, (0.0, 0)), calls.get(s, 0)) for s in spend.keys() | calls.keys()]

    def _agent_run_events(self, lo: float, hi: float) -> list[explore.SkillInvocation]:
        """One `agent:<type>` invocation per Subagent run whose first request is in [lo, hi), carrying
        that first request (Explore's `kind:name` value). Only runs with a request in [lo, hi) are
        read, each whole, to find its first."""
        first: dict[tuple[str, str], tuple[str, float, str]] = {}
        for r in self._conn.execute(
                "SELECT t.stem, t.agent_id, t.agent_type, r.ts_epoch, r.message_id "
                f"FROM {session_filters.unfiltered(self._conn)} r JOIN request_surface a ON a.message_id = r.message_id "
                f"JOIN ({explore.AGENT_TYPES_SQL}) t ON t.stem = r.session_id AND t.agent_id = a.agent_id "
                f"WHERE {RUN_IN_BOUNDS_SQL} "
                "ORDER BY r.ts_epoch, r.message_id", (lo, hi)):
            first.setdefault((r["stem"], r["agent_id"]), (r["agent_type"], r["ts_epoch"], r["message_id"]))
        counted = {r[0] for r in self._conn.execute(  # a Project filter may hide a run's first Request
            "SELECT message_id FROM requests WHERE message_id IN (SELECT value FROM json_each(?))",
            (json.dumps([mid for _, _, mid in first.values()]),))}
        return [explore.SkillInvocation(f"agent:{agent}", mid, ts)
                for agent, ts, mid in first.values() if lo <= ts < hi and mid in counted]

    def startup(self, p: Period, kinds: tuple[str, ...] | None = None,
                progress: Callable[[str, float | None], None] = quiet, by: str = "item") -> startup_ledger.Report:
        """The Startup items of the Period's Streams, costliest first, with their estimated tokens
        per start and Startup context cost (`kinds` narrows them; `None` means all; `by` "plugin"
        takes them together per Plugin)."""
        kinds = None if kinds is None or set(kinds) >= set(startup_ledger.KINDS) else sorted(set(kinds))

        def compute():
            progress("Working out Startup costs", None)
            return startup_ledger.report(self._conn, *self._bounds(p), kinds, by)
        return self._computed("startup", [*self._bounds(p), kinds, by], compute)

    def top_extensions(self, p: Period, kinds: tuple[str, ...] = EXTENSION_KINDS,
                       limit: int | None = None,
                       progress: Callable[[str, float | None], None] = quiet) -> tuple[ExtensionSpend, ...]:
        """The Extensions of `kinds` ranked by cost in the Period, costliest first; "(none)" is left
        out and an Extension invoked without cost ranks last. A skill's row is its `top_skills`
        row; an agent's cost is its Subagents' requests and its invocations are their runs.
        `limit` keeps the first N."""
        progress("Ranking Extensions", None)
        total = self._conn.execute(
            f"SELECT COALESCE(SUM({COST_SQL}), 0) FROM requests r "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ?", tuple(self._bounds(p))).fetchone()[0]
        found = []
        if "skill" in kinds:
            found += [("skill", s.skill, s.cost, s.requests, s.invocations)
                      for s in self.top_skills(p)]
        if "agent" in kinds:
            found += [("agent", a, c, n, runs) for a, c, n, runs in self._top_agents(p)]
        if "mcp" in kinds:
            found += [("mcp", s, c, n, runs) for s, c, n, runs in self._top_mcp(p)]
        found.sort(key=lambda e: (e[3] == 0, -e[2], e[0], e[1]))
        return tuple(ExtensionSpend(k, name, c, n, c / total if total else 0.0, runs,
                                    explore.avg_per_invocation(c, runs))
                     for k, name, c, n, runs in found[:limit])

    def startup_kinds_named(self, name: str) -> set[str]:
        """The kinds that may have a Startup item `name`: every one ever ingested, so maybe one of
        another Data root or of transcripts that are gone."""
        return {r[0] for r in self._conn.execute("SELECT kind FROM startup_item_ids WHERE name = ?", (name,))}

    def extension_kinds_named(self, name: str) -> set[str]:
        """The kinds that may have an Extension `name`: what `top_extensions` reads, looked at by
        name alone, so maybe one of another Data root, or a skill by its name without the Plugin."""
        values = {"name": name, "bare": name.partition(":")[2] or name}
        found = {
            "skill": "EXISTS (SELECT 1 FROM request_attribution WHERE skill = :name) "
                     "OR EXISTS (SELECT 1 FROM main.tool_uses WHERE kind = 'skill' AND name IN (:name, :bare)) "
                     "OR EXISTS (SELECT 1 FROM main.skill_commands WHERE name IN (:name, :bare))",
            "agent": "EXISTS (SELECT 1 FROM subagent_files WHERE agent_type = :name)",
            "mcp": "EXISTS (SELECT 1 FROM request_mcp WHERE server = :name) "
                   "OR EXISTS (SELECT 1 FROM main.tool_uses WHERE kind = 'mcp' AND name = :name)"}
        return {kind for kind, sql in found.items() if self._conn.execute(f"SELECT {sql}", values).fetchone()[0]}

    def extension_last_used(self, kind: str, name: str) -> float:
        """The epoch of the latest Request or invocation that `top_extensions` counts for one
        Extension, over all time."""
        if kind == "skill":
            times = [inv.ts_epoch for inv in self._invocation_events(*self._bounds(ALL_TIME))
                     if inv.skill == name]
            sql = ("SELECT MAX(r.ts_epoch) FROM requests r JOIN request_attribution a "
                   "ON a.message_id = r.message_id WHERE a.skill = ?")
        elif kind == "agent":
            times = []
            sql = ("SELECT MAX(r.ts_epoch) FROM requests r JOIN request_surface a ON a.message_id = r.message_id "
                   f"JOIN ({explore.AGENT_TYPES_SQL}) t ON t.stem = r.session_id AND t.agent_id = a.agent_id "
                   "WHERE t.agent_type = ?")
        else:
            times = [self._conn.execute("SELECT MAX(ts_epoch) FROM tool_uses WHERE kind = 'mcp' AND name = ?",
                                        (name,)).fetchone()[0]]
            sql = ("SELECT MAX(r.ts_epoch) FROM request_mcp m JOIN requests r ON r.message_id = m.message_id "
                   "WHERE m.server = ?")
        times.append(self._conn.execute(sql, (name,)).fetchone()[0])
        return max(t for t in times if t is not None)

    def _top_sessions(self, p: Period, n: int) -> tuple[RankedSpend, ...]:
        """Top sessions with label, Subagent count/cost and Side session/Fork counts.
        Cost and requests are unchanged: Subagents included, Side sessions and Forks not."""
        ranked = self._top(SESSION_ID_SQL, p, n)
        lo, hi = self._bounds(p)
        subs = {r["k"]: (r["n"], r["cost"]) for r in self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS k, COUNT(DISTINCT a.agent_id) AS n, "
            f"SUM({COST_SQL}) AS cost FROM requests r {SESSION_JOIN} "
            "JOIN request_surface a ON a.message_id = r.message_id AND a.agent_id IS NOT NULL "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ? GROUP BY k", (lo, hi))}
        infos = self._session_infos()
        top = {r.key for r in ranked}
        children = [c for t in top for c in self.graph.children(t)]
        firsts = {r["k"]: r["t"] for r in self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS k, MIN(r.ts_epoch) AS t FROM requests r {SESSION_JOIN} "
            "LEFT JOIN request_surface a ON a.message_id = r.message_id "
            f"WHERE a.agent_id IS NULL AND {SESSION_ID_SQL} IN ({','.join('?' * len(children))}) "
            "GROUP BY k", children)} if children else {}
        linked: dict[tuple[str, str], int] = {}
        for sid in children:
            first = firsts.get(sid)  # None when every request is Subagent-owned
            if first is not None and lo <= first < hi:  # started in the period
                key = self.graph.link(sid)
                linked[key] = linked.get(key, 0) + 1
        labels = {sid: i.label for sid, i in infos.items()}
        return tuple(RankedSpend(
            r.key, r.cost, r.requests, labels.get(r.key, r.key),
            *subs.get(r.key, (0, 0.0)),
            linked.get((r.key, "side"), 0), linked.get((r.key, "fork"), 0)) for r in ranked)

    def cache_events(self) -> dict[str, str]:
        """Cache write event per request: message id -> 'cold' | 'warm' | 'none' (no write)."""
        return {r["message_id"]: r["event"]
                for r in self._conn.execute("SELECT message_id, event FROM request_cache")}

    def _cache_stats(self, p: Period, top: bool = False) -> CacheStats:
        lo, hi = self._bounds(p)
        row = self._conn.execute(
            "SELECT COALESCE(SUM(r.cache_read_tokens), 0) AS rd, "
            "COALESCE(SUM(r.cache_write_5m_tokens + r.cache_write_1h_tokens), 0) AS wr, "
            "COALESCE(SUM(r.input_tokens), 0) AS inp, "
            "COALESCE(SUM(CASE WHEN c.event = 'cold' THEN r.cost_cache_write_5m + r.cost_cache_write_1h END), 0) AS cold, "
            "COALESCE(SUM(CASE WHEN c.event = 'warm' THEN r.cost_cache_write_5m + r.cost_cache_write_1h END), 0) AS warm, "
            "COALESCE(SUM(r.cost_cache_write_5m), 0) AS w5, COALESCE(SUM(r.cost_cache_write_1h), 0) AS w1, "
            "COALESCE(SUM(c.event = 'cold'), 0) AS rebuilds "
            "FROM requests r LEFT JOIN request_cache c ON c.message_id = r.message_id "
            f"WHERE {NOT_ADVISOR_SQL} AND r.ts_epoch >= ? AND r.ts_epoch < ?", (lo, hi)).fetchone()
        total = row["rd"] + row["wr"] + row["inp"]
        loss = self._cache_loss(lo, hi)
        spend = self._conn.execute(f"SELECT COALESCE(SUM({COST_SQL}), 0) FROM requests r "
                                   "WHERE r.ts_epoch >= ? AND r.ts_epoch < ?",
                                   (lo, hi)).fetchone()[0]
        return CacheStats(row["rd"] / total if total else None, row["cold"], row["warm"],
                          row["w5"], row["w1"], row["rebuilds"], sum(loss.values()),
                          sum(loss.values()) / spend if spend else None,
                          self._top_cache_sessions(loss, p) if top else ())

    def _cache_loss(self, lo: float, hi: float) -> dict[str, float]:
        """Cache loss per Session (Subagent requests count toward their owning Session): each Cold
        write's cost less the same tokens at that request's own read rate, never below 0."""
        loss: dict[str, float] = {}
        for r in findings_mod.load_rows(self._conn, self._tz, lo, hi, event=cache.COLD):
            loss[r.session_id] = loss.get(r.session_id, 0.0) + max(
                0.0, r.write_cost - (r.write_5m + r.write_1h) * pricing.read_rate(r, self._table))
        return loss

    def _top_cache_sessions(self, loss: dict[str, float], p: Period) -> tuple[CacheSession, ...]:
        """The top TOP_CACHE_SESSIONS by Cache loss, each with its Cost in the Period."""
        ranked = sorted((s for s in loss if loss[s] > 0), key=lambda s: (-loss[s], s))[:TOP_CACHE_SESSIONS]
        labels = self.session_labels() if ranked else {}
        out = []
        for s in ranked:
            cost, _ = self.session_spend(s, p)
            out.append(CacheSession(s, labels.get(s, s), loss[s], cost, loss[s] / cost if cost else None))
        return tuple(out)

    def cache_card(self, mode: str, now: datetime, include_today: bool = True,
                   custom: Period | None = None) -> CacheCard:
        """Cache metrics for the Period against its baseline (same periods as period_comparison);
        top sessions only for the Period, as the baseline's are never shown."""
        today = self.today(now)
        cur, base, _ = resolve_periods(mode, today, include_today, custom)
        return CacheCard(mode, self._cache_stats(cur, top=True), self._cache_stats(base))

    def spend_by_cache_event(self, start: date, end: date) -> list[CacheEventSpend]:
        """Cache event dimension: cost, tokens and requests per event over local days start..end."""
        lo, hi = self._bounds(Period(start, end))
        rows = self._conn.execute(
            "SELECT c.event AS ev, COUNT(*) AS n, "
            "SUM(r.cost_cache_write_5m + r.cost_cache_write_1h) AS cost, "
            "SUM(r.cache_write_5m_tokens + r.cache_write_1h_tokens) AS tok "
            "FROM requests r JOIN request_cache c ON c.message_id = r.message_id "
            "WHERE r.ts_epoch >= ? AND r.ts_epoch < ? AND c.event IN ('cold', 'warm') "
            "GROUP BY c.event", (lo, hi)).fetchall()
        out = [CacheEventSpend(f"{r['ev']} write", r["cost"], r["tok"], r["n"]) for r in rows]
        rd = self._conn.execute(
            "SELECT SUM(cost_cache_read) AS cost, SUM(cache_read_tokens) AS tok, COUNT(*) AS n "
            "FROM requests WHERE is_advisor = 0 AND ts_epoch >= ? AND ts_epoch < ? "
            "AND cache_read_tokens > 0",
            (lo, hi)).fetchone()
        if rd["n"]:
            out.append(CacheEventSpend("cache read", rd["cost"], rd["tok"], rd["n"]))
        return sorted(out, key=lambda e: e.event)


    def findings(self, since: date | None = None, until: date | None = None,
                 progress: Callable[[str, float | None], None] = quiet,
                 within: QueryService | None = None,
                 only: Collection[str] | None = None) -> list[findings_mod.Finding]:
        """Every Drain, then every Opportunity (`only`: those with these ids), over requests from `since` up to `until` (all history
        when None). Each is a local day, counted whole, or a `datetime`, an exact moment that is
        left out at the end. Findings overlap: never sum their avoidable figures.

        `within` is a service on the same Data roots narrowed by Session filters. The detectors still
        read everything here, so nothing learned or judged by history is filtered (ADR-0021); each
        finding then covers only the Requests `within` counts, and has no detail or table.

        Each finding is a computed result of its own, and only the detectors with none run."""
        lo, hi = self._finding_bounds(since, until)
        window = [lo, hi, findings_mod.LOOK_BACK_DAYS]
        if within is not None:
            window.append(dataclasses.asdict(within._filters))
        inputs = self._computed_inputs()  # the same for every detector
        defs = {self._computed_key("finding", [d.id, *window], inputs): d
                for d in findings_mod.all_findings() if only is None or d.id in only}
        return computed_results.fetch_many(self._conn, list(defs), lambda missing: self._detect(
            [defs[k] for k in missing], lo, hi, progress, None if within is None else within.request_ids()),
            forget=self._forget)

    def _finding_bounds(self, since: date | None, until: date | None) -> tuple[float | None, float | None]:
        """`findings`' epoch range; None on a side that is all history."""
        lo, hi = self._bounds(Period.of(since or date.min, until or date.max))
        return (None if lo == float("-inf") else lo), (None if hi == float("inf") else hi)

    def request_ids(self) -> frozenset[str]:
        """The ids of the Requests this service counts."""
        return frozenset(r[0] for r in self._conn.execute("SELECT message_id FROM requests"))

    def _detect(self, defs, lo: float | None, hi: float | None,
                progress: Callable[[str, float | None], None] = quiet,
                only: frozenset[str] | None = None) -> list[findings_mod.Finding]:
        """The findings of `defs` alone: no other detector runs. `only` keeps the covered Requests
        among these ids."""
        session_filters.require_unfiltered(self._conn)  # a detector may read no learned figure
        progress("Finding Drains and Opportunities", 0.0)
        rows = findings_mod.load_rows(self._conn, self._tz, lo, hi)
        by_id = {r.message_id: r for r in rows}
        ctx = findings_mod.FindingContext(rows, self._thresholds, findings_mod.all_thresholds(),
                                          self._table, self._conn,
                                          self.compact_thresholds, self._compare_model,
                                          median_first_context=lambda: cache.median_first_context(self._conn, self._roots),
                                          graph=self.graph,
                                          period_start=lo, period_end=hi, roots=self._roots, tz=self._tz)
        found = []
        for i, d in enumerate(defs):  # one step per detector
            progress("Finding Drains and Opportunities", i / len(defs))
            det = d.detect(ctx)
            if only is not None:  # the detail and table were worked out over every covered Request
                det = dataclasses.replace(det, covered=[c for c in det.covered if c.message_id in only],
                                          detail="", table=None)
            found.append(findings_mod.build_finding(d, det, by_id))
        progress("Finding Drains and Opportunities", 1.0)
        return found

    def top_findings(self, mode: str, now: datetime, include_today: bool = True,
                     top_n: int = 10, custom: Period | None = None) -> list[findings_mod.Finding]:
        """The findings covering the most spend inside the Period (same periods as
        period_comparison), costliest first; findings that cover nothing are left out."""
        cur, _, _ = resolve_periods(mode, self.today(now), include_today, custom)
        hits = [f for f in self.findings(cur.start, cur.end) if f.attributed > 0]
        return sorted(hits, key=lambda f: (-f.attributed, f.id))[:top_n]

    def finding(self, finding_id: str, since: date | None = None,
                until: date | None = None) -> findings_mod.Finding:
        for f in self.findings(since, until, only=(finding_id,)):
            return f
        raise KeyError(finding_id)

    def first_request_day(self) -> date | None:
        """The local day of the earliest Request; None for an empty store."""
        row = self._conn.execute("SELECT MIN(ts_epoch) AS first FROM requests").fetchone()
        return None if row["first"] is None else self._local_day(row["first"])

    def available_periods(self, mode: str, now: datetime) -> list[date]:
        """Start dates of every calendar period from the first request to now, newest first."""
        if mode not in COMPARISON_MODES:
            raise ValueError(f"mode must be one of {COMPARISON_MODES}")
        first = self.first_request_day()
        if first is None:
            return []
        today = self.today(now)
        if mode == "week":
            cur, step = first - timedelta(days=first.weekday()), lambda d: d + timedelta(7)
        else:
            cur = first.replace(day=1)
            step = lambda d: (d.replace(day=28) + timedelta(4)).replace(day=1)
        out = []
        while cur <= today:
            out.append(cur)
            cur = step(cur)
        return out[::-1]

    def comparison(self, mode: str, starts: list[date], now: datetime,
                   baseline: date | None = None) -> Comparison:
        """Two or more calendar periods of one mode, against a Baseline (default: the earliest)."""
        if mode not in COMPARISON_MODES:
            raise ValueError(f"mode must be one of {COMPARISON_MODES}, not {mode!r}")
        starts = sorted(set(starts))
        if len(starts) < 2:
            raise ValueError("select at least two different periods")
        today = self.today(now)
        periods = [calendar_period(mode, s) for s in starts]
        if periods[-1].start > today:
            raise ValueError(f"{periods[-1].start} has not started yet")
        baseline = baseline or starts[0]
        if baseline not in starts:
            raise ValueError("the baseline must be one of the selected periods")
        costs, dailies = [], []
        for p in periods:
            daily = [d.cost for d in self.daily_spend(p.start, min(p.end, today))]
            dailies.append(daily)
            costs.append(sum(daily))
        # A partial period is judged on the days that have elapsed, so every period is
        # compared over the same number of days (the full lists stay for the chart).
        elapsed = [len(d) for p, d in zip(periods, dailies) if p.end > today]
        if elapsed:
            n = min(elapsed)
            costs = [sum(d[:n]) for d in dailies]
        base_cost = costs[starts.index(baseline)]
        entries = tuple(
            ComparisonEntry(p, c, d, p.end > today, c - base_cost,
                            (c - base_cost) / base_cost * 100 if base_cost else None)
            for p, c, d in zip(periods, costs, dailies))
        return Comparison(mode, baseline, entries, max(p.days for p in periods))

    def today(self, now: datetime) -> date:
        """`now` as a calendar day in the configured time zone."""
        return today(now, self._tz)

    def price_table(self) -> list[PriceRow]:
        """The price table in effect (defaults plus config overrides), $ per million tokens."""
        rows = []
        for model in sorted(self._table):
            for e in sorted(self._table[model], key=lambda e: e.effective_from):
                note = (f"x{e.tier_mult:g} above {e.tier_threshold} prompt tokens"
                        if e.tier_threshold else "")
                rows.append(PriceRow(model, e.effective_from, e.input, e.output,
                                     e.input * pricing.WRITE_5M_MULT, e.input * pricing.WRITE_1H_MULT,
                                     e.cache_read, note, e.source))
        return rows

    def unpriced_models(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT model FROM requests WHERE priced = 0 ORDER BY model")
        return [r["model"] for r in rows]

    # ---- Spotlights (ticket #13) -------------------------------------------------------

    def _session_infos(self) -> dict[str, spotlights.SessionInfo]:
        """Every logical Session with the fields Spotlights search and its Side/Fork link.
        Computed once per service (a service lives for one request)."""
        if self._infos is None:
            self._infos = self._build_session_infos()
        return self._infos

    def _build_session_infos(self) -> dict[str, spotlights.SessionInfo]:
        """In the order of `session_summaries`, without working out its costs."""
        sids = [r["sid"] for r in self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid, MIN(r.first) AS first FROM (SELECT session_id, MIN(ts_epoch) AS first "
            f"FROM requests GROUP BY session_id) r {SESSION_JOIN} GROUP BY sid ORDER BY first, sid")]
        graph = self.graph
        meta = {r["stem"]: r for r in self._conn.execute("SELECT * FROM session_meta")}
        out = {}
        for sid in sids:
            rows = [meta[t] for t in graph.transcripts(sid) if t in meta]

            def vals(col: str, rows=rows) -> tuple[str, ...]:
                return tuple(r[col] for r in rows if r[col])
            out[sid] = spotlights.SessionInfo(
                sid, vals("custom_title"), vals("git_branch"), vals("cwd"),
                vals("first_prompt"), *(graph.link(sid) or (None, None)))
        return out

    def auto_spotlights_enabled(self) -> bool:
        return bool(self._key_pattern)

    def _key_regex(self):
        return spotlights.compile_pattern(self._key_pattern, "spotlight_key_pattern") \
            if self._key_pattern else None

    def _key_hits(self) -> dict[str, dict[str, list[spotlights.KeyHit]]]:
        """Per Session, every key the pattern finds with where it was found (Sessions without keys left out)."""
        if self._hits is None:
            pat = self._key_regex()
            hits = {sid: spotlights.key_hits(info, pat) for sid, info in self._session_infos().items()}
            self._hits = {sid: h for sid, h in hits.items() if h}
        return self._hits

    def session_keys(self) -> dict[str, list[str]]:
        """Keys the configured pattern finds per Session, in order: title, git branch, worktree
        path, first prompt (all collected, Key match or not). Sessions without keys are left out."""
        return {sid: list(h) for sid, h in self._key_hits().items()}

    def _key_matches(self) -> dict[str, set[str]]:
        """Per Session, the keys it joins automatically (Key matches); see spotlights.key_matches."""
        return {sid: spotlights.key_matches(h) for sid, h in self._key_hits().items()}

    def _definitions(self) -> list[spotlights.Definition]:
        """User-defined Spotlights, then an Auto-spotlight per key that has a Key match or a Picked
        session (unless a user-defined one has the key as its name). Picks and include edges are
        stored by id."""
        picked: dict[str, set[str]] = {}
        for r in self._conn.execute("SELECT spotlight, session_id FROM spotlight_pins"):
            picked.setdefault(r["spotlight"], set()).add(self.graph.session_of(r["session_id"]))
        edges: dict[str, set[str]] = {}
        for r in self._conn.execute("SELECT spotlight, included FROM spotlight_includes"):
            edges.setdefault(r["spotlight"], set()).add(r["included"])
        users = [(r["id"], r["name"]) for r in
                 self._conn.execute("SELECT id, name FROM spotlights ORDER BY name, id")]
        dismissed: dict[str, set[str]] = {}
        for r in self._conn.execute("SELECT key, session_id FROM spotlight_dismissed"):
            dismissed.setdefault(r["key"], set()).add(self.graph.session_of(r["session_id"]))
        state = self._conn.execute("SELECT key, name, locked FROM auto_spotlights").fetchall()
        custom = {r["key"]: r["name"] for r in state}
        locked = {r["key"] for r in state if r["locked"]}
        has_key = {k for ks in self._key_matches().values() for k in ks}
        has_key |= {i[len(spotlights.AUTO_PREFIX):] for i, sids in picked.items()
                    if i.startswith(spotlights.AUTO_PREFIX) and sids}
        has_key |= locked  # a Locked auto-spotlight stays, even with no members
        found = sorted(has_key - {n for _, n in users} - set(self.dismissed_keys()))
        exist = {i for i, _ in users} | {spotlights.auto_id(k) for k in found}  # an edge to a missing one is ignored

        def inc(i: str) -> frozenset[str]:
            return frozenset(edges.get(i, set()) & exist - {i})
        return ([spotlights.Definition(i, n, "picked", "", frozenset(picked.get(i, ())), inc(i))
                 for i, n in users]
                + [spotlights.Definition(spotlights.auto_id(k), custom.get(k, k), "auto", k,
                                         frozenset(picked.get(spotlights.auto_id(k), ())),
                                         inc(spotlights.auto_id(k)), frozenset(dismissed.get(k, ())), k in locked)
                   for k in found])

    def _spotlight_state(self):
        """(infos, definitions, membership by Spotlight id)."""
        infos = self._session_infos()
        defs = self._definitions()
        by_id = {d.id: d for d in defs}
        matches, carried = self._key_matches(), self.session_keys()
        return infos, defs, {d.id: spotlights.resolve(d, infos, matches, [by_id[i] for i in d.includes], carried)
                             for d in defs}

    def _carrier_index(self) -> dict[str, list[tuple[str, spotlights.KeyHit]]]:
        """Per key, the Sessions carrying it with the strongest hit (fields are searched in key order)."""
        if self._carriers is None:
            idx: dict[str, list[tuple[str, spotlights.KeyHit]]] = {}
            for sid, hits in self._key_hits().items():
                for key, found in hits.items():
                    idx.setdefault(key, []).append((sid, found[0]))
            self._carriers = idx
        return self._carriers

    def _pending(self, defn: spotlights.Definition,
                 members: frozenset[str]) -> list[tuple[str, spotlights.KeyHit]]:
        """Sessions that carry the Auto-spotlight's key but are not in it and not dismissed."""
        return [(sid, hit) for sid, hit in self._carrier_index().get(defn.key, ())
                if sid not in members and sid not in defn.dismissed]

    def _suggested(self, defn: spotlights.Definition, members: frozenset[str],
                   by: dict) -> tuple[SpotlightSuggested, ...]:
        infos = self._session_infos()
        return tuple(sorted((SpotlightSuggested(sid, infos[sid].label, by[sid].cost if sid in by else 0.0,
                                                hit.field, hit.snippet)
                             for sid, hit in self._pending(defn, members)),
                            key=lambda x: (-x.cost, x.session_id)))

    def _pending_by_key(self) -> list[tuple[str, spotlights.Definition | None, str, list]]:
        """(key, its Auto-spotlight or None, name, pending (session, hit) pairs) for every key
        with something pending, keys sorted; keys with no Auto-spotlight yet are included."""
        _, defs, member = self._spotlight_state()
        auto = {d.key: d for d in defs if d.kind == "auto"}
        dismissed: dict[str, set[str]] = {}
        for r in self._conn.execute("SELECT key, session_id FROM spotlight_dismissed"):
            dismissed.setdefault(r["key"], set()).add(self.graph.session_of(r["session_id"]))
        hidden = set(self.dismissed_keys())
        out = []
        for key in sorted(set(self._carrier_index()) - hidden):
            defn = auto.get(key)
            if defn is None:  # nothing joins a key without an Auto-spotlight, so every carrier is a candidate
                defn = spotlights.Definition(spotlights.auto_id(key), key, "auto", key,
                                             dismissed=frozenset(dismissed.get(key, ())))
                members: frozenset[str] = frozenset()
            else:
                members = member[defn.id].members
            found = self._pending(defn, members)
            if found:
                out.append((key, auto.get(key), defn.name, found))
        return out

    def suggestions(self) -> list[SuggestionGroup]:
        """Every pending suggestion across all keys, grouped by key (keys sorted), including keys
        that have no Auto-spotlight yet. Each group lists its Sessions costliest first."""
        by = {s.session_id: s for s in self.session_summaries()}
        infos = self._session_infos()
        return [SuggestionGroup(key, defn.id if defn else None, name, tuple(sorted(
                    (SpotlightSuggested(sid, infos[sid].label, by[sid].cost if sid in by else 0.0,
                                        hit.field, hit.snippet) for sid, hit in found),
                    key=lambda x: (-x.cost, x.session_id))))
                for key, defn, name, found in self._pending_by_key()]

    def session_suggestions(self, session_id: str) -> list[SessionSuggestion]:
        """The keys a Session is suggested for (logical Session id), in key order. No costs computed."""
        sid = self.graph.session_of(session_id)
        return [SessionSuggestion(key, defn.id if defn else None, name, hit.field, hit.snippet)
                for key, defn, name, found in self._pending_by_key()
                for s, hit in found if s == sid]

    @staticmethod
    def _key_of(ref: str) -> str:
        """`ref` as an Auto-spotlight key: trimmed and upper-cased."""
        return ref.strip().upper()

    def _carried_key(self, ref: str) -> str | None:
        """`ref` as a key some Session carries (upper-cased), for a key with no Auto-spotlight yet."""
        key = self._key_of(ref)
        return key if key in self._carrier_index() else None

    def _find(self, ref: str, defs: list[spotlights.Definition] | None = None) -> spotlights.Definition | None:
        """The Spotlight a reference means: id, then key (Auto-spotlights), then a name that
        exactly one Spotlight has. None when there is none; SpotlightError when a name is ambiguous."""
        defs = self._definitions() if defs is None else defs
        for d in defs:
            if d.id == ref:
                return d
        for d in defs:
            if d.kind == "auto" and d.key == ref:
                return d
        named = [d for d in defs if d.name == ref]
        if len(named) > 1:
            raise spotlights.AmbiguousSpotlightError(
                f"{ref!r} is the name of several Spotlights; use an id: " + ", ".join(d.id for d in named))
        return named[0] if named else None

    def _need(self, ref: str, defs: list[spotlights.Definition] | None = None) -> spotlights.Definition:
        defn = self._find(ref, defs)
        if defn is None:
            raise spotlights.SpotlightError(f"no Spotlight named {ref!r}")
        return defn

    def resolve_spotlight(self, ref: str) -> str:
        """The id of the Spotlight `ref` names (id, then key, then unique name); SpotlightError
        when there is none or a name is ambiguous (the message lists the candidate ids)."""
        return self._need(ref).id

    def identify_spotlight(self, ref: str) -> spotlights.Definition | None:
        """Who a reference means, for a command to name what it changed: the Spotlight, or the
        Auto-spotlight of a Dismissed or carried key that is hidden or not created yet. None when
        `ref` is neither. SpotlightError when a name is ambiguous."""
        defn = self._find(ref)
        if defn is not None:
            return defn
        key = self._key_of(ref.strip().removeprefix(spotlights.AUTO_PREFIX))
        if key not in self.dismissed_keys() and key not in self._carrier_index():
            return None
        state = self._conn.execute("SELECT name, locked FROM auto_spotlights WHERE key = ?", (key,)).fetchone()
        return spotlights.Definition(spotlights.auto_id(key), state["name"] if state else key, "auto", key,
                                     locked=bool(state and state["locked"]))

    def _request_rows(self, sessions: list[str]) -> list:
        where, args = self._narrowed("", [], sessions)
        return self._conn.execute(
            f"SELECT {SESSION_ID_SQL} AS sid, a.agent_id AS agent, "
            f"r.ts_epoch AS ts, {COST_SQL} AS cost, "
            + ", ".join(f"r.{c}" for _, c in COMPONENTS) + " "
            f"FROM requests r {SESSION_JOIN} "
            f"LEFT JOIN request_surface a ON a.message_id = r.message_id{where} "
            # in the order stored, so equal costs keep their order; a view has no rowid of its own
            "ORDER BY (SELECT rowid FROM main.requests m WHERE m.message_id = r.message_id)", args).fetchall()

    def _spotlight_summary(self, defn, total: float, requests: int, sessions: int,
                           first_ts: float | None, last_ts: float | None) -> SpotlightSummary:
        return SpotlightSummary(
            defn.name, defn.kind, total, requests, sessions,
            self._local_day(first_ts) if first_ts is not None else None,
            self._local_day(last_ts) if last_ts is not None else None, len(defn.includes),
            defn.id, defn.key, defn.locked)

    def _summary(self, defn, members: frozenset[str],
                 agg: dict[str, _SessionAggregate]) -> SpotlightSummary:
        mine = [agg[sid] for sid in sorted(members) if sid in agg]  # sorted: equal members, equal total
        return self._spotlight_summary(
            defn, sum(a.cost for a in mine), sum(a.requests for a in mine), len(members),
            min((a.first for a in mine), default=None), max((a.last for a in mine), default=None))

    def spotlights(self) -> list[SpotlightSummary]:
        """Every Spotlight with its lifetime total and first and last activity, costliest first.

        Totals overlap when a Session is in several Spotlights: never add them together.
        """
        _, defs, member = self._spotlight_state()
        agg = self._session_aggregates()
        by_id = {d.id: d for d in defs}

        def has_any(d, seen=frozenset()) -> bool:  # picks of its own or in an included Spotlight, in any root
            return bool(d.picked) or any(has_any(by_id[i], seen | {d.id}) for i in d.includes - seen)
        out = [self._summary(d, member[d.id].members, agg) for d in defs
               if not self._scoped or member[d.id].members or not has_any(d)]  # members, none selected: hidden
        return sorted(out, key=lambda s: (-s.total, s.name))

    def _session_aggregates(self, lo: float = float("-inf"),
                            hi: float = float("inf")) -> dict[str, _SessionAggregate]:
        """Per Session: lifetime cost, Request count, first and last ts, cost inside [lo, hi)."""
        return {r["sid"]: _SessionAggregate(r["cost"], r["n"], r["first"], r["last"], r["period_cost"])
                for r in self._conn.execute(
                    f"SELECT {SESSION_ID_SQL} AS sid, SUM({COST_SQL}) AS cost, COUNT(*) AS n, "
                    "MIN(r.ts_epoch) AS first, MAX(r.ts_epoch) AS last, "
                    f"SUM(CASE WHEN r.ts_epoch >= ? AND r.ts_epoch < ? THEN {COST_SQL} ELSE 0 END) "
                    "AS period_cost "
                    f"FROM requests r {SESSION_JOIN} "
                    "GROUP BY sid", (lo, hi))}

    def top_spotlights(self, mode: str, now: datetime, include_today: bool = True,
                       top_n: int = 10, custom: Period | None = None) -> list[SpotlightRank]:
        """Spotlights ranked by spend inside the Period (same periods as period_comparison)."""
        cur, _, _ = resolve_periods(mode, self.today(now), include_today, custom)
        lo, hi = self._bounds(cur)
        _, defs, member = self._spotlight_state()
        agg = self._session_aggregates(lo, hi)
        ranked = []
        for d in defs:
            members = member[d.id].members
            period_cost = sum(agg[sid].period_cost for sid in members if sid in agg)
            if period_cost > 0:
                ranked.append(SpotlightRank(self._summary(d, members, agg), period_cost))
        ranked.sort(key=lambda x: (-x.period_cost, x.summary.name))
        return ranked[:top_n]

    def spotlight(self, ref: str) -> SpotlightDetail:
        """One Spotlight in full, by id, key or unique name; KeyError if there is none,
        SpotlightError if the name is ambiguous."""
        infos, defs, member = self._spotlight_state()
        defn = self._find(ref, defs)
        if defn is None:
            raise KeyError(ref)
        return self._details([defn], infos, defs, member)[0]

    def _details(self, chosen: list[spotlights.Definition], infos: dict[str, spotlights.SessionInfo],
                 defs: list[spotlights.Definition],
                 member: dict[str, spotlights.Membership]) -> list[SpotlightDetail]:
        """`chosen` in full, from one load: the Requests and Subagents of their members, and
        per-Session totals for every other Session."""
        sids = sorted(set().union(*(member[d.id].members for d in chosen)))
        load = _SpotlightLoad(infos, defs, member, self._session_aggregates(), self._request_rows(sids),
                              {s.session_id: s for s in self.session_summaries(sessions=sids)},
                              self.subagent_summaries(sessions=sids))
        return [self._detail(d, load) for d in chosen]

    def _detail(self, defn: spotlights.Definition, load: _SpotlightLoad) -> SpotlightDetail:
        """One Spotlight out of what `_details` loaded, which may hold other Spotlights' members too."""
        infos, defs, member, agg, rows, summaries, subagents = load
        name = defn.id
        ms = member[name]
        summary = self._summary(defn, ms.members, agg)
        in_other: dict[str, list[spotlights.Definition]] = {}
        for other_def in defs:
            other = other_def.id
            if other != name:
                for sid in member[other].members & ms.members:
                    if other in defn.includes:
                        continue
                    in_other.setdefault(sid, []).append(other_def)
        members = [SpotlightSession(sid, infos[sid].label, summaries[sid].cost, summaries[sid].subagent_cost,
                                 summaries[sid].requests, self._joined_as(sid, infos, ms, defn),
                                 tuple(sorted(o.name for o in in_other.get(sid, ()))), sid in defn.picked,
                                 sid in ms.key_matched, sid in defn.picked or sid in ms.key_matched,
                                 ms.via.get(sid),
                                 also_in_ids=tuple(o.id for o in sorted(in_other.get(sid, ()),
                                                                        key=lambda o: o.name)))
                for sid in ms.members if sid in summaries]
        sessions = self._session_tree(members, {sid: infos[sid].parent for sid in ms.members})
        related = tuple(sorted(
            (SpotlightRelated(sid, infos[sid].label, agg[sid].cost if sid in agg else 0.0,
                              infos[sid].parent or "") for sid in ms.related),
            key=lambda x: (-x.cost, x.session_id)))
        subs = tuple(SpotlightSubagent(a.session_id, a.agent_id, a.agent_type, a.description, a.cost)
                     for a in subagents if a.session_id in ms.members)
        agent_types = {(a.session_id, a.agent_id): a.agent_type or "unknown" for a in subagents}
        days: dict[date, _DayAcc] = {}
        comps = {n: 0.0 for n, _ in COMPONENTS}
        for r in rows:
            if r["sid"] not in ms.members:
                continue
            d = days.setdefault(self._local_day(r["ts"]), _DayAcc())
            total = 0.0
            for n, c in COMPONENTS:
                d.components[n] += r[c]
                comps[n] += r[c]
                total += r[c]
            d.cost += total
            d.by_session[r["sid"]] = d.by_session.get(r["sid"], 0.0) + total
            if r["agent"] is not None:
                key = (r["sid"], r["agent"])
                d.by_run[key] = d.by_run.get(key, 0.0) + total
        def day_subagent(runs: dict) -> SubagentDay | None:
            if not runs:
                return None
            by_type: dict[str, float] = {}
            for key, cost in runs.items():
                t = agent_types.get(key, "unknown")
                by_type[t] = by_type.get(t, 0.0) + cost
            top = max(by_type, key=lambda t: (by_type[t], t))
            return SubagentDay(sum(runs.values()), len(runs), top, len(by_type) == 1)

        out_days = ()
        if days:
            first, last = min(days), max(days)
            blank = _DayAcc()
            out_days = tuple(
                SpotlightDay(day, (c := days.get(day, blank)).cost, c.by_session, day_subagent(c.by_run),
                             c.components)
                for day in (first + timedelta(n) for n in range((last - first).days + 1)))
        by_id = {d.id: d for d in defs}
        included = tuple(
            SpotlightIncluded(by_id[i].name, by_id[i].kind,
                              (s := self._summary(by_id[i], member[i].members, agg)).total, s.sessions, i)
            for i in sorted(defn.includes, key=lambda i: (by_id[i].name, i)))
        dismissed = tuple(sorted(
            (SpotlightDismissed(sid, infos[sid].label, agg[sid].cost if sid in agg else 0.0)
             for sid in ms.dismissed), key=lambda x: (-x.cost, x.session_id)))
        suggested = self._suggested(defn, ms.members, agg) if defn.kind == "auto" else ()
        return SpotlightDetail(summary, sessions, subs, related, out_days, comps,
                               tuple(sorted(defn.picked)), included, dismissed, suggested)

    def spotlight_comparison(self, refs: list[str]) -> list[SpotlightDetail]:
        """Two or more Spotlights side by side, each in full (never summed). KeyError if unknown."""
        infos, defs, member = self._spotlight_state()
        chosen: dict[str, spotlights.Definition] = {}
        for ref in refs:
            defn = self._find(ref, defs)
            if defn is None:
                raise KeyError(ref)
            chosen[defn.id] = defn
        if len(chosen) < 2:
            raise ValueError("select at least two different Spotlights")
        return self._details(list(chosen.values()), infos, defs, member)

    @staticmethod
    def _session_tree(rows: list[SpotlightSession],
                      parents: dict[str, str | None]) -> tuple[SpotlightSession, ...]:
        """Rows in tree order: parent links restricted to the members, costliest subtree first."""
        by = {r.session_id: r for r in rows}
        members_under: dict[str | None, list[str]] = {}
        for sid in by:
            parent = parents.get(sid)
            members_under.setdefault(parent if parent in by and parent != sid else None, []).append(sid)
        total: dict[str, float] = {}

        def subtree(sid: str, seen: frozenset[str]) -> float:
            if sid not in total:
                total[sid] = by[sid].cost + sum(
                    subtree(k, seen | {sid}) for k in members_under.get(sid, ()) if k not in seen)
            return total[sid]

        out: list[SpotlightSession] = []

        def walk(parent: str | None, depth: int) -> None:
            for sid in sorted(members_under.get(parent, ()), key=lambda k: (-subtree(k, frozenset()), k)):
                out.append(dataclasses.replace(by[sid], parent_id=parent, depth=depth, subtree_cost=total[sid]))
                walk(sid, depth + 1)
        walk(None, 0)
        return tuple(out)

    @staticmethod
    def _joined_as(sid: str, infos: dict[str, spotlights.SessionInfo],
                   ms: spotlights.Membership, defn: spotlights.Definition) -> str:
        """How a member Session joined: Key match beats Picked; a Fork is only in when picked."""
        info = infos[sid]
        if sid in ms.key_matched:
            return "Key match"
        if info.kind == "fork":
            return "Fork"
        if sid in defn.picked:
            return "Picked"
        if sid in ms.via:
            return f"Included spotlight {ms.via[sid]}"
        parent = infos[info.parent].label if info.parent in infos else ""
        return f"Side session of {parent}"

    # Editing user-defined Spotlights (Picked sessions live in the store, not config.toml).

    def _insert_pins(self, sp_id: str, session_ids: Iterable[str]) -> None:
        """Add Picked sessions to the Spotlight with id `sp_id`. Call inside a transaction."""
        self._conn.executemany("INSERT OR IGNORE INTO spotlight_pins VALUES (?, ?)",
                               [(sp_id, self.graph.session_of(s)) for s in session_ids])

    @staticmethod
    def _new_id() -> str:
        return "sp-" + uuid.uuid4().hex[:8]

    def _check_include(self, sp_id: str, other: str, defs: list, creating: bool = False) -> None:
        """Raise SpotlightError unless Spotlight `sp_id` may include `other` (ids): one level of
        nesting, an Auto-spotlight cannot include, nothing includes itself. `creating`: `sp_id` is
        being made as a user-defined Spotlight, so it need not exist yet."""
        by = {d.id: d for d in defs}
        if other == sp_id:
            raise spotlights.SpotlightError("a Spotlight cannot include itself")
        if not creating and by[sp_id].kind == "auto":
            raise spotlights.SpotlightError("an Auto-spotlight cannot include other Spotlights")
        name = by[sp_id].name if sp_id in by else ""
        if by[other].includes:
            raise spotlights.SpotlightError(
                f"{by[other].name!r} includes other Spotlights, so it cannot be included")
        includer = next((d.name for d in defs if sp_id in d.includes), None)
        if includer:
            raise spotlights.SpotlightError(
                f"{name!r} is included in {includer!r}, so it cannot include other Spotlights")

    def _require_sessions(self, session_ids: Iterable[str]) -> None:
        known = self._session_infos()
        for sid in session_ids:
            if self.graph.session_of(sid) not in known:
                raise spotlights.UnknownSessionError(f"no Session with id {sid!r}")

    def create_spotlight(self, name: str, session_ids: Iterable[str] = (),
                         includes: Iterable[str] = ()) -> str:
        """Create a Spotlight (empty with just a name), add Picked sessions and Included
        spotlights (by id, key or name) to it; returns its new id. Names need not be unique (ids
        tell Spotlights apart). Nothing is saved when a Session or included Spotlight is unknown or
        an include breaks a nesting rule."""
        name = name.strip()
        if not name:
            raise spotlights.SpotlightError("a Spotlight needs a name")
        defs = self._definitions()
        sp_id = self._new_id()
        include_ids = list(dict.fromkeys(self._need(o, defs).id for o in includes))
        for other in include_ids:
            self._check_include(sp_id, other, defs, creating=True)
        session_ids = list(session_ids)
        self._require_sessions(session_ids)
        with self._conn:
            self._conn.execute("INSERT INTO spotlights (name, id) VALUES (?, ?)", (name, sp_id))
            self._insert_pins(sp_id, session_ids)
            self._conn.executemany("INSERT OR IGNORE INTO spotlight_includes VALUES (?, ?)",
                                   [(sp_id, o) for o in include_ids])
        return sp_id

    def rename_spotlight(self, ref: str, name: str) -> None:
        """Give any Spotlight a new, non-empty name (it need not be unique). An Auto-spotlight
        keeps collecting sessions by its key; its picks, includes and the edges to it are by id."""
        name = name.strip()
        if not name:
            raise spotlights.SpotlightError("a Spotlight needs a name")
        defn = self._need(ref)
        with self._conn:
            if defn.kind == "auto":
                store.set_auto_state(self._conn, defn.key, name=name)
            else:
                self._conn.execute("UPDATE spotlights SET name = ? WHERE id = ?", (name, defn.id))

    def _need_auto(self, ref: str) -> spotlights.Definition:
        defn = self._need(ref)
        if defn.kind != "auto":
            raise spotlights.SpotlightError(f"{defn.name!r} is not an Auto-spotlight")
        return defn

    def lock_spotlight(self, ref: str) -> None:
        """Lock an Auto-spotlight: its current Key matches become Picked sessions (so the total
        does not change) and from then on every Session carrying its key is only a Suggested session."""
        defn = self._need_auto(ref)
        if defn.locked:
            return
        matched = spotlights.direct_members(defn, self._session_infos(), self._key_matches())[0]
        with self._conn:
            store.set_auto_state(self._conn, defn.key, locked=True)
            self._insert_pins(defn.id, sorted(matched))

    def unlock_spotlight(self, ref: str) -> None:
        """Unlock an Auto-spotlight: Key matches join automatically again; Dismissed sessions stay dismissed."""
        defn = self._need_auto(ref)
        with self._conn:
            store.set_auto_state(self._conn, defn.key, locked=False)

    @contextlib.contextmanager
    def _tx(self):
        """One write transaction; inside `atomic()` it joins the batch instead of committing."""
        if self._batch:
            yield
        else:
            with self._conn:
                yield

    @contextlib.contextmanager
    def atomic(self):
        """Run several operations as one: if any raises, none of them is kept."""
        if self._batch:
            yield
            return
        self._batch = True
        try:
            with self._conn:
                yield
        finally:
            self._batch = False

    def include_spotlight(self, ref: str, other: str) -> None:
        """Make Spotlight `ref` include Spotlight `other` (see the nesting rules in _check_include)."""
        defs = self._definitions()
        other_def = self._need(other, defs)
        sp = self._need(ref, defs)
        self._check_include(sp.id, other_def.id, defs)
        with self._tx():
            self._conn.execute("INSERT OR IGNORE INTO spotlight_includes VALUES (?, ?)", (sp.id, other_def.id))

    def exclude_spotlight(self, ref: str, other: str) -> None:
        defs = self._definitions()
        sp, other_def = self._need(ref, defs), self._need(other, defs)
        with self._tx():
            self._conn.execute("DELETE FROM spotlight_includes WHERE spotlight = ? AND included = ?",
                               (sp.id, other_def.id))

    def includable_spotlight_choices(self, ref: str) -> list[tuple[str, str]]:
        """(id, name) of the Spotlights `ref` may still include, by name; none when `ref` may not
        include at all."""
        defs = self._definitions()
        me = self._find(ref, defs)
        if me is None or me.kind == "auto" or any(me.id in d.includes for d in defs):
            return []
        return sorted(((d.id, d.name) for d in defs
                       if d.id != me.id and not d.includes and d.id not in me.includes),
                      key=lambda c: (c[1], c[0]))

    def includable_spotlights(self, ref: str) -> list[str]:
        """Names of the Spotlights `ref` may still include."""
        return [n for _, n in self.includable_spotlight_choices(ref)]

    def delete_spotlight(self, ref: str) -> None:
        sp_id = self._need(ref).id
        with self._conn:
            self._conn.execute("DELETE FROM spotlights WHERE id = ?", (sp_id,))
            self._conn.execute("DELETE FROM spotlight_pins WHERE spotlight = ?", (sp_id,))
            self._conn.execute("DELETE FROM spotlight_includes WHERE spotlight = ? OR included = ?",
                               (sp_id, sp_id))

    def add_session(self, ref: str, session_id: str) -> None:
        self.add_sessions(ref, [session_id])

    def add_sessions(self, ref: str, session_ids: Iterable[str], create: bool = True) -> None:
        """Add Picked sessions to a Spotlight (by id, key or unique name). A reference that
        matches no Spotlight creates a user-defined one with that name, unless `create` is False,
        which makes it an error."""
        ref = ref.strip()
        if not ref:
            raise spotlights.SpotlightError("a Spotlight needs a name")
        session_ids = list(session_ids)
        self._require_sessions(session_ids)
        defn = self._find(ref)
        key = self._carried_key(ref) if defn is None else None  # accepting a suggestion creates its Auto-spotlight
        if key is not None:
            carry = [s for s in session_ids if key in self.session_keys().get(self.graph.session_of(s), ())]
            if len(carry) < len(session_ids):
                if create:
                    key = None  # not a suggestion: the name is just a new user-defined Spotlight's
                else:
                    missing = next(s for s in session_ids if s not in carry)
                    raise spotlights.SpotlightError(f"Session {missing!r} does not carry {key}")
        if defn is None and key is None and not create:
            raise spotlights.SpotlightError(f"no Spotlight named {ref!r}")
        with self._conn:
            if key is not None:
                sp_id = spotlights.auto_id(key)
                self._conn.executemany("DELETE FROM spotlight_dismissed WHERE key = ? AND session_id = ?",
                                       [(key, self.graph.session_of(s)) for s in session_ids])
            elif defn is None:
                sp_id = self._new_id()
                self._conn.execute("INSERT INTO spotlights (name, id) VALUES (?, ?)", (ref, sp_id))
            else:
                sp_id = defn.id
            self._insert_pins(sp_id, session_ids)
            if defn is not None and defn.kind == "auto":  # picking a Dismissed session clears its dismissal
                self._conn.executemany("DELETE FROM spotlight_dismissed WHERE key = ? AND session_id = ?",
                                       [(defn.key, self.graph.session_of(s)) for s in session_ids])

    def remove_session(self, ref: str, session_id: str) -> None:
        """Remove a Session from a Spotlight; Side sessions that joined through it leave with it.
        In an Auto-spotlight a Session that carries the key becomes a Dismissed session (and is
        unpicked); any other is just unpicked."""
        sid = self.graph.session_of(session_id)
        defn = self._find(ref)
        if sid not in self._session_infos() and not (
                defn is not None and (sid in defn.picked or session_id in defn.picked)):
            raise spotlights.SpotlightError(f"no Session with id {session_id!r}")
        if defn is None and (key := self._carried_key(ref)) is not None:  # a suggestion for a key with no Auto-spotlight
            if key not in self.session_keys().get(sid, ()):
                raise spotlights.SpotlightError(f"Session {session_id!r} does not carry {key}")
            with self._tx():
                self._conn.execute("INSERT OR IGNORE INTO spotlight_dismissed VALUES (?, ?)", (key, sid))
            return
        defn = self._need(ref)
        carries = defn.kind == "auto" and defn.key in self.session_keys().get(sid, ())
        with self._tx():
            self._conn.execute("DELETE FROM spotlight_pins WHERE spotlight = ? AND session_id IN (?, ?)",
                               (defn.id, session_id, sid))
            if carries:
                self._conn.execute("INSERT OR IGNORE INTO spotlight_dismissed VALUES (?, ?)", (defn.key, sid))

    def dismissed_keys(self) -> list[str]:
        """Keys whose Auto-spotlight the user hid, sorted."""
        return [r["key"] for r in self._conn.execute("SELECT key FROM spotlight_dismissed_keys ORDER BY key")]

    def dismissed_key_rows(self) -> list[tuple[str, str, str]]:
        """(key, Spotlight id, name) of each Dismissed key, so the user can recognise and restore it."""
        custom = {r["key"]: r["name"] for r in self._conn.execute("SELECT key, name FROM auto_spotlights")}
        return [(k, spotlights.auto_id(k), custom.get(k, k)) for k in self.dismissed_keys()]

    def dismiss_key(self, ref: str) -> None:
        """Hide a key's Auto-spotlight (by id or key) from lists, the Dashboard, Compare and triage.
        Its name, picks and Dismissed sessions stay; include edges to it are ignored meanwhile."""
        defn = self._find(ref)
        if defn is not None and defn.kind != "auto":
            raise spotlights.SpotlightError(f"{defn.name!r} is not an Auto-spotlight")
        key = defn.key if defn is not None else self._carried_key(ref)
        if key is None:
            raise spotlights.SpotlightError(f"no key {ref!r}")
        with self._conn:
            self._conn.execute("INSERT OR IGNORE INTO spotlight_dismissed_keys VALUES (?)", (key,))

    def restore_key(self, key: str) -> None:
        """Show a Dismissed key's Auto-spotlight again, with everything it had. Does nothing for a
        key that is carried by some Session but not dismissed."""
        key = self._key_of(key)
        if key not in self.dismissed_keys():
            if key in self._carrier_index():
                return
            raise spotlights.SpotlightError(f"{key!r} is not a Dismissed key")
        with self._conn:
            self._conn.execute("DELETE FROM spotlight_dismissed_keys WHERE key = ?", (key,))

    def restore_session(self, ref: str, session_id: str) -> None:
        """Undo the dismissal of a Session in an Auto-spotlight (by id, key or unique name)."""
        defn = self._need(ref)
        if defn.kind != "auto":
            raise spotlights.SpotlightError(f"{defn.name!r} is not an Auto-spotlight")
        sid = self.graph.session_of(session_id)
        if sid not in defn.dismissed:  # a dismissal can always be undone, even once its Session left the store
            if sid not in self._session_infos():
                raise spotlights.SpotlightError(f"no Session with id {session_id!r}")
            return  # nothing to undo
        with self._tx():
            self._conn.execute("DELETE FROM spotlight_dismissed WHERE key = ? AND session_id = ?",
                               (defn.key, sid))

    def session_labels(self) -> dict[str, str]:
        """Label of every logical Session id: custom title, else the first 60 characters of the
        first prompt, else the id. The single label source every page (and Top sessions) uses."""
        return {sid: info.label for sid, info in self._session_infos().items()}

    SEARCH_LIMIT = 10

    def search_sessions(self, query: str, name: str,
                        exclude: Iterable[str] = ()) -> list[SessionCandidate]:
        """Sessions to pick for the Spotlight `name` (an id, key or name; one with no Spotlight yet
        has no members).

        Candidates are every Session except the Spotlight's direct members and `exclude`. An empty
        query returns the suggested Forks (unpicked Forks of members), costliest first. Otherwise
        the query is matched as a case-insensitive substring of the label or the id; suggested
        Forks rank first, then the better match, then the costlier Session; at most 10 are returned.
        """
        infos, defs, member = self._spotlight_state()
        try:
            defn = self._find(name, defs)
        except spotlights.SpotlightError:
            defn = None
        ms = member.get(defn.id) if defn else None
        direct = (ms.key_matched | defn.picked) if ms and defn else frozenset()
        skip = direct | {self.graph.session_of(s) for s in exclude}
        suggested = ms.related if ms else frozenset()
        query = query.strip()
        ranked = []
        for s in self.session_summaries():
            sid = s.session_id
            if sid in skip:
                continue
            info = infos[sid]
            if query:
                scores = [m for m in (spotlights.match_score(query, info.label),
                                      spotlights.match_score(query, sid)) if m is not None]
                if not scores:
                    continue
                score = max(scores)
            elif sid in suggested:
                score = 0
            else:
                continue
            kind = {"fork": "Fork", "side": "Side session"}.get(info.kind or "")
            ranked.append((sid not in suggested, -score, -s.cost, sid,
                           SessionCandidate(sid, info.label, s.cost, kind, sid in suggested)))
        ranked.sort(key=lambda r: r[:4])
        return [r[4] for r in ranked[:self.SEARCH_LIMIT]]

    # Explore: the dimension registry and slicing live in explore.py
    def explore(self, spec: explore.ExploreSpec) -> explore.ExploreResult:
        """Cost and requests per value of `spec.group`, over the requests the filters keep."""
        if spec.group == "startup_item":  # the only grouping slow enough to keep
            args = [spec.group, sorted(spec.filters.items()), spec.sort, spec.kinds, spec.judged,
                    findings_mod.LOOK_BACK_DAYS]
            return self._computed("explore", args, lambda: self._explore(spec))
        return self._explore(spec)

    def _explore(self, spec: explore.ExploreSpec) -> explore.ExploreResult:
        events = None
        if spec.group == "extension":  # values are `kind:name`; MCP tool calls join in with the MCP kind
            lo, hi = explore.span(self._tz, spec) or (0.0, float("inf"))
            events = []
            if "skill" in spec.kinds:
                events += [explore.SkillInvocation(f"skill:{e.skill}", e.message_id, e.ts_epoch)
                           for e in self._with_requests(lo, hi)]
            if "agent" in spec.kinds:
                events += self._agent_run_events(lo, hi)
            if "mcp" in spec.kinds:
                events += [explore.SkillInvocation(f"mcp:{e.skill}", e.message_id, e.ts_epoch)
                           for e in self._with_requests(lo, hi, "mcp")]
        labels = self.session_labels() if "session_name" in spec.filters else None
        return explore.run(self._conn, self._tz, spec, self.findings, labels, invocations=events)

    def item_breakdown(self, p: Period, item: tuple[str, str], by: str,
                       progress: Callable[[str, float | None], None] = quiet,
                       noun: str = "extensions") -> tuple[explore.ExploreRow, ...]:
        """One item split by a dimension (see `explore.item_breakdown`), over the selected Data roots."""
        return explore.item_breakdown(self._conn, self._tz, p, self._roots, item, by, progress,
                                      noun)

    def finding_breakdown(self, finding: findings_mod.Finding, by: str,
                          progress: Callable[[str, float | None], None] = quiet) -> tuple[explore.ExploreRow, ...]:
        """A found Drain or Opportunity's spend split by a dimension (see `explore.finding_breakdown`)."""
        return explore.finding_breakdown(self._conn, self._tz, finding, self._roots, by, progress)

    def sessions(self, spec: explore.ExploreSpec) -> explore.SessionsResult:
        """One row per logical Session over the requests the filters keep (the group-by is ignored)."""
        return explore.sessions(self._conn, self._tz, self.local_time,
                                self.session_labels(), spec, self.findings)

    def value_names(self, key: str) -> dict[str, str]:
        """Readable names of a dimension's values: Project names and Session labels."""
        if key == "project":
            return self.project_names()
        if key == "session":
            return self.session_labels()
        return {}

    def filter_options(self, spec: explore.ExploreSpec, key: str, q: str = "",
                       limit: int = 100) -> list[explore.FilterOption]:
        """Values of dimension `key` for the filter popover (see `explore.filter_options`)."""
        return explore.filter_options(self._conn, self._tz, spec, key, q,
                                      self.value_names, self.findings, limit)
