"""Drain: Unused startup item. A skill, agent, MCP server or built-in tool loaded in a project's
sessions that was never used in that project over the period, nor in the 30 days up to its end when
the period is shorter. The avoidable amount is one figure,
the same one `claude-cost startup list` gives the item (ADR-0015), plus the Prompt tier surcharge its
removal would have saved: a Request that falls from above its model's Prompt tier threshold to at
or below it with every unused item gone saves the tier's extra on the rest of its cost, counted
once and split across the items by token share."""
from __future__ import annotations

from collections import defaultdict

from .. import localtime, pricing, startup, usage as usage_ledger
from ..projects import project_display_names
from .core import (DRAIN, LOOK_BACK_DAYS, CollapsibleCell, Detection, DetailTable, Covered, FindingContext, FindingDef,
                   format_avoidable)

TOP = 25  # table rows before the rest are summed into one


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def detect(ctx: FindingContext) -> Detection:
    if ctx.conn is None or not ctx.rows:
        return Detection([])
    lo = float("-inf") if ctx.period_start is None else ctx.period_start
    hi = float("inf") if ctx.period_end is None else ctx.period_end
    # many items are used every couple of weeks, so a short Period alone would call them unused
    judged_lo = lo if hi == float("inf") else min(lo, localtime.days_before(hi, LOOK_BACK_DAYS, ctx.tz))
    judged = usage_ledger.collect(ctx.conn, judged_lo, hi)
    usage = judged if judged_lo == lo else usage_ledger.collect(ctx.conn, lo, hi)  # the Period's own uses
    by_message = {r.message_id: r for r in ctx.rows}

    def surcharge(message_id: str, tokens: float, cost: float) -> float:
        """What the Request would also save without the unused items, when that takes it from above
        its model's Prompt tier threshold to at or below it: the tier's extra on the rest of its cost."""
        r = by_message.get(message_id)
        p = None if r is None else pricing.find_price(r.model, r.day, ctx.price_table)
        if p is None or p.tier_threshold is None or not r.context - tokens <= p.tier_threshold < r.context:
            return 0.0
        return max(0.0, r.cost - r.web_search_cost - cost) * (p.tier_mult - 1) / p.tier_mult

    charges = startup.charge_items(
        ctx.conn, lo, hi, lambda project, kind, name: not judged.used_in(project, kind, name), surcharge)
    covered = [Covered(m, c.cost + c.surcharge) for m, c in charges.requests.items()
               if m in by_message and (c.cost or c.surcharge)]
    items = {k: i for k, i in charges.items.items() if i.cost or i.surcharge}
    if not items:
        return Detection(covered)
    names = project_display_names(ctx.conn)  # needs every project: a name is told apart from its namesakes
    by_item: dict[tuple[str, str], list] = defaultdict(list)  # (kind, name) -> [(project, charge)]
    for (project, kind, name), i in items.items():
        by_item[(kind, name)].append((names.get(project, project), i))
    total = lambda pp: sum(i.cost + i.surcharge for _, i in pp)
    ranked = sorted(by_item.items(), key=lambda kv: (-total(kv[1]), kv[0]))
    table_rows = []
    for (kind, name), per_project in ranked[:TOP]:
        n = len(per_project)
        cells = tuple(f"{p}: {format_avoidable(i.cost + i.surcharge, estimated=True)}, {len(i.sessions)} session"
                      f"{'' if len(i.sessions) == 1 else 's'}"
                      for p, i in sorted(per_project, key=lambda x: (-(x[1].cost + x[1].surcharge), x[0])))
        table_rows.append((name, kind, CollapsibleCell(f"{n} project{'' if n == 1 else 's'}", cells),
                         str(usage.of(kind, name)[1]), format_avoidable(total(per_project), estimated=True)))
    if rest := ranked[TOP:]:
        table_rows.append((_count(len(rest), "more startup item"), "", "", "",
                         format_avoidable(sum(total(pp) for _, pp in rest), estimated=True)))
    projects = {project for project, _, _ in items}
    table = DetailTable(("Startup item", "Kind", "Unused in", "Used elsewhere", "Avoidable"), tuple(table_rows))
    return Detection(covered, f"{_count(len(by_item), 'unused startup item')} in "
                              f"{_count(len(projects), 'project')}", table)


FINDING = FindingDef(
    id="unused-startup-item", kind=DRAIN, title="Unused startup item",
    description="Skills, agents, MCP servers and built-in tools loaded in a project's sessions but "
                "never used in that project over the period, nor in the 30 days up to its end when the "
                "period is shorter.",
    formula="avoidable = the items' Startup context cost (estimated tokens x what each request paid "
            "per token for input, cache write and cache read, as in claude-cost startup list) plus, for a "
            "request that removing all its unused items takes from above its model's Prompt tier "
            "threshold to at or below it, (tier multiplier - 1) / tier multiplier of the rest of its "
            "cost (split across the items by token share); unused = not used in that project over the "
            "period, nor in the 30 days up to its end when the period is shorter",
    detect=detect, estimated=True)
