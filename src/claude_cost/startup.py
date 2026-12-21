"""Startup ledger (#201, ADR-0015, ADR-0016): the one place that prices Startup items.

It works per Stream and never builds a row per Request and item. For each Request of the Period it
splits the Request's own tokens between the Stream's items at the front of the prompt (tools, system
prompt) and the rest (reminders): the cache read covers the front first, what is written follows
the read, the remainder was sent uncached. Each zone's cost per character is added up over the
Stream's Requests in spans, one span per moment the item set changes; an item's cost is then its
characters times the sums of the spans that carried it. Output is never charged.

Ingest also stores the same pricing by segment (ADR-0019, `refresh`); `charge_items` reads it."""
from __future__ import annotations

import bisect
import json
import sqlite3
import statistics
from dataclasses import dataclass, field

from . import usage as usage_ledger
from .startup_records import base_part
from .sql import CONTEXT_SQL, NOT_ADVISOR_SQL
from .tokens import chars_per_token, estimate_tokens

KINDS = ("system", "tool", "mcp", "skill", "agent", "instructions", "reminders")
DEFAULT_TOP = 30  # rows `claude-cost startup` shows unless told otherwise
ZONES = ("front", "rest")

_REQUESTS_SQL = f"""
SELECT r.message_id, r.session_id AS stem, COALESCE(s.agent_id, '') AS agent, r.ts_epoch, r.model,
       r.input_tokens, r.cache_read_tokens, r.cache_write_5m_tokens, r.cache_write_1h_tokens,
       r.cost_input, r.cost_cache_write_5m, r.cost_cache_write_1h, r.cost_cache_read,
       {CONTEXT_SQL} AS context
FROM requests r LEFT JOIN request_surface s ON s.message_id = r.message_id
WHERE r.ts_epoch >= ? AND r.ts_epoch < ? AND {NOT_ADVISOR_SQL}
  AND EXISTS (SELECT 1 FROM startup_items i WHERE i.stem = r.session_id
              AND i.agent_id = COALESCE(s.agent_id, ''))
ORDER BY r.session_id, COALESCE(s.agent_id, ''), r.ts_epoch"""

# each Stream's first Request, whatever the Period: tokens per start use its model, and Unaccounted
# tokens its context. One that called the advisor reports the sum of two executor passes (#127),
# not its real context: it is flagged and left out of Unaccounted tokens. So is a Stream whose first
# own Request carries copied history: a Fork or resumed session (its transcript holds copied
# records) or a fork Subagent. Those Streams are listed once: looked up per Request it takes seconds.
_FIRST_SQL = f"""
WITH inherited AS MATERIALIZED (
  SELECT f.file_stem AS stem, '' AS agent FROM ingest_files f JOIN request_copies c ON c.path = f.path
  WHERE (c.is_copy = 1 OR c.session_id <> f.file_stem) AND f.path NOT IN (SELECT path FROM subagent_files)
  UNION
  SELECT f.file_stem, sf.agent_id FROM subagent_files sf JOIN ingest_files f ON f.path = sf.path
  WHERE sf.is_fork = 1)
SELECT stem, agent, model, ts_epoch, context,
       (stem, agent) IN (SELECT stem, agent FROM inherited)
       OR EXISTS (SELECT 1 FROM requests a WHERE a.is_advisor = 1
                  AND a.message_id >= q.message_id || '#advisor-'
                  AND a.message_id < q.message_id || '#advisor.') AS skipped
FROM (
  SELECT r.message_id, r.session_id AS stem, COALESCE(s.agent_id, '') AS agent, r.model, r.ts_epoch,
         {CONTEXT_SQL} AS context,
         ROW_NUMBER() OVER (PARTITION BY r.session_id, COALESCE(s.agent_id, '') ORDER BY r.ts_epoch) AS n
  FROM requests r LEFT JOIN request_surface s ON s.message_id = r.message_id
  WHERE {NOT_ADVISOR_SQL}) q WHERE n = 1"""


@dataclass(frozen=True)
class PartRow:
    """One tool (or the instructions) of an MCP server."""
    name: str
    tokens: int            # estimated, median per start that loaded it
    cost: float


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


@dataclass(frozen=True)
class Report:
    rows: list[ItemRow]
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


@dataclass
class _Agg:
    parts: dict[str, list] = field(default_factory=dict)  # MCP part -> [tokens per start, cost]
    tokens: list[int] = field(default_factory=list)
    main: float = 0.0
    sub: float = 0.0
    last: float = 0.0
    sessions: set[str] = field(default_factory=set)


def _split(req, front: float, rest: float) -> tuple[float, float]:
    """Cost of the front and rest zones of one Request, given their estimated tokens."""
    total = front + rest
    if total <= 0 or req["context"] <= 0:
        return 0.0, 0.0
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
    return costs[0], costs[1]


def _live_parts(rows) -> tuple[list[dict], int]:
    """A Stream's parts that carry text, each with the time it stops counting (`end`, infinity
    while it is loaded), and the length of its first prompt. A tool defined in full is never also
    counted as a deferred name; the first prompt is no Startup item."""
    removed: dict[tuple[str, str], list[float]] = {}
    defined, loaded, prompt = set(), [], 0
    for kind, name, part, zone, ts, chars in rows:
        part = base_part(part)
        if kind == "prompt":
            prompt = chars
        elif part == "removed":
            removed.setdefault((kind, name), []).append(ts)
        else:
            loaded.append((kind, name, part, zone, ts, chars))
            if part.startswith("definition"):
                defined.add((kind, name, _sub(part)))
    parts = []
    for kind, name, part, zone, ts, chars in loaded:
        if part.startswith("deferred") and (kind, name, _sub(part)) in defined:
            continue
        end = float("inf")
        if (kind, name) in removed:  # it stops counting at the first removal after it was loaded; a return is a part of its own
            end = min((t for t in removed[kind, name] if t > ts), default=end)
        parts.append({"kind": kind, "name": name, "part": part, "zone": zone, "ts_epoch": ts,
                      "chars": chars, "end": end})
    return parts, prompt


def _sub(part: str) -> str | None:
    """The tool of an MCP part, or None for the server's instructions."""
    return part.partition(":")[2] or None


def _prefix(values) -> list[float]:
    """Running sums of `values`, starting at 0: entry j is the total of the values before j."""
    out = [0.0]
    for v in values:
        out.append(out[-1] + v)
    return out


class _Spans:
    """One Stream's Requests priced span by span: a span lasts from one moment the item set changes
    to the next. `before[z][j]` is the cost per character of zone z over the spans before j,
    `last[j]` the time of the span's last Request (0 when it had none), `count[j]` its Requests
    and `charged[i]` what Request i paid for the items, all together. `k[i]` is the span of
    Request i (None before the first) and `costs[i]` its (front, rest) cost. `priced(request)` is
    the mapping whose token and cost columns price a Request (the Request itself by default)."""

    def __init__(self, parts, reqs, priced=lambda r: r):
        self.marks = marks = sorted({p["ts_epoch"] for p in parts}
                                    | {p["end"] for p in parts if p["end"] != float("inf")})
        self.index = {m: j for j, m in enumerate(marks)}
        self.cum = {z: self.live(parts, z) for z in ZONES}
        rate = {z: [0.0] * len(marks) for z in ZONES}
        self.last = [0.0] * len(marks)
        self.count = [0] * len(marks)
        self.charged = [0.0] * len(reqs)
        self.k: list[int | None] = [None] * len(reqs)
        self.costs: list[tuple[float, float] | None] = [None] * len(reqs)
        for i, r in enumerate(reqs):
            k = self.k[i] = self.at(r["ts_epoch"])
            if k is None:
                continue
            cpt = chars_per_token(r["model"], "startup")
            front, rest = self.cum["front"][k], self.cum["rest"][k]
            cost = self.costs[i] = _split(priced(r), front / cpt, rest / cpt)
            for z, c, chars in zip(ZONES, cost, (front, rest)):
                if chars:
                    rate[z][k] += c / chars
            self.charged[i] = sum(cost)
            self.last[k] = r["ts_epoch"]
            self.count[k] += 1
        self.upto = [0]  # upto[j]: Requests in the spans before j
        for n in self.count:
            self.upto.append(self.upto[-1] + n)
        self.before = {z: _prefix(rate[z]) for z in ZONES}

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

    def span(self, part) -> tuple[int, int]:
        """The spans [j0, j1) a part was loaded in."""
        j0 = self.index[part["ts_epoch"]]
        return j0, self.index[part["end"]] if part["end"] != float("inf") else len(self.marks)

    def cost(self, part, j0: int, j1: int) -> float:
        return part["chars"] * (self.before[part["zone"]][j1] - self.before[part["zone"]][j0])


def _stream_items(conn: sqlite3.Connection, streams) -> dict[tuple[str, str], list]:
    """The stored Startup item parts of the given Streams' Sessions, by (stem, agent id): each a
    plain tuple (kind, name, part, zone, ts_epoch, chars), as a large store holds millions."""
    items: dict[tuple[str, str], list] = {}
    cur = conn.cursor()
    cur.row_factory = None  # a named row costs more to build and to read than the tuple
    for stem, agent, *part in cur.execute("SELECT stem, agent_id, kind, name, part, zone, ts_epoch, chars "
                                          "FROM startup_items WHERE stem IN (SELECT value FROM json_each(?))",
                                          (json.dumps(sorted({stem for stem, _ in streams})),)):
        items.setdefault((stem, agent), []).append(part)
    return items


def report(conn: sqlite3.Connection, lo: float, hi: float, kinds=None) -> Report:
    """The Startup items of the Streams that made a Request in [lo, hi), costliest first."""
    links = usage_ledger.session_links(conn)
    first = {(r["stem"], r["agent"]): r for r in conn.execute(_FIRST_SQL)}
    aggs: dict[tuple[str, str], _Agg] = {}
    requests: dict[tuple[str, str], list] = {}
    for r in conn.execute(_REQUESTS_SQL, (lo, hi)):
        requests.setdefault((r["stem"], r["agent"]), []).append(r)
    items = _stream_items(conn, requests)
    unaccounted = []
    starts: tuple[list[int], list[int]] = ([], [])  # per Stream: all its items' tokens, main then Subagent
    for key, reqs in requests.items():
        parts, prompt_chars = _live_parts(items[key])
        spans = _Spans(parts, reqs)
        last = spans.last
        per_item: dict[tuple[str, str], list[float]] = {}  # (kind, name) -> [cost, last]
        per_part: dict[tuple[str, str], dict[str | None, list[float]]] = {}  # -> sub -> [chars, cost]
        for p in parts:
            j0, j1 = spans.span(p)
            seen = max(last[j0:j1], default=0.0)
            if not seen:
                continue  # no Request of the Period carried this part
            cost = spans.cost(p, j0, j1)
            acc = per_item.setdefault((p["kind"], p["name"]), [0.0, 0.0])
            acc[0] += cost
            acc[1] = max(acc[1], seen)
            sub = per_part.setdefault((p["kind"], p["name"]), {}).setdefault(
                _sub(p["part"]) if p["kind"] == "mcp" else None, [0, 0.0])
            # a server's part loaded again after a removal is one part of one size, paid for twice
            sub[0] = max(sub[0], p["chars"]) if p["kind"] == "mcp" else sub[0] + p["chars"]
            sub[1] += cost
        model = first[key]["model"] if key in first else reqs[0]["model"]
        stream_tokens = 0
        for item, (cost, seen) in per_item.items():
            agg = aggs.setdefault(item, _Agg())
            subs = per_part[item]
            tokens = {sub: estimate_tokens(chars, model, "startup") for sub, (chars, _) in subs.items()}
            agg.tokens.append(sum(tokens.values()))  # parts rounded one by one: the server is their sum
            stream_tokens += agg.tokens[-1]
            if item[0] == "mcp":
                for sub, (_, sub_cost) in subs.items():
                    entry = agg.parts.setdefault(sub, [[], 0.0])
                    entry[0].append(tokens[sub])
                    entry[1] += sub_cost
            if key[1]:
                agg.sub += cost
            else:
                agg.main += cost
            agg.last = max(agg.last, seen)
            agg.sessions.add(links.get(key[0], key[0]))
        if per_item:
            starts[bool(key[1])].append(stream_tokens)
        head = first.get(key)
        if head and lo <= head["ts_epoch"] < hi and not head["skipped"]:
            at = head["ts_epoch"]
            chars = sum(p["chars"] for p in parts if p["ts_epoch"] <= at < p["end"])
            explained = estimate_tokens(chars, head["model"], "startup") + estimate_tokens(
                prompt_chars, head["model"], "startup")
            unaccounted.append(max(0, head["context"] - explained))
    usage = usage_ledger.collect(conn, lo, hi)
    rows = []
    for (kind, name), a in aggs.items():
        if kinds is not None and kind not in kinds:
            continue
        def part(sub, entry):
            return PartRow(sub, round(statistics.median(entry[0])), entry[1])
        tools = tuple(part(sub, e) for sub, e in sorted(a.parts.items(), key=lambda kv: (kv[0] is None, kv[0] or ""))
                      if sub is not None)
        instructions = part("instructions", a.parts[None]) if None in a.parts else None
        used, uses = usage.of(kind, name) if kind in usage_ledger.KINDS else (None, None)
        rows.append(ItemRow(kind, name, round(statistics.median(a.tokens)), min(a.tokens), max(a.tokens),
                            a.main + a.sub, a.main, a.sub, a.last, tools, instructions,
                            len(a.sessions), used, uses))
    return Report(sorted(rows, key=lambda r: (-r.cost, r.kind, r.name)), tuple(unaccounted),
                  tuple(starts[0]), tuple(starts[1]))


_COSTS = ("cost_input", "cost_cache_write_5m", "cost_cache_write_1h", "cost_cache_read")
_SLICE_REQUESTS_SQL = _REQUESTS_SQL.replace("r.ts_epoch >= ? AND r.ts_epoch < ? AND",
                                           "r.message_id IN (SELECT value FROM json_each(?)) AND")


@dataclass(frozen=True)
class SlicePricing:
    """What the Startup items cost over a slice of Requests (Explore)."""
    items: dict[tuple[str, str], tuple[float, int]]  # (kind, name) -> (cost, Requests that carried it)
    charged: dict[str, float]                        # message id -> what the items cost on that Request


def price_slice(conn: sqlite3.Connection, slice_: dict[str, dict[str, float]]) -> SlicePricing:
    """Each item's cost over the Requests in `slice_` (message id -> the Request's cost per Cost
    component column, as filters left it). A price is the narrowed cost over the Request's own
    tokens, so a filter on a Cost component or Cache event narrows an item's cost the same way."""
    requests: dict[tuple[str, str], list] = {}
    for r in conn.execute(_SLICE_REQUESTS_SQL, (json.dumps(list(slice_)),)):
        requests.setdefault((r["stem"], r["agent"]), []).append(r)
    items = _stream_items(conn, requests)
    priced_items: dict[tuple[str, str], list] = {}
    charged: dict[str, float] = {}
    for key, reqs in requests.items():
        parts, _ = _live_parts(items[key])
        spans = _Spans(parts, reqs, lambda r: {**dict(r), **{c: slice_[r["message_id"]].get(c, 0.0) for c in _COSTS}})
        charged.update((r["message_id"], c) for r, c in zip(reqs, spans.charged))
        carried: dict[tuple[str, str], list] = {}  # item -> [cost, spans of its parts]
        for p in parts:
            j0, j1 = spans.span(p)
            if spans.upto[j1] == spans.upto[j0]:
                continue  # no Request of the slice carried this part
            acc = carried.setdefault((p["kind"], p["name"]), [0.0, []])
            acc[0] += spans.cost(p, j0, j1)
            acc[1].append((j0, j1))
        for item, (cost, ranges) in carried.items():
            # Requests that carried any part: the ranges' union, counted span by span
            n = sum(spans.count[j] for j in {j for j0, j1 in ranges for j in range(j0, j1)})
            total = priced_items.setdefault(item, [0.0, 0])
            total[0] += cost
            total[1] += n
    return SlicePricing({k: (c, n) for k, (c, n) in priced_items.items()}, charged)


# --- the segment tables (ADR-0019): filled at ingest, read by `charge_items` -----------------------------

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
    for each Stream whose Requests, costs, models, context, agent id or items changed."""
    if streams is None:
        for table in (*_RATE_TABLES, "startup_segments", "startup_segment_items"):
            conn.execute(f"DELETE FROM {table}")
        streams = [(r[0], r[1]) for r in conn.execute("SELECT DISTINCT stem, agent_id FROM startup_items")]
        stored = True
    else:
        stored = False
    ids = {(r[1], r[2]): r[0] for r in conn.execute("SELECT id, kind, name FROM startup_item_ids")}
    for key in sorted(set(streams)):
        _refresh_stream(conn, key, ids, stored)


def _refresh_stream(conn: sqlite3.Connection, key: tuple[str, str], ids: dict, stored: bool) -> None:
    stem, agent = key
    if not stored:
        for table in _RATE_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE stem = ? AND agent_id = ?", key)
        conn.execute("DELETE FROM startup_segment_items WHERE segment IN "
                     "(SELECT id FROM startup_segments WHERE stem = ? AND agent_id = ?)", key)
        conn.execute("DELETE FROM startup_segments WHERE stem = ? AND agent_id = ?", key)
    rows = _stream_items(conn, [key]).get(key)
    reqs = sorted(conn.execute(_STREAM_REQUESTS_SQL, key), key=lambda r: (r["ts_epoch"], r["message_id"]))
    if not rows or not reqs:
        return
    parts, _ = _live_parts(rows)
    spans = _Spans(parts, reqs)
    times = [r["ts_epoch"] for r in reqs]
    prefix = {z: [0.0] for z in ZONES}  # prefix[z][i]: the zone's rates of the first i Requests, summed
    out = []
    for r, k, cost in zip(reqs, spans.k, spans.costs):
        chars, rate, scale = (0, 0), (0.0, 0.0), 1.0
        cpt = chars_per_token(r["model"], "startup")
        if k is not None:
            chars = (spans.cum["front"][k], spans.cum["rest"][k])
            rate = tuple(c / n if n else 0.0 for c, n in zip(cost, chars))
            if sum(chars):  # never charge more than the Request's context
                scale = min(1.0, r["context"] / (sum(chars) / cpt))
        for z, v in zip(ZONES, rate):
            prefix[z].append(prefix[z][-1] + v)
        out.append((stem, agent, r["ts_epoch"], r["message_id"], *chars, cpt, scale, *rate,
                    prefix["front"][-1], prefix["rest"][-1]))
    conn.executemany("INSERT INTO startup_request_rates VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", out)
    conn.execute("INSERT INTO startup_streams VALUES (?,?,?)",
                 (stem, agent, int(len({r["data_root"] for r in reqs}) > 1)))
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
            items.append((seg, ids[item], _sub(p["part"]) if p["kind"] == "mcp" else None, p["chars"]))
        conn.executemany("INSERT INTO startup_segment_items VALUES (?,?,?,?)", items)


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


_RUNNING_SUM = ("(SELECT CASE g.zone WHEN 'front' THEN rr.sum_front ELSE rr.sum_rest END "
                "FROM startup_request_rates rr WHERE rr.stem = g.stem AND rr.agent_id = g.agent_id "
                "AND rr.ts_epoch < {x} ORDER BY rr.ts_epoch DESC, rr.message_id DESC LIMIT 1)")
# a segment's cost per character over [:lo, :hi): its stored total when the Period holds it all, the
# difference of two running sums when a Period edge cuts it, and the visible Requests' own rates
# summed when a Data root selection can hide some Requests of its Stream
_SEGMENT_RATE_SQL = f"""
CASE WHEN g.multi_root THEN COALESCE((
       SELECT SUM(CASE g.zone WHEN 'front' THEN rr.rate_front ELSE rr.rate_rest END)
       FROM startup_request_rates rr JOIN requests r ON r.message_id = rr.message_id
       WHERE rr.stem = g.stem AND rr.agent_id = g.agent_id
         AND rr.ts_epoch >= MAX(g.loaded_from, :lo) AND rr.ts_epoch < MIN(g.loaded_until, :hi)), 0.0)
     WHEN g.loaded_from >= :lo AND g.loaded_until <= :hi THEN g.whole_rate
     ELSE COALESCE({_RUNNING_SUM.format(x="MIN(g.loaded_until, :hi)")}, 0.0)
        - COALESCE({_RUNNING_SUM.format(x="MAX(g.loaded_from, :lo)")}, 0.0) END"""
_FIRST_PROJECTS_SQL = """
SELECT stem, agent_id, project FROM (
  SELECT rr.stem, rr.agent_id, r.project, ROW_NUMBER() OVER (
           PARTITION BY rr.stem, rr.agent_id ORDER BY rr.ts_epoch, rr.message_id) AS n
  FROM requests r JOIN startup_request_rates rr ON rr.message_id = r.message_id
  WHERE r.ts_epoch >= ? AND r.ts_epoch < ?) WHERE n = 1"""
_TEMP_TABLES = ("_charge_streams", "_charge_wanted", "_charge_parts", "_charge_segments", "_charge_rated", "_charge_plus")


def charge_items(conn: sqlite3.Connection, lo: float, hi: float, wanted, surcharge=None) -> Charges:
    """The tokens and cost of the items `wanted(project, kind, name)` accepts, on each Request of
    [lo, hi), read from the segment tables. Priced as `report` prices items. `surcharge(message_id,
    tokens, cost)` gives the extra dollars a Request would also save without them; it counts once per
    Request and is split across the items it carried by token share. `wanted` must be pure."""
    kinds = json.dumps(list(usage_ledger.KINDS))
    # each Stream is charged to the Project of its first Request in the Period
    streams = [tuple(r) for r in conn.execute(_FIRST_PROJECTS_SQL, (lo, hi))]
    try:
        conn.execute("CREATE TEMP TABLE _charge_streams AS SELECT CAST(json_extract(value, '$[0]') AS TEXT) AS stem, "
                     "CAST(json_extract(value, '$[1]') AS TEXT) AS agent_id, CAST(json_extract(value, '$[2]') AS TEXT) AS project "
                     "FROM json_each(?)", (json.dumps(streams),))
        conn.execute("CREATE INDEX temp._charge_streams_stream ON _charge_streams (stem, agent_id)")
        kind_of = {}  # item id -> (kind, name)
        pairs = [(r[0], r[1]) for r in conn.execute(
            "SELECT DISTINCT cs.project, si.item FROM _charge_streams cs "  # CROSS: from the Streams on, never a scan of every item
            "CROSS JOIN startup_segments g ON g.stem = cs.stem AND g.agent_id = cs.agent_id "
            "CROSS JOIN startup_segment_items si ON si.segment = g.id "
            "CROSS JOIN startup_item_ids ids ON ids.id = si.item WHERE ids.kind IN (SELECT value FROM json_each(?))",
            (kinds,))]
        for item, kind, name in conn.execute(
                "SELECT id, kind, name FROM startup_item_ids WHERE kind IN (SELECT value FROM json_each(?))", (kinds,)):
            kind_of[item] = (kind, name)
        chosen = [(project, item) for project, item in pairs if item in kind_of and wanted(project, *kind_of[item])]
        conn.execute("CREATE TEMP TABLE _charge_wanted AS SELECT CAST(json_extract(value, '$[0]') AS TEXT) AS project, "
                     "CAST(json_extract(value, '$[1]') AS INTEGER) AS item FROM json_each(?)", (json.dumps(chosen),))
        conn.execute("CREATE INDEX temp._charge_wanted_item ON _charge_wanted (project, item)")
        # the wanted parts of the segments the Period reaches, and each segment's wanted characters
        conn.execute(
            "CREATE TEMP TABLE _charge_parts AS SELECT g.id AS segment, cs.project, si.item, si.chars "
            "FROM _charge_streams cs CROSS JOIN startup_segments g ON g.stem = cs.stem AND g.agent_id = cs.agent_id "
            "CROSS JOIN startup_segment_items si ON si.segment = g.id "
            "CROSS JOIN _charge_wanted w ON w.project = cs.project AND w.item = si.item "
            "WHERE g.loaded_until > :lo AND g.loaded_from < :hi", {"lo": lo, "hi": hi})
        conn.execute("CREATE INDEX temp._charge_parts_segment ON _charge_parts (segment)")
        conn.execute(
            "CREATE TEMP TABLE _charge_segments AS SELECT g.id, g.stem, g.agent_id, g.zone, g.loaded_from, "
            "g.loaded_until, g.whole_rate, st.multi_root, p.project, p.mine "
            "FROM (SELECT segment, project, SUM(chars) AS mine FROM _charge_parts GROUP BY segment "
            "HAVING mine > 0) p JOIN startup_segments g ON g.id = p.segment "
            "JOIN startup_streams st ON st.stem = g.stem AND st.agent_id = g.agent_id")
        conn.execute(f"CREATE TEMP TABLE _charge_rated AS SELECT g.*, {_SEGMENT_RATE_SQL} AS rate "
                     "FROM _charge_segments g", {"lo": lo, "hi": hi})
        conn.execute("CREATE INDEX temp._charge_rated_stream ON _charge_rated (stem, agent_id)")
        live: dict[tuple[str, str], list] = {}  # Stream -> its segments with wanted characters
        for g in conn.execute("SELECT id, stem, agent_id, loaded_from, loaded_until, zone, mine FROM _charge_rated"):
            live.setdefault((g[1], g[2]), []).append(g)
        by_request: dict[str, RequestCharge] = {}
        plus_per_char: dict[int, float] = {}  # segment id -> surcharge per wanted character
        # a Request's wanted characters per zone are those of the segments live at its time
        requests = []
        for stem, agent in live:
            requests.extend(conn.execute(
                "SELECT rr.message_id, rr.stem, rr.agent_id, rr.ts_epoch, "
                "SUM(CASE g.zone WHEN 'front' THEN g.mine ELSE 0 END), "
                "SUM(CASE g.zone WHEN 'rest' THEN g.mine ELSE 0 END), "
                "rr.rate_front, rr.rate_rest, rr.chars_per_token, rr.scale "
                "FROM startup_request_rates rr CROSS JOIN _charge_rated g ON g.stem = rr.stem "
                "AND g.agent_id = rr.agent_id AND rr.ts_epoch >= g.loaded_from AND rr.ts_epoch < g.loaded_until "
                "JOIN requests r ON r.message_id = rr.message_id "
                "WHERE rr.stem = :stem AND rr.agent_id = :agent AND rr.ts_epoch >= :lo AND rr.ts_epoch < :hi "
                "GROUP BY rr.ts_epoch, rr.message_id", {"stem": stem, "agent": agent, "lo": lo, "hi": hi}))
        for (mid, stem, agent, ts, mf, mr, rf, rr, cpt, scale) in requests:
            cost = rf * mf + rr * mr
            tokens = (mf + mr) / cpt * scale
            plus = surcharge(mid, tokens, cost) if surcharge else 0.0
            by_request[mid] = RequestCharge(tokens, cost, plus)
            if plus:
                for g in live[stem, agent]:
                    if g[3] <= ts < g[4]:
                        plus_per_char[g[0]] = plus_per_char.get(g[0], 0.0) + plus / (mf + mr)
        conn.execute("CREATE TEMP TABLE _charge_plus AS SELECT CAST(json_extract(value, '$[0]') AS INTEGER) AS segment, "
                     "CAST(json_extract(value, '$[1]') AS REAL) AS plus FROM json_each(?)", (json.dumps(list(plus_per_char.items())),))
        conn.execute("CREATE INDEX temp._charge_plus_segment ON _charge_plus (segment)")
        by_item: dict[tuple[str, str, str], ItemCharge] = {}
        # a Session counts for an item when some Request of it carried a part of the item
        for project, item, cost, plus, sessions in conn.execute(
                "SELECT g.project, si.item, SUM(si.chars * g.rate), SUM(si.chars * COALESCE(p.plus, 0.0)), "
                "json_group_array(DISTINCT CASE WHEN si.chars * g.rate != 0 "
                "OR si.chars * COALESCE(p.plus, 0.0) != 0 THEN COALESCE(sl.logical_session_id, g.stem) END) "
                "FROM _charge_rated g JOIN _charge_parts si ON si.segment = g.id "
                "LEFT JOIN _charge_plus p ON p.segment = g.id LEFT JOIN session_links sl ON sl.stem = g.stem "
                "GROUP BY g.project, si.item"):
            sessions = set(json.loads(sessions)) - {None}
            if sessions:  # else no Request of the Period carried this item
                by_item[project, *kind_of[item]] = ItemCharge(cost, plus, sessions)
    finally:
        for table in _TEMP_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS temp.{table}")
    return Charges(by_request, by_item)
