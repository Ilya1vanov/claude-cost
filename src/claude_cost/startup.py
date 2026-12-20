"""Startup ledger (#201, ADR-0015, ADR-0016): the one place that prices Startup items.

It works per Stream and never builds a row per Request and item. For each Request of the Period it
splits the Request's own tokens between the Stream's items at the front of the prompt (tools, system
prompt) and the rest (reminders): the cache read covers the front first, what is written follows
the read, the remainder was sent uncached. Each zone's cost per character is added up over the
Stream's Requests in spans, one span per moment the item set changes; an item's cost is then its
characters times the sums of the spans that carried it. Output is never charged."""
from __future__ import annotations

import bisect
import sqlite3
import statistics
from dataclasses import dataclass, field

from .sql import CONTEXT_SQL, NOT_ADVISOR_SQL
from .tokens import chars_per_token, estimate_tokens

KINDS = ("system", "tool", "mcp", "skill", "agent", "instructions", "reminders")
DEFAULT_TOP = 30  # rows `claude-cost startup` shows unless told otherwise
ZONES = ("front", "rest")

_REQUESTS_SQL = f"""
SELECT r.session_id AS stem, COALESCE(s.agent_id, '') AS agent, r.ts_epoch, r.model,
       r.input_tokens, r.cache_read_tokens, r.cache_write_5m_tokens, r.cache_write_1h_tokens,
       r.cost_input, r.cost_cache_write_5m, r.cost_cache_write_1h, r.cost_cache_read,
       {CONTEXT_SQL} AS context
FROM requests r LEFT JOIN request_surface s ON s.message_id = r.message_id
WHERE r.ts_epoch >= ? AND r.ts_epoch < ? AND {NOT_ADVISOR_SQL}
  AND EXISTS (SELECT 1 FROM startup_items i WHERE i.stem = r.session_id
              AND i.agent_id = COALESCE(s.agent_id, ''))
ORDER BY r.session_id, COALESCE(s.agent_id, ''), r.ts_epoch"""

# the model of each Stream's first Request, whatever the Period: tokens per start use it
_FIRST_MODEL_SQL = f"""
SELECT stem, agent, model FROM (
  SELECT r.session_id AS stem, COALESCE(s.agent_id, '') AS agent, r.model,
         ROW_NUMBER() OVER (PARTITION BY r.session_id, COALESCE(s.agent_id, '') ORDER BY r.ts_epoch) AS n
  FROM requests r LEFT JOIN request_surface s ON s.message_id = r.message_id
  WHERE {NOT_ADVISOR_SQL}) WHERE n = 1"""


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


@dataclass(frozen=True)
class Report:
    rows: list[ItemRow]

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
    tokens: list[int] = field(default_factory=list)
    main: float = 0.0
    sub: float = 0.0
    last: float = 0.0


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


def report(conn: sqlite3.Connection, lo: float, hi: float, kinds=None) -> Report:
    """The Startup items of the Streams that made a Request in [lo, hi), costliest first."""
    items: dict[tuple[str, str], list] = {}
    for row in conn.execute("SELECT stem, agent_id, kind, name, zone, ts_epoch, chars FROM startup_items"):
        items.setdefault((row["stem"], row["agent_id"]), []).append(row)
    first_model = {(r["stem"], r["agent"]): r["model"] for r in conn.execute(_FIRST_MODEL_SQL)}
    aggs: dict[tuple[str, str], _Agg] = {}
    requests: dict[tuple[str, str], list] = {}
    for r in conn.execute(_REQUESTS_SQL, (lo, hi)):
        requests.setdefault((r["stem"], r["agent"]), []).append(r)
    for key, reqs in requests.items():
        parts = items[key]
        marks = sorted({p["ts_epoch"] for p in parts})
        cum = {z: [sum(p["chars"] for p in parts if p["zone"] == z and p["ts_epoch"] <= m) for m in marks]
               for z in ZONES}
        rate = {z: [0.0] * len(marks) for z in ZONES}  # summed cost per character of each span
        last = [0.0] * len(marks)
        for r in reqs:
            k = bisect.bisect_right(marks, r["ts_epoch"])
            if k == 0:
                continue
            cpt = chars_per_token(r["model"], "startup")
            front, rest = cum["front"][k - 1], cum["rest"][k - 1]
            cost = _split(r, front / cpt, rest / cpt)
            for z, c, chars in zip(ZONES, cost, (front, rest)):
                if chars:
                    rate[z][k - 1] += c / chars
            last[k - 1] = r["ts_epoch"]
        suffix_rate = {z: [sum(rate[z][j:]) for j in range(len(marks))] for z in ZONES}
        suffix_last = [max(last[j:]) for j in range(len(marks))]
        per_item: dict[tuple[str, str], list[float]] = {}  # (kind, name) -> [chars, cost, last]
        for p in parts:
            j = marks.index(p["ts_epoch"])
            if not suffix_last[j]:
                continue  # no Request of the Period carried this part
            acc = per_item.setdefault((p["kind"], p["name"]), [0, 0.0, 0.0])
            acc[0] += p["chars"]
            acc[1] += p["chars"] * suffix_rate[p["zone"]][j]
            acc[2] = max(acc[2], suffix_last[j])
        model = first_model.get(key) or reqs[0]["model"]
        for item, (chars, cost, seen) in per_item.items():
            agg = aggs.setdefault(item, _Agg())
            agg.tokens.append(estimate_tokens(chars, model, "startup"))
            if key[1]:
                agg.sub += cost
            else:
                agg.main += cost
            agg.last = max(agg.last, seen)
    rows = [ItemRow(kind, name, round(statistics.median(a.tokens)), min(a.tokens), max(a.tokens),
                    a.main + a.sub, a.main, a.sub, a.last)
            for (kind, name), a in aggs.items() if kinds is None or kind in kinds]
    return Report(sorted(rows, key=lambda r: (-r.cost, r.kind, r.name)))
