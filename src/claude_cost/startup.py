"""Startup ledger (#201, ADR-0015, ADR-0016, ADR-0019): the one place that prices Startup items.

It works per Stream and never builds a row per Request and item. For each Request it splits the
Request's own tokens between the Stream's items at the front of the prompt (tools, system prompt)
and the rest (reminders): the cache read covers the front first, what is written follows the read,
the remainder was sent uncached. Output is never charged.

The names of deferred tools take more tokens per character than other text (ADR-0016). They sit in
the rest of the prompt but are counted and summed as a zone of their own, `names`.

Ingest prices that once, for the Streams it changed (`refresh`), and stores it by segment: the
items of one Stream and zone that start and stop counting at the same moments share a segment, and each
Request keeps its characters per zone and a running sum of the Stream's cost per character. The
reads (`report`, `charge_items`) take a segment's cost per character over a Period from those sums.
`price_slice` (Explore) and `price_item` (`startup show --by`) price a slice of Requests whose costs
a filter narrowed, so they cannot use the stored rates: they take each Request's stored characters
per zone and price them again. `price_slice` then sums a segment's rate over the slice's Requests,
for every item; `price_item` keeps one item's cost on each Request. Only `refresh` reads the stored
item parts."""
from __future__ import annotations

import bisect
import json
import sqlite3
import statistics
from dataclasses import dataclass, field

from . import tokens
from . import usage as usage_ledger
from .startup_records import base_part, boundary_of, restarts, server_key, tool_of
from .session_filters import split_stems_sql, unfiltered
from .sql import CONTEXT_SQL, NOT_ADVISOR_SQL, compaction_times
from .tokens import chars_per_token, estimate_tokens

KINDS = ("system", "tool", "mcp", "skill", "agent", "instructions", "reminders")
DEFAULT_TOP = 30  # rows `claude-cost startup list` shows unless told otherwise
ZONES = ("front", "rest", "names")  # `names` shares the place of `rest` in the cache split

# each given Stream's first Request, whatever the Period: tokens per start use its model, and Unaccounted
# tokens its context. One that called the advisor reports the sum of two executor passes (#127),
# not its real context: it is flagged and left out of Unaccounted tokens. So is a Stream whose first
# own Request carries copied history: a Fork or resumed session (its transcript holds copied
# records) or a fork Subagent. It reads the Streams in `_fact_keys`, which it needs listed.
_FACTS_SQL = f"""
WITH inherited AS MATERIALIZED (
  SELECT f.file_stem AS stem, '' AS agent FROM ingest_files f
  WHERE f.file_stem IN (SELECT stem FROM _fact_keys) AND f.path NOT IN (SELECT path FROM subagent_files)
    AND EXISTS (SELECT 1 FROM request_copies c WHERE c.path = f.path
                AND (c.is_copy = 1 OR c.session_id <> f.file_stem))
  UNION
  SELECT f.file_stem, sf.agent_id FROM subagent_files sf JOIN ingest_files f ON f.path = sf.path
  WHERE sf.is_fork = 1 AND f.file_stem IN (SELECT stem FROM _fact_keys))
SELECT stem, agent, model, ts_epoch, context,
       (stem, agent) IN (SELECT stem, agent FROM inherited)
       OR EXISTS (SELECT 1 FROM {{source}} a WHERE a.is_advisor = 1
                  AND a.message_id >= q.message_id || '#advisor-'
                  AND a.message_id < q.message_id || '#advisor.') AS skipped
FROM (
  SELECT k.stem, k.agent, r.message_id, r.model, r.ts_epoch, {CONTEXT_SQL} AS context,
         ROW_NUMBER() OVER (PARTITION BY k.stem, k.agent ORDER BY r.ts_epoch, r.message_id) AS n
  FROM _fact_keys k CROSS JOIN {{source}} r ON r.session_id = k.stem
  LEFT JOIN request_surface s ON s.message_id = r.message_id
  WHERE {NOT_ADVISOR_SQL} AND COALESCE(s.agent_id, '') = k.agent) q WHERE n = 1"""


@dataclass(frozen=True)
class PartRow:
    """One tool (or the instructions) of an MCP server, or one type of the reminders."""
    name: str
    tokens: int            # estimated, median per start that loaded it
    cost: float
    uses: int | None = None          # a tool's calls in the Period; None where unknown, and on the instructions
    last_used: float | None = None   # epoch of a tool's latest known call, over all time


@dataclass
class ItemRow:
    kind: str
    name: str
    tokens: int            # estimated, median per start
    tokens_min: int
    tokens_max: int
    cost: float            # estimated Startup context cost over the Period
    main_cost: float
    subagent_cost: float
    last_loaded: float     # epoch of the last Request that carried it
    tools: tuple[PartRow, ...] = ()           # an MCP server's tools (definition or deferred name)
    instructions: PartRow | None = None       # an MCP server's instructions
    loaded: int = 0                           # Sessions that loaded it in the Period
    used: int | None = None                   # Sessions that used it; None where use cannot be seen
    uses: int | None = None                   # its uses in the Period; None where use cannot be seen
    parts: tuple[PartRow, ...] = ()           # the reminders' types, the deny rules one of them


@dataclass
class PluginRow:
    """The Startup items of one Plugin taken together."""
    plugin: str | None     # None: the items of no Plugin
    items: int             # items a Request of the Period carried
    tokens: int            # estimated, median per start of their sum
    cost: float
    main_cost: float
    subagent_cost: float
    loaded: int            # Sessions that loaded any of them in the Period
    used: int | None       # Sessions that used any of them; None where no item's use can be seen
    uses: int | None       # their uses, added up; None as `used`
    last_loaded: float


@dataclass(frozen=True)
class Report:
    rows: list  # of `ItemRow`, or of `PluginRow` when grouped by Plugin
    unaccounted: tuple[int, ...] = ()  # per start: first Request's context no item or prompt explains
    main_starts: tuple[int, ...] = ()      # per main-session start: estimated tokens of all its items
    subagent_starts: tuple[int, ...] = ()  # per Subagent start: the same

    @property
    def unaccounted_median(self) -> int:
        return round(statistics.median(self.unaccounted)) if self.unaccounted else 0

    @property
    def main_tokens_median(self) -> int:
        return round(statistics.median(self.main_starts)) if self.main_starts else 0

    @property
    def subagent_tokens_median(self) -> int:
        return round(statistics.median(self.subagent_starts)) if self.subagent_starts else 0

    @property
    def total_cost(self) -> float:
        return sum(r.cost for r in self.rows)

    @property
    def main_cost(self) -> float:
        return sum(r.main_cost for r in self.rows)

    @property
    def subagent_cost(self) -> float:
        return sum(r.subagent_cost for r in self.rows)


def _zone_tokens(chars, cpt: float, name_cpt: float) -> tuple[float, float, float]:
    """Estimated tokens of each zone's characters, at a Request's rates."""
    front, rest, names = chars
    return front / cpt, rest / cpt, names / name_cpt


def _rates(model: str) -> tuple[float, float]:
    """Characters per token of a Startup item's text and of a deferred tool's name."""
    return chars_per_token(model, "startup"), chars_per_token(model, "name")


def _split(req, front: float, rest: float, names: float) -> tuple[float, float, float]:
    """Cost of each zone of one Request, given their estimated tokens."""
    rest += names  # one stretch of the prompt; its cost is shared by tokens below
    total = front + rest
    if total <= 0 or req["context"] <= 0:
        return 0.0, 0.0, 0.0
    scale = min(1.0, req["context"] / total)  # never charge more than the Request's context
    front, rest = front * scale, rest * scale
    reads, writes = req["cache_read_tokens"], req["cache_write_5m_tokens"] + req["cache_write_1h_tokens"]
    price_read = req["cost_cache_read"] / reads if reads else 0.0
    price_write = (req["cost_cache_write_5m"] + req["cost_cache_write_1h"]) / writes if writes else 0.0
    price_in = req["cost_input"] / req["input_tokens"] if req["input_tokens"] else 0.0
    costs = []
    for tokens in (front, rest):  # the front is read first, then what follows is written, then sent
        read = min(reads, tokens)
        reads -= read
        write = min(writes, tokens - read)
        writes -= write
        costs.append(read * price_read + write * price_write + (tokens - read - write) * price_in)
    named = costs[1] * (names * scale / rest) if names else 0.0
    return costs[0], costs[1] - named, named


def _end(loaded: float, removals: list[float], compactions: list[float]) -> float:
    """When a part loaded at `loaded` stops counting. A removal does not take its text out of the
    prompt: the Stream's next compaction after the removal does (ADR-0015). Infinity when the part
    is not removed or the Stream does not compact afterwards."""
    removed = min((t for t in removals if t > loaded), default=float("inf"))
    return min((t for t in compactions if t > removed), default=float("inf"))


def _next(boundaries: list[float], after: float) -> float:
    """The first of the sorted `boundaries` after `after`, infinity when there is none."""
    i = bisect.bisect_right(boundaries, after)
    return boundaries[i] if i < len(boundaries) else float("inf")


def _live_parts(rows, compactions) -> tuple[list[dict], int]:
    """A Stream's parts that carry text, each with the times it starts counting and stops (`end`,
    infinity while it is loaded), and the length of its first prompt. A deferred name is not counted
    while a definition of the same tool is loaded, unless the tool was removed after that definition
    and the name returns before the next compaction: the name is then a second copy. The first prompt is no Startup item.
    `compactions()` gives the Stream's compaction times, which end removed parts; only a Stream with
    a removal asks for them. A boundary a resumed Stream replayed is stored there under one Stream
    only, so the ones noted in `rows` count too. The boundaries and snapshots noted in `rows` end the other parts that
    are announced again after a compaction."""
    removed: dict[tuple, list[float]] = {}
    loaded, boundaries, snapshots, prompt = [], [], [], 0
    for kind, name, part, zone, ts, chars in rows:
        since = boundary_of(part)
        part = base_part(part)
        if part.startswith("deferred") and not part.startswith("deferred-line"):
            zone = "names"  # here, not in the reader: stored rows say "rest", transcript or no transcript
        if kind == "prompt":
            prompt = chars
        elif kind == "boundary":
            boundaries.append(ts)
        elif kind == "snapshot":
            if since > float("-inf"):  # one before the first boundary ends nothing
                snapshots.append(ts)
        elif part.startswith("removed"):
            removed.setdefault((kind, name, tool_of(part)), []).append(ts)
        else:
            loaded.append((kind, name, part, zone, ts, chars, since))
    times = compactions() + boundaries if removed else []
    boundaries.sort()
    snapshots.sort()
    parts, names = [], []
    defined: dict[tuple, list[tuple[float, float]]] = {}  # tool -> when its definitions are loaded
    for kind, name, part, zone, ts, chars, since in loaded:
        deferred, definition = part.startswith("deferred"), part.startswith("definition")
        # a whole server's removal ends all its parts; a tool's (built-in or a server's) its deferred name
        removals = removed.get((kind, name, None), []) if deferred or kind != "tool" else []
        if deferred and tool_of(part):  # one tool of a server removed on its own
            removals = removals + removed.get((kind, name, tool_of(part)), [])
        start = max(ts, since)  # announced after a boundary: in the prompt it rebuilt
        end = _end(start, removals, times)  # a return is a part of its own
        if restarts(kind, part):  # a definition is gone only once a later snapshot shows it
            end = min(end, _next(snapshots if definition else boundaries, since))
        # also a part a store noted no boundary for, announced after one: read again, it has a row
        # with its boundary, and this older row ends before it starts
        if end <= start:
            continue
        item = {"kind": kind, "name": name, "part": part, "zone": zone, "ts_epoch": start,
                "chars": chars, "end": end}
        if definition:
            defined.setdefault((kind, name, tool_of(part)), []).append((start, end))
        (names if deferred else parts).append(item)
    for item in names:
        kind, name, tool = item["kind"], item["name"], tool_of(item["part"])
        gone = removed.get((kind, name, None), []) + (removed.get((kind, name, tool), []) if tool else [])
        if not any(start < item["end"] and item["ts_epoch"] < end
                   and not any(start < r <= item["ts_epoch"] and not any(r < c <= item["ts_epoch"] for c in times)
                               for r in gone)
                   for start, end in defined.get((kind, name, tool), ())):
            parts.append(item)
    return parts, prompt


class _Spans:
    """One Stream's Requests priced span by span: a span lasts from one moment the item set changes
    to the next. `cum[z][j]` is the characters of zone z loaded in span j. `k[i]` is the span of
    Request i (None before the first) and `costs[i]` its cost per zone."""

    def __init__(self, parts, reqs):
        self.marks = marks = sorted({p["ts_epoch"] for p in parts}
                                    | {p["end"] for p in parts if p["end"] != float("inf")})
        self.index = {m: j for j, m in enumerate(marks)}
        self.cum = {z: self.live(parts, z) for z in ZONES}
        self.k: list[int | None] = [None] * len(reqs)
        self.costs: list[tuple[float, float, float] | None] = [None] * len(reqs)
        for i, r in enumerate(reqs):
            k = self.k[i] = self.at(r["ts_epoch"])
            if k is None:
                continue
            self.costs[i] = _split(r, *_zone_tokens([self.cum[z][k] for z in ZONES], *_rates(r["model"])))

    def live(self, parts, zone: str) -> list[int]:
        """Characters of `parts` in `zone` that are loaded in each span: each part adds its
        characters at the span it starts and takes them away at the span it ends (both are marks)."""
        delta = [0] * len(self.marks)
        for p in parts:
            if p["zone"] == zone:
                delta[self.index[p["ts_epoch"]]] += p["chars"]
                if p["end"] != float("inf"):
                    delta[self.index[p["end"]]] -= p["chars"]
        out, total = [], 0
        for d in delta:
            total += d
            out.append(total)
        return out

    def at(self, ts: float) -> int | None:
        """The span a Request at `ts` falls in; None before the first one."""
        k = bisect.bisect_right(self.marks, ts)
        return k - 1 if k else None


def _stream_items(conn: sqlite3.Connection, key: tuple[str, str]) -> list:
    """The stored Startup item parts of one Stream: each a plain tuple (kind, name, part, zone,
    ts_epoch, chars), as a large store holds millions."""
    cur = conn.cursor()
    cur.row_factory = None  # a named row costs more to build and to read than the tuple
    return cur.execute("SELECT kind, name, part, zone, ts_epoch, chars FROM startup_items "
                       "WHERE stem = ? AND agent_id = ?", key).fetchall()


def _median(counts: list[tuple[int, int]]) -> float:
    """The median of values given as sorted (value, how many) pairs."""
    n = sum(c for _, c in counts)
    at, seen, picked = [(n - 1) // 2, n // 2], 0, []
    for value, count in counts:
        seen += count
        while at and at[0] < seen:
            picked.append(value)
            at.pop(0)
    return (picked[0] + picked[1]) / 2 if picked[0] != picked[1] else picked[0]


def plugin_of(kind: str, name: str, known: list[tuple[str, str | None]]) -> str | None:
    """The Plugin that brings the item, by its name, or None. A skill or an agent is
    `<plugin>:<name>`; a first part with a `/` is a skill scoped to a folder. An MCP server is
    `plugin_<plugin>_<server>` as `server_key` writes it, which hides where the Plugin's name ends:
    the longest `known` (key, name) that fits wins. With none, or when the name there is None (more
    than one Plugin has the key), the whole server name is taken."""
    if kind in ("skill", "agent"):
        head, colon, _ = name.partition(":")
        return head if head and colon and "/" not in head else None
    if kind == "mcp" and name.startswith("plugin_"):
        return next((plugin for key, plugin in known if name.startswith(f"plugin_{key}_")), None) or name
    return None


def _plugin_groups(names: dict[int, tuple[str, str]], kinds) -> dict[int, str | None]:
    """Item id -> its Plugin, for the items of `kinds`. The known Plugins come from every skill and
    agent in the store, so no filter changes which Plugin a server belongs to."""
    plugins = {p for kind, name in names.values() if kind != "mcp" and (p := plugin_of(kind, name, []))}
    keys: dict[str, str | None] = {}  # None: Plugins whose names a server's name cannot tell apart
    for p in plugins:
        key = server_key(p)
        keys[key] = None if key in keys else p
    known = sorted(keys.items(), key=lambda k: (-len(k[0]), k[0]))
    return {item: plugin_of(kind, name, known) for item, (kind, name) in names.items()
            if kinds is None or kind in kinds}


def _plugin_rows(groups: dict[int, str | None], names: dict, figures: list, tokens: list, carried: list,
                 usage) -> list[PluginRow]:
    """The rows of a report by Plugin, costliest first, from `_PLUGIN_SQL`'s results."""
    counts: dict[str | None, list[tuple[int, int]]] = {}
    for group, count, n in tokens:
        counts.setdefault(group, []).append((count, n))
    seen: dict[str | None, list[tuple[str, str]]] = {}  # group -> its items whose use can be seen
    for item, in carried:
        if item in groups and names[item][0] in usage_ledger.KINDS:
            seen.setdefault(groups[item], []).append(names[item])
    rows = []
    for group, main, sub_cost, last, sessions, items in figures:
        used, uses = usage.of_all(seen[group]) if group in seen else (None, None)
        main, sub_cost = main or 0.0, sub_cost or 0.0
        rows.append(PluginRow(group, items, round(_median(sorted(counts[group]))), main + sub_cost, main,
                              sub_cost, sessions, used, uses, last))
    return sorted(rows, key=lambda r: (-r.cost, r.plugin or ""))


def report(conn: sqlite3.Connection, lo: float, hi: float, kinds=None, by: str = "item") -> Report:
    """The Startup items of the Streams that made a Request in [lo, hi), costliest first, read from
    the segment tables. A part no Request of the Period carried is left out, tokens included.
    With `by` "plugin" the rows are `PluginRow`s: one per Plugin, and one for the items of none."""
    bounds = {"lo": lo, "hi": hi}
    try:
        conn.execute(_CARRIED_SQL.format(split=split_stems_sql(conn, "g.stem")), bounds)
        conn.execute(_RATED_SQL, bounds)
        # a Stream filed under more than one Data root has facts that a root selection changes
        # (its first Request may be another root's): they are read as the selection sees them
        live = _live_facts(conn)
        models = {r[0] for r in conn.execute("SELECT DISTINCT model FROM _report_rated")} | {f[1] for f in live.values()}
        for table, rows in (("_report_cpt", [(m, *_rates(m)) for m in models]),
                            ("_report_live", [(*key, *_rates(f[1])) for key, f in live.items()])):
            conn.execute(f"CREATE TEMP TABLE {table} AS SELECT "
                         + ("CAST(json_extract(value, '$[0]') AS TEXT) AS model, CAST(json_extract(value, '$[1]') AS REAL) AS cpt, "
                            "CAST(json_extract(value, '$[2]') AS REAL) AS name_cpt"
                            if table == "_report_cpt" else
                            "CAST(json_extract(value, '$[0]') AS TEXT) AS stem, CAST(json_extract(value, '$[1]') AS TEXT) AS agent, "
                            "CAST(json_extract(value, '$[2]') AS REAL) AS cpt, CAST(json_extract(value, '$[3]') AS REAL) AS name_cpt")
                         + " FROM json_each(?)", (json.dumps(rows),))
        conn.execute("CREATE INDEX temp._report_live_stream ON _report_live (stem, agent)")
        conn.execute(_PARTS_SQL)
        names = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, kind, name FROM startup_item_ids")}
        items = conn.execute(_ITEMS_SQL).fetchall()
        tokens: dict[int, list[tuple[int, int]]] = {}
        for item, count, n in conn.execute(_TOKENS_SQL):
            tokens.setdefault(item, []).append((count, n))
        mcp: dict[int, dict[str | None, list]] = {}  # item -> part -> [(tokens, Streams)], cost
        for item, sub, count, n, cost in conn.execute(_MCP_PARTS_SQL):
            part = mcp.setdefault(item, {}).setdefault(sub, [[], 0.0])
            part[0].append((count, n))
            part[1] += cost
        reminders: dict[int, dict[str, list]] = {}  # item -> type -> [(tokens, 1)], cost
        chars_so_far: dict[tuple, int] = {}
        for stem, agent, item, sub, chars, cost, cpt in conn.execute(_REMINDER_PARTS_SQL):
            before = chars_so_far.get((stem, agent, item), 0)
            after = chars_so_far[stem, agent, item] = before + chars
            part = reminders.setdefault(item, {}).setdefault(sub or "reminders", [[], 0.0])
            part[0].append((round(after / cpt) - round(before / cpt), 1))  # adds up to the Stream's total
            part[1] += cost
        starts: tuple[dict, dict] = ({}, {})  # per Stream: all its items' tokens, main then Subagent
        for stem, agent, count in conn.execute(_STARTS_SQL):
            starts[bool(agent)][stem, agent] = count
        unaccounted = [tuple(r) for r in conn.execute(_UNACCOUNTED_SQL, bounds)]
        if by == "plugin":
            groups = _plugin_groups(names, kinds)
            # created, not inserted into: an INSERT would leave a transaction open
            conn.execute("CREATE TEMP TABLE _report_groups AS SELECT CAST(json_extract(value, '$[0]') AS INTEGER) "
                         "AS item, json_extract(value, '$[1]') AS grp FROM json_each(?)",
                         (json.dumps(list(groups.items())),))
            by_group = [conn.execute(sql).fetchall() for sql in _PLUGIN_SQL]
    finally:
        for table in _REPORT_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS temp.{table}")
    unaccounted += [(*key, fact[3]) for key, fact in live.items() if lo <= fact[0] < hi and not fact[2]]
    usage = usage_ledger.collect(conn, lo, hi)
    totals = (tuple(n for *_, n in sorted(unaccounted)),
              tuple(starts[0][k] for k in sorted(starts[0])), tuple(starts[1][k] for k in sorted(starts[1])))
    if by == "plugin":
        return Report(_plugin_rows(groups, names, *by_group, usage), *totals)
    calls = usage_ledger.mcp_tools(conn, lo, hi)
    rows = []
    for item, main, sub_cost, seen, sessions in items:
        kind, name = names[item]
        if kinds is not None and kind not in kinds:
            continue
        counts = sorted(tokens[item])
        def part(sub, entry, use=(None, None)):
            return PartRow(sub, round(_median(sorted(entry[0]))), entry[1], *use)
        parts = mcp.get(item, {})
        tools = tuple(part(sub, e, usage_ledger.tool_use(calls.get(name, {}), sub)) for sub, e in sorted(parts.items(), key=lambda kv: (kv[0] is None, kv[0] or ""))
                      if sub is not None)
        instructions = part("instructions", parts[None]) if None in parts else None
        types = tuple(part(sub, e) for sub, e in sorted(reminders.get(item, {}).items()))
        used, uses = usage.of(kind, name) if kind in usage_ledger.KINDS else (None, None)
        main, sub_cost = main or 0.0, sub_cost or 0.0
        rows.append(ItemRow(kind, name, round(_median(counts)), counts[0][0], counts[-1][0],
                            main + sub_cost, main, sub_cost, seen, tools, instructions, sessions, used, uses, types))
    return Report(sorted(rows, key=lambda r: (-r.cost, r.kind, r.name)), *totals)


_COSTS = ("cost_input", "cost_cache_write_5m", "cost_cache_write_1h", "cost_cache_read")
_SLICE_REQUESTS_SQL = f"""
SELECT rr.stem, rr.agent_id, r.message_id, r.ts_epoch, rr.chars_front, rr.chars_rest, rr.chars_names,
       rr.chars_per_token, rr.name_chars_per_token,
       r.input_tokens, r.cache_read_tokens, r.cache_write_5m_tokens, r.cache_write_1h_tokens,
       {CONTEXT_SQL} AS context
FROM json_each(?) j JOIN requests r ON r.message_id = j.value
JOIN startup_request_rates rr ON rr.message_id = r.message_id
WHERE {NOT_ADVISOR_SQL}
ORDER BY rr.stem, rr.agent_id, r.ts_epoch"""
_SLICE_SEGMENTS_SQL = """
SELECT id, stem, agent_id, zone, loaded_from, loaded_until FROM startup_segments
WHERE stem IN (SELECT value FROM json_each(?))"""
# a segment's rate and the span of the slice's Requests that carried it (s.first up to s.last), per
# item: its cost is its characters times the rate, and the Requests that carried any of its segments
# count once, so each segment adds only what the ones before it (by start) did not cover
_SLICE_ITEMS_SQL = """
SELECT ids.kind, ids.name, SUM(cost), SUM(n) FROM (
  SELECT item, SUM(cost) AS cost, SUM(MAX(0, last - MAX(first, seen))) AS n FROM (
    SELECT si.item, si.chars * s.rate AS cost, s.first, s.last,
           COALESCE(MAX(s.last) OVER (PARTITION BY s.stream, si.item ORDER BY s.first, s.last
                                      ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS seen
    FROM _slice_segments s CROSS JOIN startup_segment_items si ON si.segment = s.id)
  GROUP BY item) per
JOIN startup_item_ids ids ON ids.id = per.item GROUP BY per.item"""


@dataclass(frozen=True)
class SlicePricing:
    """What the Startup items cost over a slice of Requests (Explore)."""
    items: dict[tuple[str, str], tuple[float, int]]  # (kind, name) -> (cost, Requests that carried it)
    charged: dict[str, float]                        # message id -> what the items cost on that Request


def _price_requests(conn: sqlite3.Connection, slice_: dict[str, dict[str, float]]
                    ) -> dict[tuple[str, str], list[tuple]]:
    """Each Stream's Requests of the slice in time order, as (message id, time, cost per character of
    each zone, cost of all Startup items), priced from the Request's narrowed costs."""
    cur = conn.cursor()
    cur.row_factory = None  # a named row costs more to build and to read than the tuple
    streams: dict[tuple[str, str], list] = {}
    for (stem, agent, mid, ts, front, rest, names, cpt, name_cpt, input_, read, write_5m, write_1h,
         context) in cur.execute(_SLICE_REQUESTS_SQL, (json.dumps(list(slice_)),)):
        chars = (front, rest, names)
        narrowed = {"input_tokens": input_, "cache_read_tokens": read, "cache_write_5m_tokens": write_5m,
                    "cache_write_1h_tokens": write_1h, "context": context,
                    **{c: slice_[mid].get(c, 0.0) for c in _COSTS}}
        cost = _split(narrowed, *_zone_tokens(chars, cpt, name_cpt))
        streams.setdefault((stem, agent), []).append(
            (mid, ts, tuple(c / n if n else 0.0 for c, n in zip(cost, chars)), sum(cost)))
    return streams


def price_slice(conn: sqlite3.Connection, slice_: dict[str, dict[str, float]]) -> SlicePricing:
    """Each item's cost over the Requests in `slice_` (message id -> the Request's cost per Cost
    component column, as filters left it). A price is the narrowed cost over the Request's own
    tokens, so a filter on a Cost component or Cache event narrows an item's cost the same way."""
    charged: dict[str, float] = {}
    streams: dict[tuple[str, str], tuple] = {}  # Stream -> its number, Request times and rate sums
    for stream, (key, reqs) in enumerate(_price_requests(conn, slice_).items()):
        times = [r[1] for r in reqs]
        prefix = {z: [0.0] for z in ZONES}  # prefix[z][i]: the zone's rates of the first i Requests, summed
        for mid, _, rates, cost in reqs:
            charged[mid] = cost
            for z, rate in zip(ZONES, rates):
                prefix[z].append(prefix[z][-1] + rate)
        streams[key] = stream, times, prefix
    spans = []  # (segment, Stream, first, last, rate): where the slice's Requests carried it, and at what rate
    for seg, stem, agent, zone, start, end in conn.execute(
            _SLICE_SEGMENTS_SQL, (json.dumps(sorted({stem for stem, _ in streams})),)):
        if (stem, agent) in streams:
            stream, times, prefix = streams[stem, agent]
            i0, i1 = bisect.bisect_left(times, start), bisect.bisect_left(times, end)
            if i0 < i1:  # else no Request of the slice carried these parts
                spans.append((seg, stream, i0, i1, prefix[zone][i1] - prefix[zone][i0]))
    try:
        # filled by CREATE, not INSERT: an INSERT would leave a transaction open, which locks out an ingest
        conn.execute("CREATE TEMP TABLE _slice_segments AS SELECT CAST(json_extract(value, '$[0]') AS INTEGER) AS id, "
                     "CAST(json_extract(value, '$[1]') AS INTEGER) AS stream, CAST(json_extract(value, '$[2]') AS INTEGER) AS first, "
                     "CAST(json_extract(value, '$[3]') AS INTEGER) AS last, CAST(json_extract(value, '$[4]') AS REAL) AS rate "
                     "FROM json_each(?)", (json.dumps(spans),))
        priced = {(kind, name): (cost, n) for kind, name, cost, n in conn.execute(_SLICE_ITEMS_SQL)}
    finally:
        conn.execute("DROP TABLE IF EXISTS temp._slice_segments")
    return SlicePricing(priced, charged)


# --- one item's cost on each Request of a slice (`startup show --by`) --------------------------------

_ITEM_SEGMENTS_SQL = """
SELECT g.stem, g.agent_id, g.zone, g.loaded_from, g.loaded_until, si.sub, si.chars
FROM startup_segments g CROSS JOIN startup_segment_items si ON si.segment = g.id
WHERE g.stem IN (SELECT value FROM json_each(?)) AND si.item = ?"""


@dataclass(frozen=True)
class ItemSlice:
    """One item over a slice of Requests; a Request that did not carry it is left out."""
    requests: dict[str, tuple[tuple[str, str], float]]  # message id -> (Stream, the item's cost)
    tokens: dict[tuple[str, str], int]                  # Stream -> the item's tokens there


def price_item(conn: sqlite3.Connection, slice_: dict[str, dict[str, float]], kind: str, name: str) -> ItemSlice:
    """One item's cost on each Request of `slice_`, priced as `price_slice` does, and its tokens in
    each Stream that carried it there, sized as `report` sizes it."""
    found = conn.execute("SELECT id FROM startup_item_ids WHERE kind = ? AND name = ?", (kind, name)).fetchone()
    # output and web search are never charged to an item: a split by component skips pricing theirs
    if found is None or not any(c in costs for costs in slice_.values() for c in _COSTS):
        return ItemSlice({}, {})
    streams = _price_requests(conn, slice_)
    times = {key: [r[1] for r in reqs] for key, reqs in streams.items()}
    costs: dict[str, tuple[tuple[str, str], float]] = {}
    carried: dict[tuple[str, str], dict] = {}  # Stream -> MCP part -> characters per zone
    largest = kind in ("mcp", "tool")  # as `_PARTS_SQL`: a part loaded again is one copy of its largest size
    for stem, agent, zone, start, end, sub, chars in conn.execute(
            _ITEM_SEGMENTS_SQL, (json.dumps(sorted({stem for stem, _ in streams})), found[0])):
        key = stem, agent
        if key not in streams:
            continue
        i0, i1 = bisect.bisect_left(times[key], start), bisect.bisect_left(times[key], end)
        if i0 == i1:  # no Request of the slice carried this part
            continue
        z = ZONES.index(zone)
        for mid, _, rates, _ in streams[key][i0:i1]:
            costs[mid] = key, costs.get(mid, (key, 0.0))[1] + chars * rates[z]
        # only an MCP server's parts are sized apart, as `_MCP_SUB`: the reminders' types round together
        sizes = carried.setdefault(key, {}).setdefault(sub if kind == "mcp" else None, [0, 0, 0])
        sizes[z] = max(sizes[z], chars) if largest else sizes[z] + chars
    return ItemSlice(costs, _stream_tokens(conn, carried, largest))


def _stream_tokens(conn: sqlite3.Connection, carried: dict, largest: bool) -> dict[tuple[str, str], int]:
    """The tokens of the characters in `carried`, at the rates of each Stream's first Request."""
    models = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT stem, agent_id, first_model FROM startup_streams WHERE stem IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({stem for stem, _ in carried})),))}
    models.update({key: fact[1] for key, fact in _live_facts(conn).items()})
    out = {}
    for key, parts in carried.items():
        cpt, name_cpt = _rates(models[key])
        total = 0
        for chars in parts.values():
            front, rest, names = _zone_tokens(chars, cpt, name_cpt)
            total += round(max(front, rest + names) if largest else front + rest + names)
        out[key] = total
    return out


# --- the segment tables (ADR-0019): filled at ingest, read by `charge_items` -----------------------------

_RATES_KEY = "startup_token_rates"
_RATE_TABLES = ("startup_request_rates", "startup_streams")
_STREAM_REQUESTS_SQL = f"""
SELECT r.message_id, r.ts_epoch, r.model, r.data_root, r.input_tokens, r.cache_read_tokens,
       r.cache_write_5m_tokens, r.cache_write_1h_tokens, r.cost_input, r.cost_cache_write_5m,
       r.cost_cache_write_1h, r.cost_cache_read, {CONTEXT_SQL} AS context
FROM requests r LEFT JOIN request_surface s ON s.message_id = r.message_id
WHERE r.session_id = ? AND COALESCE(s.agent_id, '') = ? AND {NOT_ADVISOR_SQL}"""


def refresh(conn: sqlite3.Connection, streams=None) -> None:
    """Work out the segment tables again for `streams` ((transcript stem, agent id) pairs), or for
    every Stream with Startup items when None. Their rows are replaced, so a Stream whose Requests or
    items are gone ends with none. Call it inside the transaction that changed them: ingest does,
    for each Stream whose Requests, costs, models, context, agent id, items or compactions changed."""
    if streams is None:
        for table in (*_RATE_TABLES, "startup_segments", "startup_segment_items"):
            conn.execute(f"DELETE FROM {table}")
        streams = [(r[0], r[1]) for r in conn.execute("SELECT DISTINCT stem, agent_id FROM startup_items")]
        stored = True
        conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (_RATES_KEY, tokens.fingerprint()))
    else:
        stored = False
    ids = {(r[1], r[2]): r[0] for r in conn.execute("SELECT id, kind, name FROM startup_item_ids")}
    done = {key: got for key in sorted(set(streams)) if (got := _refresh_stream(conn, key, ids, stored))}
    facts = _facts(conn, done)
    for key, (multi_root, prompt) in done.items():
        ts, model, context, skipped = facts[key]
        conn.execute("INSERT INTO startup_streams VALUES (?,?,?,?,?,?,?,?)",
                     (*key, multi_root, ts, model, skipped, _unaccounted(conn, key, ts, model, context, prompt), prompt))


def forget(conn: sqlite3.Connection, stems: str) -> None:
    """Drop the segment tables' rows of every Stream of the transcripts `stems` (a query giving
    stems), which hold no Startup items or Requests any more."""
    conn.execute("DELETE FROM startup_segment_items WHERE segment IN "
                 f"(SELECT id FROM startup_segments WHERE stem IN ({stems}))")
    for table in ("startup_segments", *_RATE_TABLES):
        conn.execute(f"DELETE FROM {table} WHERE stem IN ({stems})")


def refresh_for_rates(conn: sqlite3.Connection) -> bool:
    """Work out every Stream again when the token rates differ from those the stored rows were built
    on (`refresh` of every Stream notes them), in the caller's transaction. True when it did."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_RATES_KEY,)).fetchone()
    if row and row[0] == tokens.fingerprint():
        return False
    refresh(conn)
    return True


def _refresh_stream(conn: sqlite3.Connection, key: tuple[str, str], ids: dict, stored: bool):
    """Replace the Stream's rates and segments; (multi_root, first prompt's length) for its row in
    `startup_streams`, which `refresh` adds once their facts are read, or None when it has none."""
    stem, agent = key
    if not stored:
        for table in _RATE_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE stem = ? AND agent_id = ?", key)
        conn.execute("DELETE FROM startup_segment_items WHERE segment IN "
                     "(SELECT id FROM startup_segments WHERE stem = ? AND agent_id = ?)", key)
        conn.execute("DELETE FROM startup_segments WHERE stem = ? AND agent_id = ?", key)
    rows = _stream_items(conn, key)
    reqs = sorted(conn.execute(_STREAM_REQUESTS_SQL, key), key=lambda r: (r["ts_epoch"], r["message_id"]))
    if all(r[0] in ("boundary", "snapshot") for r in rows) or not reqs:
        return None
    parts, prompt = _live_parts(rows, lambda: compaction_times(conn, stem, agent))
    spans = _Spans(parts, reqs)
    times = [r["ts_epoch"] for r in reqs]
    prefix = {z: [0.0] for z in ZONES}  # prefix[z][i]: the zone's rates of the first i Requests, summed
    out = []
    for r, k, cost in zip(reqs, spans.k, spans.costs):
        chars, rate, scale = (0, 0, 0), (0.0, 0.0, 0.0), 1.0
        cpt, name_cpt = _rates(r["model"])
        if k is not None:
            chars = tuple(spans.cum[z][k] for z in ZONES)
            rate = tuple(c / n if n else 0.0 for c, n in zip(cost, chars))
            if sum(chars):  # never charge more than the Request's context
                scale = min(1.0, r["context"] / sum(_zone_tokens(chars, cpt, name_cpt)))
        for z, v in zip(ZONES, rate):
            prefix[z].append(prefix[z][-1] + v)
        out.append((stem, agent, r["ts_epoch"], r["message_id"], *chars, cpt, name_cpt, scale, *rate,
                    *(prefix[z][-1] for z in ZONES)))
    conn.executemany("INSERT INTO startup_request_rates (stem, agent_id, ts_epoch, message_id, chars_front, "
                     "chars_rest, chars_names, chars_per_token, name_chars_per_token, scale, rate_front, rate_rest, "
                     "rate_names, sum_front, sum_rest, sum_names) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", out)
    segments: dict[tuple[str, float, float], list[dict]] = {}
    for p in parts:
        segments.setdefault((p["zone"], p["ts_epoch"], p["end"]), []).append(p)
    for (zone, start, end), group in segments.items():
        i0, i1 = bisect.bisect_left(times, start), bisect.bisect_left(times, end)
        seg = conn.execute("INSERT INTO startup_segments (stem, agent_id, zone, loaded_from, loaded_until, "
                           "whole_rate) VALUES (?,?,?,?,?,?)",
                           (stem, agent, zone, start, end, prefix[zone][i1] - prefix[zone][i0])).lastrowid
        items = []
        for p in group:
            item = (p["kind"], p["name"])
            if item not in ids:
                ids[item] = conn.execute("INSERT INTO startup_item_ids (kind, name) VALUES (?,?)", item).lastrowid
            # the table's comment in store.V14 predates the second use: a reminder's sub is its type
            sub = (tool_of(p["part"]) if p["kind"] == "mcp" else p["part"] if p["kind"] == "reminders" else None)
            items.append((seg, ids[item], sub, p["chars"]))
        conn.executemany("INSERT INTO startup_segment_items VALUES (?,?,?,?)", items)
    return int(len({r["data_root"] for r in reqs}) > 1), prompt


def _facts(conn: sqlite3.Connection, keys, source: str = "requests") -> dict[tuple[str, str], tuple]:
    """(first Request's time, model and context, skipped) of each Stream in `keys` that has Requests,
    as the Requests of `source` show them. A Stream whose first Request there `conn` does not count
    (a Project filter hides it) has none."""
    conn.execute("CREATE TEMP TABLE _fact_keys AS SELECT CAST(json_extract(value, '$[0]') AS TEXT) AS stem, "
                 "CAST(json_extract(value, '$[1]') AS TEXT) AS agent FROM json_each(?)", (json.dumps(sorted(keys)),))
    try:
        conn.execute("CREATE UNIQUE INDEX temp._fact_keys_stream ON _fact_keys (stem, agent)")
        sql = _FACTS_SQL.format(source=source)
        if source != "requests":
            sql += " AND message_id IN (SELECT message_id FROM requests)"
        return {(r[0], r[1]): (r[3], r[2], r[4], bool(r[5])) for r in conn.execute(sql)}
    finally:
        conn.execute("DROP TABLE temp._fact_keys")


def _unaccounted(conn: sqlite3.Connection, key: tuple[str, str], ts: float, model: str, context: int,
                 prompt: int) -> int:
    """The tokens of a Stream's first Request that no item and no first prompt explains."""
    other, names = conn.execute("SELECT COALESCE(SUM(CASE WHEN g.zone <> 'names' THEN si.chars END), 0), "
                         "COALESCE(SUM(CASE WHEN g.zone = 'names' THEN si.chars END), 0) FROM startup_segments g "
                         "JOIN startup_segment_items si ON si.segment = g.id "
                         "WHERE g.stem = ? AND g.agent_id = ? AND g.loaded_from <= ? AND ? < g.loaded_until",
                         (*key, ts, ts)).fetchone()
    cpt, name_cpt = _rates(model)
    return max(0, context - round(other / cpt + names / name_cpt) - estimate_tokens(prompt, model, "startup"))


def _live_facts(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple]:
    """(first Request's time, model, skipped, unaccounted) of the Streams filed under more than one
    Data root, worked out from the Requests of the selected roots, whatever the Session filters."""
    keys = [(r[0], r[1]) for r in conn.execute("SELECT stem, agent_id FROM startup_streams WHERE multi_root = 1")]
    prompts = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT stem, agent_id, prompt_chars FROM startup_streams WHERE multi_root = 1")}
    return {key: (ts, model, skipped, _unaccounted(conn, key, ts, model, context, prompts[key]))
            for key, (ts, model, context, skipped) in _facts(conn, keys, unfiltered(conn)).items()}


# --- what given items cost on each Request (the Unused startup item Drain, #207) -------------------

@dataclass(frozen=True)
class RequestCharge:
    tokens: float      # estimated tokens of the given items in this Request
    cost: float        # their Startup context cost
    surcharge: float   # what `surcharge` returned for them


@dataclass
class ItemCharge:
    cost: float = 0.0
    surcharge: float = 0.0   # the Request surcharges, split by token share
    sessions: set = field(default_factory=set)


@dataclass(frozen=True)
class Charges:
    requests: dict[str, RequestCharge]                # message id -> charge
    items: dict[tuple[str, str, str], ItemCharge]     # (project, kind, name) -> charge


_RUNNING_SUM = ("(SELECT CASE g.zone WHEN 'front' THEN rr.sum_front WHEN 'rest' THEN rr.sum_rest ELSE rr.sum_names END "
                "FROM startup_request_rates rr WHERE rr.stem = g.stem AND rr.agent_id = g.agent_id "
                "AND rr.ts_epoch < {x} ORDER BY rr.ts_epoch DESC, rr.message_id DESC LIMIT 1)")
# a segment's cost per character over [:lo, :hi): its stored total when the Period holds it all, the
# difference of two running sums when a Period edge cuts it, and the visible Requests' own rates
# summed when a Data root selection or a Project filter can hide some Requests of its Stream
_SEGMENT_RATE_SQL = f"""
CASE WHEN g.summed THEN COALESCE((
       SELECT SUM(CASE g.zone WHEN 'front' THEN rr.rate_front WHEN 'rest' THEN rr.rate_rest ELSE rr.rate_names END)
       FROM startup_request_rates rr JOIN requests r ON r.message_id = rr.message_id
       WHERE rr.stem = g.stem AND rr.agent_id = g.agent_id
         AND rr.ts_epoch >= MAX(g.loaded_from, :lo) AND rr.ts_epoch < MIN(g.loaded_until, :hi)), 0.0)
     WHEN g.loaded_from >= :lo AND g.loaded_until <= :hi THEN g.whole_rate
     ELSE COALESCE({_RUNNING_SUM.format(x="MIN(g.loaded_until, :hi)")}, 0.0)
        - COALESCE({_RUNNING_SUM.format(x="MAX(g.loaded_from, :lo)")}, 0.0) END"""
_FIRST_PROJECTS_SQL = """
SELECT stem, agent_id, project FROM (
  SELECT st.stem, st.agent_id, (
    SELECT r.project FROM startup_request_rates rr JOIN requests r ON r.message_id = rr.message_id
    WHERE rr.stem = st.stem AND rr.agent_id = st.agent_id AND rr.ts_epoch >= :lo AND rr.ts_epoch < :hi
      AND r.ts_epoch >= :lo AND r.ts_epoch < :hi
    ORDER BY rr.ts_epoch, rr.message_id LIMIT 1) AS project FROM startup_streams st) WHERE project IS NOT NULL"""
_CARRIED_SQL = """
CREATE TEMP TABLE _report_segments AS
SELECT g.id, g.stem, g.agent_id, g.zone, g.loaded_from, g.loaded_until, g.whole_rate, g.summed, g.model,
       MAX(g.loaded_from, :lo) AS start,
       CASE g.summed WHEN 1 THEN (
              SELECT MAX(rr.ts_epoch) FROM startup_request_rates rr JOIN requests r ON r.message_id = rr.message_id
              WHERE rr.stem = g.stem AND rr.agent_id = g.agent_id
                AND rr.ts_epoch >= MAX(g.loaded_from, :lo) AND rr.ts_epoch < MIN(g.loaded_until, :hi))
            ELSE (  -- the Stream's last Request before the segment's end; it is hidden when its root is
              SELECT CASE WHEN EXISTS (SELECT 1 FROM requests r WHERE r.message_id = t.message_id) THEN t.ts_epoch END
              FROM startup_request_rates t WHERE t.stem = g.stem AND t.agent_id = g.agent_id
                AND t.ts_epoch < MIN(g.loaded_until, :hi) ORDER BY t.ts_epoch DESC, t.message_id DESC LIMIT 1) END AS last
FROM (SELECT g.*, st.multi_root OR {split} AS summed, st.first_model AS model FROM startup_segments g
      JOIN startup_streams st ON st.stem = g.stem AND st.agent_id = g.agent_id
      WHERE g.loaded_until > :lo AND g.loaded_from < :hi) g"""
_RATED_SQL = f"""
CREATE TEMP TABLE _report_rated AS SELECT g.*, {_SEGMENT_RATE_SQL} AS rate FROM _report_segments g WHERE g.last >= g.start"""
# one row per Stream, item and MCP part that a Request of the Period carried, with its tokens: an
# MCP server's part or a tool that was loaded again, after a removal or a compaction, is one copy of
# its largest size, paid for twice; as a definition (front) or a deferred name (with its line), the
# larger of the two. Names and other text are sized apart, each at its own rate, and rounded together.
# One GROUP BY with the zones side by side: one level per step was twice as slow on a large store
def _zone_chars(zone: str) -> str:
    return (f"CASE WHEN ids.kind IN ('mcp', 'tool') THEN MAX(CASE g.zone WHEN '{zone}' THEN si.chars ELSE 0 END) "
            f"ELSE SUM(CASE g.zone WHEN '{zone}' THEN si.chars ELSE 0 END) END AS {zone}")


# only an MCP server's parts are sized apart: the reminders' types are read by _REMINDER_PARTS_SQL, as
# tokens rounded type by type would not add up to the item's, which is rounded once
_MCP_SUB = "CASE WHEN ids.kind = 'mcp' THEN si.sub END"
_PARTS_SQL = f"""
CREATE TEMP TABLE _report_parts AS
SELECT stem, agent_id, item, kind, sub, cost, last,
       CASE WHEN exact - CAST(exact AS INTEGER) = 0.5 AND CAST(exact AS INTEGER) % 2 = 0
            THEN CAST(exact AS INTEGER) ELSE CAST(ROUND(exact) AS INTEGER) END AS tokens FROM (  -- half to even, as `round`
  SELECT stem, agent_id, item, kind, sub, cost, last,
         CASE WHEN kind IN ('mcp', 'tool') THEN MAX(front / cpt, rest / cpt + names / name_cpt)
              ELSE front / cpt + rest / cpt + names / name_cpt END AS exact
  FROM (
    SELECT g.stem, g.agent_id, si.item, ids.kind, {_MCP_SUB} AS sub, SUM(si.chars * g.rate) AS cost, MAX(g.last) AS last,
           {", ".join(map(_zone_chars, ZONES))},
           COALESCE(l.cpt, c.cpt) AS cpt, COALESCE(l.name_cpt, c.name_cpt) AS name_cpt
    FROM _report_rated g
    CROSS JOIN startup_segment_items si ON si.segment = g.id
    CROSS JOIN startup_item_ids ids ON ids.id = si.item
    JOIN _report_cpt c ON c.model = g.model
    LEFT JOIN _report_live l ON l.stem = g.stem AND l.agent = g.agent_id
    GROUP BY g.stem, g.agent_id, si.item, {_MCP_SUB}))"""
_ITEMS_SQL = """
SELECT p.item, SUM(CASE WHEN p.agent_id = '' THEN p.cost END), SUM(CASE WHEN p.agent_id <> '' THEN p.cost END),
       MAX(p.last), COUNT(DISTINCT COALESCE(sl.logical_session_id, p.stem))
FROM _report_parts p LEFT JOIN session_links sl ON sl.stem = p.stem GROUP BY p.item"""
# per item, how many Streams had each token count (an item's tokens in one Stream are its parts' sum)
_TOKENS_SQL = """
SELECT item, tokens, COUNT(*) FROM (SELECT item, SUM(tokens) AS tokens FROM _report_parts
                                    GROUP BY stem, agent_id, item) GROUP BY item, tokens"""
_MCP_PARTS_SQL = """
SELECT item, sub, tokens, COUNT(*), SUM(cost) FROM _report_parts WHERE kind = 'mcp' GROUP BY item, sub, tokens"""
_REMINDER_PARTS_SQL = """
SELECT g.stem, g.agent_id, si.item, si.sub, SUM(si.chars), SUM(si.chars * g.rate), COALESCE(l.cpt, c.cpt)
FROM _report_rated g
CROSS JOIN startup_segment_items si ON si.segment = g.id
CROSS JOIN startup_item_ids ids ON ids.id = si.item AND ids.kind = 'reminders'
JOIN _report_cpt c ON c.model = g.model
LEFT JOIN _report_live l ON l.stem = g.stem AND l.agent = g.agent_id
GROUP BY g.stem, g.agent_id, si.item, si.sub
ORDER BY g.stem, g.agent_id, si.item, si.sub"""
_STARTS_SQL = "SELECT stem, agent_id, SUM(tokens) FROM _report_parts GROUP BY stem, agent_id"
_UNACCOUNTED_SQL = """
SELECT st.stem, st.agent_id, st.unaccounted FROM startup_streams st
WHERE st.multi_root = 0 AND st.skipped = 0 AND st.first_ts >= :lo AND st.first_ts < :hi
  AND EXISTS (SELECT 1 FROM startup_request_rates rr JOIN requests r ON r.message_id = rr.message_id
              WHERE rr.stem = st.stem AND rr.agent_id = st.agent_id AND rr.ts_epoch = st.first_ts)"""


# by Plugin, over `_report_groups` (item -> Plugin, NULL for none): each group's figures, how many
# Streams had each sum of its items' tokens, and the items a Request carried
_PLUGIN_SQL = ("""
SELECT g.grp, SUM(CASE WHEN p.agent_id = '' THEN p.cost END), SUM(CASE WHEN p.agent_id <> '' THEN p.cost END),
       MAX(p.last), COUNT(DISTINCT COALESCE(sl.logical_session_id, p.stem)), COUNT(DISTINCT p.item)
FROM _report_parts p JOIN _report_groups g ON g.item = p.item
LEFT JOIN session_links sl ON sl.stem = p.stem GROUP BY g.grp""", """
SELECT grp, tokens, COUNT(*) FROM (SELECT g.grp, SUM(p.tokens) AS tokens
                                   FROM _report_parts p JOIN _report_groups g ON g.item = p.item
                                   GROUP BY p.stem, p.agent_id, g.grp) GROUP BY grp, tokens""",
               "SELECT DISTINCT item FROM _report_parts")
_REPORT_TABLES = ("_report_segments", "_report_rated", "_report_cpt", "_report_live", "_report_parts",
                  "_report_groups")
_TEMP_TABLES = ("_charge_streams", "_charge_wanted", "_charge_segments", "_charge_rated", "_charge_plus")
# a segment's wanted characters: its items that `_charge_wanted` holds, keyed project number * :n + item
_MINE_SQL = ("(SELECT SUM(si.chars) FROM startup_segment_items si CROSS JOIN _charge_wanted w "
             "ON w.k = cs.pid * :n + si.item WHERE si.segment = g.id)")
_SEGMENTS_SQL = f"""
CREATE TEMP TABLE _charge_segments AS
SELECT g.id, g.stem, g.agent_id, g.zone, g.loaded_from, g.loaded_until, g.whole_rate, st.multi_root OR {{split}} AS summed, cs.pid, cs.sid,
       {_MINE_SQL} AS mine
FROM _charge_streams cs CROSS JOIN startup_segments g ON g.stem = cs.stem AND g.agent_id = cs.agent_id
JOIN startup_streams st ON st.stem = g.stem AND st.agent_id = g.agent_id
WHERE g.loaded_until > :lo AND g.loaded_from < :hi"""
# one row per Request of the Period that a wanted segment covers: its wanted characters per zone
_COVERAGE_SQL = """
SELECT rr.message_id, rr.stem, rr.agent_id, rr.ts_epoch,
       SUM(CASE g.zone WHEN 'front' THEN g.mine ELSE 0 END), SUM(CASE g.zone WHEN 'rest' THEN g.mine ELSE 0 END),
       SUM(CASE g.zone WHEN 'names' THEN g.mine ELSE 0 END),
       rr.rate_front, rr.rate_rest, rr.rate_names, rr.chars_per_token, rr.name_chars_per_token, rr.scale
FROM startup_request_rates rr CROSS JOIN _charge_rated g ON g.stem = rr.stem
  AND g.agent_id = rr.agent_id AND rr.ts_epoch >= g.loaded_from AND rr.ts_epoch < g.loaded_until
JOIN requests r ON r.message_id = rr.message_id
WHERE rr.ts_epoch >= :lo AND rr.ts_epoch < :hi
GROUP BY rr.stem, rr.agent_id, rr.ts_epoch, rr.message_id"""
# per (project number, item, session number): the items' cost and surcharge, keyed (pid * :n + item) * :s + sid
_ITEM_COSTS_SQL = """
SELECT (g.pid * :n + si.item) * :s + g.sid, SUM(si.chars * g.rate), SUM(si.chars * COALESCE(p.plus, 0.0))
FROM _charge_rated g CROSS JOIN startup_segment_items si ON si.segment = g.id
LEFT JOIN _charge_plus p ON p.segment = g.id
GROUP BY 1"""


def charge_items(conn: sqlite3.Connection, lo: float, hi: float, wanted, surcharge=None) -> Charges:
    """The tokens and cost of the items `wanted(project, kind, name)` accepts, on each Request of
    [lo, hi), read from the segment tables. Priced as `report` prices items. `surcharge(message_id,
    tokens, cost)` gives the extra dollars a Request would also save without them; it counts once per
    Request and is split across the items it carried by token share. `wanted` must be pure."""
    kinds = json.dumps(list(usage_ledger.KINDS))
    kind_of = {r[0]: (r[1], r[2]) for r in conn.execute(  # item id -> (kind, name)
        "SELECT id, kind, name FROM startup_item_ids WHERE kind IN (SELECT value FROM json_each(?))", (kinds,))}
    n = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM startup_item_ids").fetchone()[0]  # item ids are below n
    # each Stream is charged to the Project of its first Request in the Period
    first = conn.execute(_FIRST_PROJECTS_SQL, {"lo": lo, "hi": hi}).fetchall()
    session_of = dict(conn.execute("SELECT stem, logical_session_id FROM session_links"))
    pids = {p: i for i, p in enumerate(sorted({r[2] for r in first}))}
    sids: dict[str, int] = {}  # session -> number
    streams = [(stem, agent, pids[project], sids.setdefault(session_of.get(stem, stem), len(sids)))
               for stem, agent, project in first]
    session_names = list(sids)
    want = {pid * n + item for project, pid in pids.items() for item, (kind, name) in kind_of.items()
            if wanted(project, kind, name)}
    by_item: dict[tuple[str, str, str], ItemCharge] = {}
    by_request: dict[str, RequestCharge] = {}
    try:
        conn.execute("CREATE TEMP TABLE _charge_streams AS SELECT CAST(json_extract(value, '$[0]') AS TEXT) AS stem, "
                     "CAST(json_extract(value, '$[1]') AS TEXT) AS agent_id, CAST(json_extract(value, '$[2]') AS INTEGER) AS pid, "
                     "CAST(json_extract(value, '$[3]') AS INTEGER) AS sid FROM json_each(?)", (json.dumps(streams),))
        conn.execute("CREATE INDEX temp._charge_streams_stream ON _charge_streams (stem, agent_id)")
        conn.execute("CREATE TEMP TABLE _charge_wanted AS SELECT CAST(value AS INTEGER) AS k FROM json_each(?)",
                     (json.dumps(list(want)),))
        conn.execute("CREATE UNIQUE INDEX temp._charge_wanted_key ON _charge_wanted (k)")
        # the segments the Period reaches that hold wanted parts, with their cost per character
        conn.execute(_SEGMENTS_SQL.format(split=split_stems_sql(conn, "g.stem")), {"lo": lo, "hi": hi, "n": n})
        conn.execute(f"CREATE TEMP TABLE _charge_rated AS SELECT g.*, {_SEGMENT_RATE_SQL} AS rate "
                     "FROM _charge_segments g WHERE g.mine > 0", {"lo": lo, "hi": hi})
        conn.execute("CREATE INDEX temp._charge_rated_stream ON _charge_rated (stem, agent_id)")
        plus_per_char: dict[int, float] = {}  # segment id -> surcharge per wanted character
        for (message_id, stem, agent, ts, front_chars, rest_chars, names_chars, front_rate, rest_rate, names_rate,
             cpt, name_cpt, scale) in conn.execute(_COVERAGE_SQL, {"lo": lo, "hi": hi}):
            cost = front_rate * front_chars + rest_rate * rest_chars + names_rate * names_chars
            weight = cpt / name_cpt  # tokens of a name character, in characters of other text
            chars = front_chars + rest_chars + names_chars * weight
            tokens = chars / cpt * scale
            plus = surcharge(message_id, tokens, cost) if surcharge else 0.0
            by_request[message_id] = RequestCharge(tokens, cost, plus)
            if plus:
                for segment, zone in conn.execute("SELECT id, zone FROM _charge_rated WHERE stem = ? AND agent_id = ? "
                                                  "AND loaded_from <= ? AND ? < loaded_until", (stem, agent, ts, ts)):
                    share = plus / chars * (weight if zone == "names" else 1.0)
                    plus_per_char[segment] = plus_per_char.get(segment, 0.0) + share
        conn.execute("CREATE TEMP TABLE _charge_plus AS SELECT CAST(json_extract(value, '$[0]') AS INTEGER) AS segment, "
                     "CAST(json_extract(value, '$[1]') AS REAL) AS plus FROM json_each(?)", (json.dumps(list(plus_per_char.items())),))
        conn.execute("CREATE INDEX temp._charge_plus_segment ON _charge_plus (segment)")
        charged: dict[tuple[int, int], list] = {}  # (project number, item) -> [cost, surcharge, sessions]
        # a Session counts for an item when some Request of it carried a part of the item
        for key, cost, plus in conn.execute(_ITEM_COSTS_SQL, {"n": n, "s": len(session_names)}):
            rest, sid = divmod(key, len(session_names))
            if rest not in want:
                continue
            entry = charged.setdefault(divmod(rest, n), [0.0, 0.0, set()])
            entry[0] += cost
            entry[1] += plus
            if cost != 0 or plus != 0:
                entry[2].add(session_names[sid])
    finally:
        for table in _TEMP_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS temp.{table}")
    projects = list(pids)
    for (pid, item), (cost, plus, sessions) in charged.items():
        if sessions:  # else no Request of the Period carried this item
            by_item[projects[pid], *kind_of[item]] = ItemCharge(cost, plus, sessions)
    return Charges(by_request, by_item)
