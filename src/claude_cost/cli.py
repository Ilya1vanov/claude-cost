"""CLI: thin adapter over the query service. Add a command = add a subparser + a function."""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime, timedelta
from functools import partial
from importlib import metadata
from pathlib import Path
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from . import ingest as ingest_mod
from . import pricing
from . import store
from . import compact as compact_mod
from . import config as config_mod
from . import releases as releases_mod
from . import nouns
from . import root_ops
from .progress import Progress, quiet
from .installer import Dashboard, InstallError, Installer, UvToolInstaller
from .config import Config, ConfigError, load_config
from .findings import DRAIN, all_thresholds, format_avoidable, NOT_ADDITIVE_NOTE, OPPORTUNITY, RENAMED_IDS
from .startup import KINDS as STARTUP_KINDS
from .startup import DEFAULT_TOP as STARTUP_TOP
from .query import DEFAULT_PERIOD_MODE, EXTENSION_KINDS, PeriodComparison, QueryService
from .root_ops import RootManager
from .roots import DataRootInfo, RootError, match_root, select_roots
from .session_filters import SessionFilters
from .spotlights import AmbiguousSpotlightError, SpotlightError, UnknownSessionError

NO_DATA = "no data yet; run: claude-cost ingest"
NEEDS_REREAD = "the store needs one re-read after the update; run: claude-cost ingest"
UPDATE_NOTICE = "Update available: run `claude-cost update`"
HOST = "127.0.0.1"  # never bind anywhere else: prompts and titles stay on the machine


def _version() -> str:
    try:
        return metadata.version("claude-cost")
    except metadata.PackageNotFoundError:
        return "unknown"


def _now(config: Config) -> datetime:
    return datetime.now(ZoneInfo(config.timezone) if config.timezone else None).astimezone()


def _open(config: Config, selected: Sequence[DataRootInfo] | None = None, schema: bool = False,
          filters: SessionFilters = SessionFilters()) -> QueryService:
    """A service on the store, scoped to the `selected` Data roots (None = all); callers ingest
    first (which creates the schema), or pass `schema=True` to migrate instead."""
    return QueryService(store.connect(config.store_path, schema=schema), config.timezone, filters=filters,
                        roots=None if selected is None or len(selected) == len(config.roots)
                        else [r.path for r in selected],  # all roots: no scope
                        price_table=pricing.build_table(config.prices),
                        thresholds=config.thresholds,
                        compare_model=config.fable_compare_model,
                        key_pattern=config.spotlight_key_pattern)


def format_findings(findings) -> str:
    """Drains then Opportunities; avoidable is per finding, never totalled."""
    lines = []
    for kind, heading in ((DRAIN, "Drains"), (OPPORTUNITY, "Opportunities")):
        lines.append(f"{heading}:")
        group = [f for f in findings if f.kind == kind]
        for f in group:
            avoid = "n/a" if f.avoidable is None else format_avoidable(f.avoidable, f.avoidable_high, f.estimated)
            lines.append(f"  {f.title}: attributed ${f.attributed:.2f}, avoidable {avoid} "
                         f"({len(f.requests)} requests, {len(f.sessions)} sessions)")
            if f.formula:
                lines.append(f"    {f.formula}" + (f" [{f.detail}]" if f.detail else ""))
            if f.table:  # one line per row; a collapsible cell shows its summary
                lines += ["    " + "  ".join(c if isinstance(c, str) else c.summary for c in row)
                          for row in f.table.rows]
        if not group:
            lines.append("  none")
    lines.append(NOT_ADDITIVE_NOTE)
    return "\n".join(lines)


def findings_json(findings) -> list[dict]:
    """Findings in text order; avoidable stays a low-high range per finding, never totalled."""
    return [{"id": f.id, "kind": f.kind, "title": f.title, "attributed": f.attributed,
             "avoidable_low": f.avoidable,
             "avoidable_high": None if f.avoidable is None else
             (f.avoidable if f.avoidable_high is None else f.avoidable_high),
             "estimated": f.estimated,
             "requests": len(f.requests), "sessions": len(f.sessions),
             "formula": f.formula, "detail": f.detail}
            for kind in (DRAIN, OPPORTUNITY) for f in findings if f.kind == kind]


def cmd_drains(config: Config, now: datetime, out, err, since: str | None,
               selected: Sequence[DataRootInfo] | None = None, as_json: bool = False, clock=None) -> int:
    with _reporting(err, clock) as progress:
        svc = _service(config, selected)
        start = nouns.parse_start("--since", since, now, svc.tz) if since else None
        _echo_filters(selected if selected is not None else config.roots, err,
                      f"Period: {start.isoformat()} to {svc.today(now)} (custom)" if start else "Period: all time", svc=svc)
        found = svc.findings(start, progress=progress)
    print(json.dumps(findings_json(found), indent=2) if as_json else format_findings(found), file=out)
    return 0


def format_compact(analysis) -> str:
    """Compact threshold per model: T, source, sample size, payback and the cost-vs-T curve."""
    if analysis.global_ is None:
        return "No compactions observed yet, so no Compact threshold can be learned."
    lines = []
    for m in (*analysis.models, analysis.global_):
        label = m.model or "all models (global)"
        payback = "n/a" if m.payback_requests is None else f"{m.payback_requests:,.0f} requests"
        lines.append(f"{label}: Compact threshold {m.threshold:,} tokens ({m.source}), "
                     f"{m.sample_size} compactions, p75 compaction ${m.compaction_cost:.2f}, "
                     f"payback {payback}, autoCompactWindow {m.autocompact_window:,}"
                     + (f" ({m.window_note})" if m.window_note else ""))
        if m.model is None or m.source == "model":
            lines.append("  cost vs threshold: " + ", ".join(
                f"{c.threshold // 1000}K=${c.cost:.2f}" for c in m.curve) +
                f" (observed ${m.actual_cost:.2f})")
    lines.append(f"Claude Code settings (autocompact fires {analysis.AUTOCOMPACT_OFFSET:,} "
                 "tokens before the window):")
    lines.append(analysis.model_settings_json())
    return "\n".join(lines)


def cmd_compact(config: Config, out, err, selected: Sequence[DataRootInfo] | None = None,
                as_json: bool = False) -> int:
    svc = _service(config, selected)
    _echo_filters(selected if selected is not None else config.roots, err, "Period: all time", svc=svc)
    analysis = svc.compact_thresholds()
    print(compact_mod.to_json(analysis) if as_json else format_compact(analysis), file=out)
    return 0


def _reporting(err, clock: Callable[[], float] | None = None):
    """Progress on `err` for the steps of one command (a quiet callback when there is no `err`). A test
    passes `clock`, which also stops the spinner's redraw thread."""
    if err is None:
        return contextlib.nullcontext(quiet)
    return Progress(err, clock=clock, redraw=False) if clock else Progress(err)


def _ingest(config: Config, now: datetime, err=None, rebuild: bool = False,
            roots: list[Path] | None = None, clock=None) -> int:
    """Run ingest (of `roots`, default every Data root); on the first run print retention warnings to
    `err`, and show progress there when it takes a while."""
    conn = store.connect(config.store_path)
    try:
        if err is not None and ingest_mod.is_first_run(conn):
            for warning in ingest_mod.retention_warnings(roots or config.data_roots):
                print(warning, file=err)
        run = partial(ingest_mod.ingest, conn, roots or config.data_roots, rebuild=rebuild, now=now,
                      price_table=pricing.build_table(config.prices),
                      desktop_stores=config.desktop_stores,
                      compact_settings=tuple(config.thresholds.get(n, all_thresholds()[n].default)
                                             for n in ("compact_min_sample", "compact_step")),
                      key_pattern=config.spotlight_key_pattern,
                      root_order=config.data_roots)
        with _reporting(err, clock) as progress:
            return run(progress=progress)
    finally:
        conn.close()


def _never_ingested(config: Config) -> bool:
    if not config.store_path.exists():
        return True
    conn = store.connect(config.store_path)
    try:
        return ingest_mod.is_first_run(conn)
    finally:
        conn.close()


def _service(config: Config, selected: Sequence[DataRootInfo] | None = None,
             filters: SessionFilters = SessionFilters()) -> QueryService:
    """A service on the store as the last ingest left it (ADR-0018): reads never ingest. A store that
    was never ingested, or that still needs its one re-read after an update, is not ready."""
    if not config.store_path.exists():  # connect would create it
        raise store.StoreError(NO_DATA)
    conn = store.connect(config.store_path)  # migrates an older store
    try:
        if ingest_mod.is_first_run(conn):
            raise store.StoreError(NO_DATA)
        if ingest_mod.pending_reread(conn):
            raise store.StoreError(NEEDS_REREAD)
    finally:
        conn.close()
    return _open(config, selected, filters=filters)


def _opener(config: Config, selected: Sequence[DataRootInfo]):
    """The `open_service` of a noun that takes Session filters (see `nouns.open_scope`)."""
    return lambda progress, filters=SessionFilters(): _service(config, selected, filters)


def _filter_values(args, env: Mapping[str, str]) -> nouns.FilterValues:
    """The Session filter flags as given; a command without one of them leaves it None."""
    return nouns.FilterValues(sessions=getattr(args, "session", None), projects=getattr(args, "project", None),
                              started_since=getattr(args, "started_since", None), home=config_mod.home(env))


def cmd_ingest(config: Config, now: datetime, out, err, rebuild: bool, roots: list[Path] | None = None,
               clock=None, as_json: bool = False) -> int:
    total = _ingest(config, now, err, rebuild, roots, clock=clock)
    if as_json:
        print(json.dumps({"requests": total}), file=out)
    else:
        print(f"Ingested: {total} requests in the store", file=out)
    return 0


def _echo_last_ingest(svc: QueryService, err) -> None:
    """`Last ingest:` on stderr, in the configured timezone: the store is as that ingest left it."""
    print(nouns.last_ingest_line(svc), file=err)


def _echo_filters(selected: Sequence[DataRootInfo], err, *lines: str, svc: QueryService) -> None:
    """The filters a command used, on stderr so stdout is unchanged for scripts: its own `lines`,
    then `Data roots:` (even with one root), then `Last ingest:`."""
    for line in (*lines, nouns.roots_line([r.name for r in selected])):
        print(line, file=err)
    _echo_last_ingest(svc, err)


def _echo_scope(scope: nouns.Scope, err, svc: QueryService) -> None:
    """A deprecated bare command's filters, the same lines its `list` prints (without a Sort line)."""
    for line in scope.header_lines():
        print(line, file=err)
    _echo_last_ingest(svc, err)


def cmd_today(config: Config, now: datetime, out, err, selected: Sequence[DataRootInfo],
              as_json: bool = False) -> int:
    svc = _service(config, selected)
    day = svc.today(now)
    _echo_filters(selected, err, f"Period: {day.isoformat()} (today)", svc=svc)
    spend = svc.daily_spend(day, day)[0]
    if as_json:
        print(json.dumps({"date": day.isoformat(), "cost": spend.cost, "requests": spend.requests}, indent=2),
              file=out)
        return 0
    print(f"Today ({day.isoformat()}): ${spend.cost:.2f} across {spend.requests} requests", file=out)
    return 0


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):.2f}"


def _cost(x: float) -> str:
    """A total, as opposed to `_money`'s signed change."""
    return f"${x:.2f}"


def format_week(c: PeriodComparison) -> str:
    partial = f" (partial: {c.elapsed_days} of {c.period_days} days)" if c.partial else ""
    pct = "n/a" if c.delta_pct is None else f"{c.delta_pct:+.1f}%"
    lines = [f"Week {c.current.start}..{c.current.end}{partial} vs {c.baseline.start}..{c.baseline.end}",
             f"Cost: ${c.current_cost:.2f} vs ${c.baseline_cost:.2f} ({_money(c.delta_cost)}, {pct})",
             "Cost components:"]
    lines += [f"  {x.name}: ${x.current:.2f} vs ${x.baseline:.2f}" for x in c.components]
    for title, rows in (("Top sessions:", c.top_sessions), ("Top projects:", c.top_projects)):
        lines.append(title)
        lines += [f"  {r.key}: ${r.cost:.2f} ({r.requests} requests)" for r in rows] or ["  none"]
    return "\n".join(lines)


def week_json(c: PeriodComparison) -> dict:
    period = lambda p: {"start": p.start.isoformat(), "end": p.end.isoformat()}
    ranked = lambda rows: [{"key": r.key, "cost": r.cost, "requests": r.requests} for r in rows]
    return {"current": period(c.current), "baseline": period(c.baseline), "partial": c.partial,
            "elapsed_days": c.elapsed_days, "period_days": c.period_days,
            "current_cost": c.current_cost, "baseline_cost": c.baseline_cost,
            "delta_cost": c.delta_cost, "delta_pct": c.delta_pct,
            "components": [{"name": x.name, "current": x.current, "baseline": x.baseline}
                           for x in c.components],
            "top_sessions": ranked(c.top_sessions), "top_projects": ranked(c.top_projects)}


def cmd_week(config: Config, now: datetime, out, err, selected: Sequence[DataRootInfo],
             as_json: bool = False) -> int:
    service = _service(config, selected)
    c = service.period_comparison("week", now, top_n=config.top_n)
    _echo_filters(selected, err, f"Period: {c.current.start} to {c.current.end} (week) "
                                 f"vs Baseline {c.baseline.start} to {c.baseline.end}", svc=service)
    print(json.dumps(week_json(c), indent=2) if as_json else format_week(c), file=out)
    return 0


def cmd_extensions(config: Config, now: datetime, out, err, period: str, top: int | None,
                   as_json: bool, kinds: tuple[str, ...], selected: Sequence[DataRootInfo],
                   legacy_skills: bool = False, clock=None) -> int:
    """`legacy_skills`: the deprecated `skills` alias keeps its old table and JSON shape."""
    with _reporting(err, clock) as progress:
        svc = _service(config, selected)
        current, _ = nouns.resolve_period_options(period, None, None, now, svc.tz)
        _echo_scope(nouns.Scope(current, period, kinds, EXTENSION_KINDS, (),
                                tuple(r.name for r in selected)), err, svc)
        rows = svc.top_extensions(current, kinds, top, progress)
    if as_json:
        dicts = [dataclasses.asdict(r) for r in rows]
        if legacy_skills:
            dicts = [{"skill": d.pop("name"), **{k: v for k, v in d.items() if k != "kind"}} for d in dicts]
        print(json.dumps(dicts, indent=2), file=out)
        return 0
    est = lambda r: "~" if r.kind == "mcp" else ""  # MCP result cost is an Estimated figure
    avg = lambda r: "—" if r.avg_per_invocation is None else f"{est(r)}${r.avg_per_invocation:.2f}"
    if legacy_skills:
        width = max([len("skill")] + [len(r.name) for r in rows])
        print(f"{'skill':<{width}}  {'cost':>10}  {'requests':>8}  {'share':>6}  {'invocations':>11}  "
              f"{'avg/invocation':>14}", file=out)
        for r in rows:
            print(f"{r.name:<{width}}  {'$%.2f' % r.cost:>10}  {r.requests:>8}  {r.share:>6.1%}  "
                  f"{r.invocations:>11}  {avg(r):>14}", file=out)
        return 0
    width = max([len("name")] + [len(r.name) for r in rows])
    print(f"{'kind':<5}  {'name':<{width}}  {'cost':>10}  {'requests':>8}  {'share':>6}  "
          f"{'invocations':>11}  {'avg/invocation':>14}", file=out)
    for r in rows:
        print(f"{r.kind:<5}  {r.name:<{width}}  {est(r) + '$%.2f' % r.cost:>10}  {r.requests:>8}  "
              f"{r.share:>6.1%}  {r.invocations:>11}  {avg(r):>14}", file=out)
    return 0


_fmt_tokens, _count = nouns.fmt_tokens, nouns.fmt_count


def cmd_startup(config: Config, now: datetime, out, err, period: str, top: int | None, show_all: bool,
                as_json: bool, kinds: tuple[str, ...] | None, selected: Sequence[DataRootInfo], clock=None) -> int:
    """Startup items with their estimated tokens per start and Startup context cost. Only data goes
    to stdout; the cut-list and empty-Period notes go to stderr."""
    with _reporting(err, clock) as progress:
        svc = _service(config, selected)
        current, _ = nouns.resolve_period_options(period, None, None, now, svc.tz)
        _echo_scope(nouns.Scope(current, period, kinds or STARTUP_KINDS, STARTUP_KINDS, (),
                                tuple(r.name for r in selected)), err, svc)
        report = svc.startup(current, kinds, progress)
    rows = report.rows if show_all else report.rows[:top or STARTUP_TOP]
    day = lambda epoch: svc.local_time(epoch).date().isoformat()
    if not report.rows:
        print(f"claude-cost: no startup items in {current}", file=err)
    elif len(rows) < len(report.rows):
        print(f"claude-cost: showing {len(rows)} of {len(report.rows)} startup items; "
              "use --top N for more or --all for every one", file=err)
    if as_json:
        print(nouns.startup_json(report, rows, current, day), file=out)
        return 0
    if not rows:
        return 0
    money = lambda x: f"~${x:.2f}"
    width = max([len("name")] + [len(r.name) for r in rows])
    print(f"{'kind':<12}  {'name':<{width}}  {'tokens':>7}  {'cost':>8}  {'main':>8}  {'subagent':>8}  "
          f"{'loaded':>6}  {'used':>4}  {'uses':>5}  last loaded", file=out)
    for r in rows:
        print(f"{r.kind:<12}  {r.name:<{width}}  {_fmt_tokens(r.tokens):>7}  {money(r.cost):>8}  "
              f"{money(r.main_cost):>8}  {money(r.subagent_cost):>8}  "
              f"{r.loaded:>6}  {_count(r.used):>4}  {_count(r.uses):>5}  {day(r.last_loaded)}", file=out)
    print(f"claude-cost: unaccounted tokens {_fmt_tokens(report.unaccounted_median)} per start", file=err)
    return 0


def _kinds_parser(allowed: tuple[str, ...], example: str = ""):
    """An argparse type for a comma-separated `--kind` list drawn from `allowed`."""
    def parse(value: str) -> tuple[str, ...]:
        kinds = tuple(dict.fromkeys(k.strip() for k in value.split(",")))
        bad = [k for k in kinds if k not in allowed]
        if bad:
            raise argparse.ArgumentTypeError(
                f"unknown kind {bad[0]!r}; choose from {', '.join(allowed)}"
                + (f". Example: {example}" if example else ""))
        return kinds
    return parse


def _list_by(noun: str, report: type[nouns.Report], item: str = "<item>", only: str | None = None):
    """The argparse type of `<noun> list --by`. A list makes no groups but `only`, a Plugin on
    `startup list` (ADR-0017); any other value exits 2 and names a `show --by` command that runs."""
    def parse(value: str) -> str:
        if value == only:
            return value
        dim = value if value in report.by else "model"
        raise argparse.ArgumentTypeError(
            (f"a list splits by {only} only" if only else "a list has no --by")
            + f"; for one item's Breakdown use `claude-cost {noun} show {item} --by {dim}`"
            + ("" if value in report.by else f" (DIM: {', '.join(report.by)})"))
    return parse


_startup_kinds = _kinds_parser(STARTUP_KINDS, "claude-cost startup --kind tool,system")
_kinds = _kinds_parser(EXTENSION_KINDS)


def cmd_prices(config: Config, now: datetime, out, err, as_json: bool = False) -> int:
    svc = _service(config)
    _echo_last_ingest(svc, err)
    if as_json:
        print(json.dumps({"prices": [{**dataclasses.asdict(r), "effective_from": r.effective_from.isoformat()}
                                     for r in svc.price_table()],
                          "unpriced": svc.unpriced_models()}, indent=2), file=out)
        return 0
    print("Prices in effect ($ per million tokens)", file=out)
    print(f"{'model':<22}{'from':<12}{'input':>8}{'output':>8}{'write5m':>9}{'write1h':>9}"
          f"{'read':>8}  note", file=out)
    for r in svc.price_table():
        note = " ".join(x for x in (r.tier_note, "(config)" if r.source == "config" else "") if x)
        print(f"{r.model:<22}{r.effective_from.isoformat():<12}{r.input:>8.4g}{r.output:>8.4g}"
              f"{r.cache_write_5m:>9.4g}{r.cache_write_1h:>9.4g}{r.cache_read:>8.4g}  {note}".rstrip(),
              file=out)
    fee = pricing.web_search_fee(svc.today(now))
    print(f"web search: ${fee:g} per search (not tokens)", file=out)
    unpriced = svc.unpriced_models()
    print("Unpriced models found: " + (", ".join(unpriced) if unpriced else "none"), file=out)
    return 0


_summary_json = nouns.SpotlightsReport.row_json


def _print_spotlight_detail(detail, as_json: bool, out) -> None:
    if as_json:
        included = [{"id": i.id, "name": i.name, "kind": i.kind, "cost": round(i.cost, 4), "sessions": i.sessions}
                    for i in detail.included]
        members = [{"id": m.session_id, "label": m.label, "cost": round(m.cost, 4),
                    "requests": m.requests, "joined_as": m.joined_as, "picked": m.picked,
                    "key_matched": m.key_matched, "via": m.via} for m in detail.sessions]
        dismissed = [{"id": d.session_id, "label": d.label, "cost": round(d.cost, 4)} for d in detail.dismissed]
        suggested = [{"id": x.session_id, "label": x.label, "cost": round(x.cost, 4),
                      "field": x.field, "snippet": x.snippet} for x in detail.suggested]
        print(json.dumps({**_summary_json(detail.summary), "picked": list(detail.picked),
                          "included": included, "members": members, "suggested": suggested,
                          "dismissed": dismissed}, indent=2), file=out)
        return
    summary = detail.summary
    key = f"  key {summary.key}" if summary.key and summary.key != summary.name else ""
    lock = "  locked" if summary.locked else ""
    print(f"{summary.id}  {summary.name}{key}  {summary.kind}{lock}  {_cost(summary.total)}  "
          f"{summary.sessions} sessions, {summary.requests} requests", file=out)
    for inc in detail.included:
        print(f"  includes {inc.name}  {_cost(inc.cost)}  {inc.sessions} sessions", file=out)
    for m in detail.sessions:
        print(f"  {m.session_id}  {_cost(m.cost)}  {m.label}  [{m.joined_as}]", file=out)
    for x in detail.suggested:
        print(f"  suggested {x.session_id}  {_cost(x.cost)}  {x.label}  {x.field}: {x.snippet}", file=out)
    for d in detail.dismissed:
        print(f"  dismissed {d.session_id}  {_cost(d.cost)}  {d.label}", file=out)


def _print_suggestions(groups, as_json: bool, out) -> None:
    if as_json:
        print(json.dumps([{"key": g.key, "spotlight": g.spotlight_id, "name": g.name,
                           "suggested": [{"id": x.session_id, "label": x.label, "cost": round(x.cost, 4),
                                          "field": x.field, "snippet": x.snippet} for x in g.suggested]}
                          for g in groups], indent=2), file=out)
        return
    for g in groups:
        target = g.spotlight_id or "no Auto-spotlight yet"
        print(f"{g.key}  ({target})", file=out)
        for x in g.suggested:
            print(f"  {x.session_id}  {_cost(x.cost)}  {x.label}  {x.field}: {x.snippet}", file=out)


def _print_session_search(found, as_json: bool, out) -> None:
    if as_json:
        print(json.dumps([{"id": c.session_id, "label": c.label, "cost": round(c.cost, 4), "kind": c.kind}
                          for c in found], indent=2), file=out)
        return
    for c in found:
        kind = f"  [{c.kind}]" if c.kind else ""
        print(f"{c.session_id}  {_cost(c.cost)}  {c.label}{kind}", file=out)


def _spotlight_object(defn, dry_run: bool = False) -> dict:
    """The fields `spotlight list --json` shares with every changing command."""
    return {"id": defn.id, "name": defn.name, "key": defn.key, "kind": defn.kind, "locked": defn.locked,
            **({"dry_run": True} if dry_run else {})}


def _spotlight_changed(svc, before, ref: str, args, out, err, sentence: str, deleted: bool = False, **fields) -> None:
    """Print the changed Spotlight's id (or its JSON object) on stdout and `sentence` on stderr.
    `sentence` may hold `{name}` and `{id}` (the Spotlight's name after the change and its id) and `fields`."""
    defn = before if deleted else svc.identify_spotlight(before.id if before else ref) or before
    if defn is None:  # the change is committed but the Spotlight can no longer be read back
        sp_id = ref
        print(json.dumps({"id": sp_id}) if args.json else sp_id, file=out)
        print(sentence.format(name=sp_id, id=sp_id, **{"key": sp_id, **fields}), file=err)
        return
    if "key" in fields and defn.key:  # echo the stored key, not what was typed
        fields["key"] = defn.key
    print(json.dumps(_spotlight_object(defn)) if args.json else defn.id, file=out)
    print(sentence.format(name=defn.name, id=defn.id, **fields), file=err)


# Each changing subcommand that edits an existing Spotlight: the QueryService operation and what it says on stderr.
_SPOTLIGHT_EDITS = {
    "dismiss-key": ("dismiss_key", "Dismissed key {key}: Spotlight {name} ({id})"),
    "restore-key": ("restore_key", "Restored key {key}: Spotlight {name} ({id})"),
    "rename": ("rename_spotlight", "Renamed Spotlight {id} to {name}"),
    "lock": ("lock_spotlight", "Locked Spotlight {name} ({id})"),
    "unlock": ("unlock_spotlight", "Unlocked Spotlight {name} ({id})"),
    "add": ("add_sessions", "Picked {n} session(s) in Spotlight {name} ({id})"),
    "remove": ("remove_session", "Removed {n} session(s) from Spotlight {name} ({id})"),
    "restore": ("restore_session", "Restored {n} session(s) in Spotlight {name} ({id})"),
    "include": ("include_spotlight", "Spotlight {name} now includes {n} Spotlight(s)"),
    "exclude": ("exclude_spotlight", "Spotlight {name} no longer includes {n} Spotlight(s)"),
}


def _ask_on_stderr(prompt: str) -> str:
    """The default `ask`: the prompt goes to stderr so it never lands in redirected stdout."""
    print(prompt, end="", file=sys.stderr, flush=True)
    return input()


def cmd_spotlight(args, config: Config, out, err,
                  selected: Sequence[DataRootInfo] | None = None, ask: Callable[[str], str] = _ask_on_stderr,
                  is_terminal: Callable[[], bool] = lambda: sys.stdin.isatty()) -> int:
    """`spotlight` group: each subcommand calls the QueryService operation the web uses, which
    validates names and Sessions and raises SpotlightError."""
    action = args.spotlight_action
    if action == "delete":  # no ingest and no store creation: a refused or previewed delete changes nothing
        if not config.store_path.exists():
            raise SpotlightError(f"no Spotlight named {args.name!r}")
        svc = _open(config, selected, schema=True)  # migrates an older store; still no ingest
    else:
        svc = _service(config, selected)  # reads the store as the last ingest left it
    if action in ("list", "show", "suggestions", "search"):
        dismissed = action == "list" and args.dismissed
        if args.json or dismissed:  # Dismissed keys are not per root
            _echo_last_ingest(svc, err)
        else:
            _echo_filters(selected if selected is not None else config.roots, err, svc=svc)
    if action == "list" and args.dismissed:
        rows = svc.dismissed_key_rows()
        if args.json:
            print(json.dumps([{"key": k, "id": i, "name": n} for k, i, n in rows], indent=2), file=out)
        else:
            for k, i, n in rows:
                print(f"{i}  {n}  key {k}" if n != k else f"{i}  {n}", file=out)
    elif action == "show":
        try:
            detail = svc.spotlight(args.name)
        except KeyError:
            raise SpotlightError(f"no Spotlight named {args.name!r}") from None
        _print_spotlight_detail(detail, args.json, out)
    elif action == "suggestions":
        _print_suggestions(svc.suggestions(), args.json, out)
    elif action == "search":
        _print_session_search(svc.search_sessions(args.text, ""), args.json, out)
    elif action == "create":
        sp_id = svc.create_spotlight(args.name, args.session, args.include)
        _spotlight_changed(svc, None, sp_id, args, out, err, "Created Spotlight {name} (id {id})")
    elif action == "delete":
        sp_id = svc.resolve_spotlight(args.name)  # an unknown Spotlight fails before any flag matters
        before = svc.identify_spotlight(sp_id)
        if args.dry_run:
            if args.json:
                print(json.dumps(_spotlight_object(before, dry_run=True)), file=out)
            else:
                print(f"would delete Spotlight {args.name} (id {sp_id})", file=out)
            return 0
        if not args.yes:
            answer = _confirm(ask, is_terminal, f"Delete Spotlight {before.name} (id {sp_id})? [y/N] ")
            if answer == "no terminal":
                print(f"claude-cost: no terminal to confirm on, so Spotlight {args.name} was not deleted. "
                      "Add --yes to delete it, or --dry-run to preview.", file=err)
                return 2
            if answer in ("no", "ended"):
                print("Cancelled. Nothing was changed.", file=err)
                return 0
        svc.delete_spotlight(args.name)
        _spotlight_changed(svc, before, sp_id, args, out, err, "Deleted Spotlight {name} (id {id})", deleted=True)
    else:  # every action in _SPOTLIGHT_EDITS
        method, sentence = _SPOTLIGHT_EDITS[action]
        op = getattr(svc, method)
        ref = args.key if action.endswith("-key") else args.name
        before = svc.identify_spotlight(ref)
        items = (args.other if action in ("include", "exclude")
                 else args.session if action in ("add", "remove", "restore") else [])
        if action == "rename":
            op(ref, args.new_name)
        elif action == "add":
            op(ref, items, create=False)
        elif items:  # remove, restore, include, exclude: all or nothing
            with svc.atomic():
                for item in items:
                    op(ref, item)
        else:
            op(ref)
        n = len(items)
        if action == "restore":  # count the dismissals undone, not the ids given
            after = svc.identify_spotlight(before.id if before else ref)
            n = len(set(before.dismissed) - set(after.dismissed)) if before and after else n
            if n == 0:
                sentence = "Nothing to restore in Spotlight {name} ({id}): no such dismissed session"
        _spotlight_changed(svc, before, ref, args, out, err, sentence, key=ref, n=n)
    return 0


# Select the first Chrome tab on the dashboard's origin, raise its window and reload it.
# Never launches Chrome: a closed Chrome means there is no tab to reuse.
_FOCUS_TAB_SCRIPT = """
on run argv
    set prefix to item 1 of argv
    if application "Google Chrome" is not running then return "none"
    tell application "Google Chrome"
        repeat with w in windows
            set i to 0
            repeat with t in tabs of w
                set i to i + 1
                if URL of t starts with prefix then
                    set active tab index of w to i
                    set index of w to 1
                    tell t to reload
                    activate
                    return "focused"
                end if
            end repeat
        end repeat
    end tell
    return "none"
end run
"""


def _focus_chrome_tab(url: str) -> bool:
    """True when an open Chrome tab on `url`'s origin was focused and reloaded (macOS only).
    Any failure, such as macOS denying control of Chrome, is False so the caller opens a tab."""
    if sys.platform != "darwin":
        return False
    try:
        done = subprocess.run(["osascript", "-e", _FOCUS_TAB_SCRIPT, url],
                              capture_output=True, text=True, timeout=60)  # room for the first-run macOS prompt
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and done.stdout.strip() == "focused"


def _probe_server(url: str) -> str | None:
    """What GET /healthz answers on `url`, "" when something else holds the port, None when nothing does."""
    import http.client
    import urllib.error
    import urllib.request
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a system proxy
    try:
        with direct.open(f"{url}healthz", timeout=1) as response:
            return response.read(64).decode(errors="replace")
    except urllib.error.HTTPError:
        return ""
    except urllib.error.URLError as e:
        return None if isinstance(e.reason, ConnectionRefusedError) else ""
    except (OSError, http.client.HTTPException):
        return ""


def _run_server(app, host: str, port: int, on_ready: Callable[[], object]) -> None:
    """Bind first, then `on_ready` (the tab is shown once it can load), then serve."""
    from werkzeug.serving import make_server
    server = make_server(host, port, app, threaded=True)
    on_ready()
    server.serve_forever()


def _update_checker(config: Config, now_fn: Callable[[], datetime],
                    releases: releases_mod.Releases | None) -> Callable[[], releases_mod.Release | None]:
    return releases_mod.update_checker(
        releases or releases_mod.github_latest, current=_version(),
        cache_path=config.store_path.parent / releases_mod.CACHE_FILE, now=now_fn,
        enabled=config.update_check)


def cmd_serve(config: Config, now_fn: Callable[[], datetime], out, err, run_server: Callable,
              show_tab: Callable[[str], object], probe_server: Callable[[str], str | None],
              update_available: Callable[[], releases_mod.Release | None],
              env: Mapping[str, str] | None = None, clock=None) -> int:
    from .web import HEALTH, create_app

    url = f"http://{HOST}:{config.port}/"
    answer = probe_server(url)
    if answer == HEALTH:  # a serve is already running: just bring its tab back
        print(f"Already serving {url}", file=out)
        show_tab(url)
        return 0
    if answer is not None:
        print(f"claude-cost: port {config.port} is in use by another program "
              f"(change it with `claude-cost config set port N`)", file=err)
        return 1
    lock = threading.Lock()

    manager = RootManager(env, lambda config, roots: _ingest(config, now_fn(), roots=roots), lock) \
        if env is not None else None

    def current() -> Config:  # the config as the header last changed it
        return manager.config if manager else config

    def refresh() -> None:
        with lock:
            _ingest(current(), now_fn())

    _ingest(config, now_fn(), err, clock=clock)  # ingest on start
    app = create_app(lambda selected=None: _open(current(), selected), now_fn, refresh, top_n=config.top_n,
                     update_available=update_available, roots=lambda: current().roots, manage_roots=manager)
    print(f"Serving {url}", file=out, flush=True)  # stdout is block-buffered when redirected
    run_server(app, HOST, config.port, lambda: show_tab(url))
    return 0


RELEASES_URL = f"https://github.com/{releases_mod.REPO}/releases"


def _previous_version(store_path) -> str | None:
    """The version the last `update` backed the store up from: the `<store>.<version>.bak` beside it."""
    for backup in sorted(store_path.parent.glob(f"{store_path.name}.*.bak")):
        version = backup.name.removeprefix(f"{store_path.name}.").removesuffix(".bak")
        if releases_mod.parse_version(version):
            return version
    return None


def _store_failure(e: store.StoreError, store_path, err) -> int:
    """A store that cannot be opened: say why, that it is untouched, and how to go back (ADR-0008)."""
    print(f"claude-cost: {e}", file=err)
    if isinstance(e, store.MigrationError):
        previous = _previous_version(store_path)
        command = (f"uv tool install --force {releases_mod.wheel_url_for(previous)}" if previous else
                  f"uv tool install --force <wheel URL of the previous Release, from {RELEASES_URL}>")
        print(f"The store was left unchanged. To go back to the previous version, reinstall it: {command}",
              file=err)
    return 1


def cmd_migrate(config: Config, out) -> int:
    before = store.schema_version(config.store_path)
    store.connect(config.store_path).close()
    if before == store.LATEST_VERSION:
        print(f"Store is up to date (schema version {store.LATEST_VERSION})", file=out)
    else:
        print(f"Store migrated to schema version {store.LATEST_VERSION}", file=out)
    return 0


def _answer(ask: Callable[[str], str], prompt: str) -> str | None:
    """The reply to `prompt`, or None when input ended or was interrupted (Ctrl-D, Ctrl-C)."""
    try:
        return ask(prompt)
    except (EOFError, KeyboardInterrupt):
        return None


def _confirm(ask: Callable[[str], str], is_terminal: Callable[[], bool], prompt: str) -> str:
    """ADR-0013: "no terminal" without asking, "ended" when input ended, else "yes" or "no"."""
    if not is_terminal():
        return "no terminal"
    reply = _answer(ask, prompt)
    if reply is None:
        return "ended"
    return "yes" if reply.strip().lower() in ("y", "yes") else "no"


def cmd_update(config: Config, env: Mapping[str, str], out, err, *, yes: bool, dry_run: bool = False,
               releases: releases_mod.Releases, installer: Installer, dashboard: Dashboard,
               probe_server: Callable[[str], str | None], ask: Callable[[str], str],
               is_terminal: Callable[[], bool], clock=None) -> int:
    from .web import HEALTH

    if not installer.is_tool_install():
        print("claude-cost: this is not a `uv tool` install (a development checkout?), so it cannot "
              "update itself. Pull the latest changes with `git pull` instead.", file=err)
        return 1
    current = _version()
    try:
        release = releases()
    except Exception as e:
        print(f"claude-cost: could not look up the latest Release ({e}). Nothing was changed.", file=err)
        return 1
    if release is None:
        print("claude-cost: the latest Release has no installable wheel, so it cannot be installed. "
              "Nothing was changed.", file=err)
        return 1
    if not releases_mod.is_newer(release, current):
        if dry_run:
            print(f"claude-cost {current} is up to date. Nothing to update.", file=out)
        else:
            print(f"claude-cost {current} is up to date.", file=err)
            print(current, file=out)
        return 0
    if not (dry_run or yes or is_terminal()):
        print("claude-cost: no terminal to confirm on, so nothing was updated. Add --yes to update.", file=err)
        return 2
    shown = out if dry_run else err
    print(f"claude-cost {release.version} is available (you have {current}).", file=shown)
    if release.notes.strip():
        print(f"\n{release.notes.strip()}\n", file=shown)
    if dry_run:
        print(f"Would update claude-cost {current} to {release.version}:", file=out)
        for step in ("stop the dashboard, if it is running", "back up your data, if there is a store",
                     f"install claude-cost {release.version}", "upgrade your data",
                     "restart the dashboard, if it was running"):
            print(f"  {step}", file=out)
        return 0
    if not yes:
        answer = _confirm(ask, is_terminal, "Update now? [y/N] ")
        if answer in ("no", "ended"):
            print("Update cancelled. Nothing was changed.", file=err)
            return 0

    running = probe_server(f"http://{HOST}:{config.port}/") == HEALTH

    def restart() -> None:
        if running:
            print("Restarting the dashboard...", file=err)
            try:
                dashboard.start()
            except InstallError as e:
                print(f"claude-cost: {e}. Start it with `claude-cost serve`.", file=err)

    try:
        if running:
            print("Stopping the dashboard...", file=err)
            dashboard.stop(config.port)
    except InstallError as e:
        print(f"claude-cost: {e}. Nothing changed.", file=err)
        return 1
    try:
        if config.store_path.exists():
            print("Backing up your data...", file=err)
            store.backup(config.store_path, current)
    except (OSError, sqlite3.Error) as e:
        print(f"claude-cost: {e}. Nothing changed.", file=err)
        restart()
        return 1

    print(f"Installing claude-cost {release.version}...", file=err)
    try:
        with _reporting(err, clock) as progress:
            progress("Downloading and installing")
            installer.install(release.wheel_url)
    except InstallError as e:
        print(f"claude-cost: the install failed: {e}\nNothing changed: you are still on {current}.", file=err)
        restart()
        return 1
    print("Upgrading your data...", file=err)
    try:
        with _reporting(err, clock) as progress:
            progress("Upgrading your data")
            installer.migrate(env)
    except InstallError as e:
        print(f"claude-cost: upgrading your data failed: {e}\n"
              f"Your data was left unchanged. Going back to the previous version ({current})...", file=err)
        try:
            installer.install(releases_mod.wheel_url_for(current))
        except InstallError as back:
            print(f"claude-cost: could not reinstall {current}: {back}\nReinstall it by hand: "
                  f"uv tool install --force {releases_mod.wheel_url_for(current)}", file=err)
        restart()
        return 1
    restart()
    print(f"Updated to {release.version}.", file=err)
    print(release.version, file=out)
    return 0


def cmd_uninstall(config: Config, out, err, *, purge: bool, keep_data: bool, installer: Installer,
                  dashboard: Dashboard, probe_server: Callable[[str], str | None],
                  ask: Callable[[str], str], is_terminal: Callable[[], bool],
                  dry_run: bool = False) -> int:
    from .web import HEALTH

    if not installer.is_tool_install():
        print("claude-cost: this is not a `uv tool` install (a development checkout?), so it cannot "
              "uninstall itself. Delete the checkout by hand.", file=err)
        return 1
    store_file = config.store_path
    data = [store_file, *store_file.parent.glob(f"{store_file.name}-*"),
            *store_file.parent.glob(f"{store_file.name}.*.bak"),
            store_file.parent / releases_mod.CACHE_FILE, config.config_path]
    if dry_run:
        _uninstall_preview(out, store_file, data, config.config_path, purge, keep_data)
        return 0
    if purge or keep_data:
        delete = purge
    else:
        answer = _confirm(ask, is_terminal, "Also delete your data (Spotlights, settings)? [y/N] ")
        if answer == "no terminal":
            print("claude-cost: no terminal to confirm on, so nothing was removed. "
                  "Add --purge to also delete your data, or --keep-data to keep it, "
                  "or --dry-run to preview.", file=err)
            return 2
        if answer == "ended":
            print("Uninstall cancelled. Nothing was changed.", file=err)
            return 0
        delete = answer == "yes"
    running = probe_server(f"http://{HOST}:{config.port}/") == HEALTH
    stopped = False
    try:
        if running:
            print("Stopping the dashboard...", file=err)
            dashboard.stop(config.port)
            stopped = True
        print("Removing claude-cost...", file=err)
        installer.uninstall()
    except InstallError as e:
        print(f"claude-cost: {e}. Nothing was deleted.", file=err)
        if stopped:
            print("Restarting the dashboard...", file=err)
            try:
                dashboard.start()
            except InstallError as again:
                print(f"claude-cost: {again}. Start it with `claude-cost serve`.", file=err)
        return 1
    if delete:
        for path in data:
            path.unlink(missing_ok=True)
        try:
            store_file.parent.rmdir()
        except OSError:
            pass  # not empty: it holds something that is not ours
        print("Removed claude-cost and your data.", file=err)
    else:
        print("Removed claude-cost. Your data was kept:", file=err)
        print(f"  Store and update-check cache: {store_file.parent}", file=err)
        print(f"  Settings: {config.config_path}", file=err)
    return 0


def _absolute(path) -> Path:
    """A path the way `add_root` normalises a Data root's: `~` expanded, then absolute."""
    return Path(os.path.abspath(Path(path).expanduser()))


def _existing_root(config: Config, args) -> DataRootInfo | None:
    """The configured Data root `root add` names, so repeating the command reads it again.
    A different `--name` or `--desktop-store` is a conflict, not a repeat."""
    path = _absolute(args.path)
    found = next((r for r in config.roots if r.path == path), None)
    if found is None:
        return None
    if args.name is not None and args.name != found.name:
        raise root_ops.RootError(f"{path} is already the Data root {found.name!r}, not {args.name!r}")
    if args.desktop_store is not None and _absolute(args.desktop_store) != (
            _absolute(found.desktop_session_store) if found.desktop_session_store else None):
        raise root_ops.RootError(f"{path} is already a Data root ({found.name}) with a different --desktop-store")
    return found


def _print_root(root: DataRootInfo, as_json: bool, out) -> None:
    """What a changing `root` command prints on stdout: the root's name, or its `root list --json` object."""
    print(json.dumps(root.to_json()) if as_json else root.name, file=out)


def _uninstall_preview(out, store_file: Path, data: list[Path], config_path: Path, purge: bool,
                       keep_data: bool) -> None:
    """The `uninstall --dry-run` preview: both outcomes, or only the one `--purge`/`--keep-data` chose."""
    present = [str(path) for path in data if path.exists()]
    print("Would remove claude-cost (uv tool uninstall).", file=out)
    if not keep_data:
        print("With --purge, also would remove your data:" if not purge else "Would also remove your data:",
              file=out)
        for path in present or ["(no data files found)"]:
            print(f"  {path}", file=out)
    if not purge:
        print("With --keep-data, would keep your data:" if not keep_data else "Would keep your data:", file=out)
        print(f"  Store and update-check cache: {store_file.parent}", file=out)
        print(f"  Settings: {config_path}", file=out)


def cmd_root(args, config: Config, env: Mapping[str, str], now: datetime, out, err,
             ask: Callable[[str], str], is_terminal: Callable[[], bool], clock=None) -> int:
    """`root list` shows every Data root; `add`, `rename` and `remove` change them (root_ops)."""
    home = config_mod.home(env)
    if args.root_action == "add":
        root = _existing_root(config, args)
        repeat = root is not None
        if root is None:
            root = root_ops.add_root(config, home, args.path, args.name, args.desktop_store)
        new = load_config(env)  # the config as written, to ingest the new root with its Desktop store
        root = next((r for r in new.roots if r.path == root.path), root)
        print(f"Data root {root.name} is already configured; reading it again" if repeat
              else f"Added Data root {root.name} ({root.path}); reading it now", file=err)
        try:
            # A first ingest reads every Data root, or reads would leave the others out unnoticed.
            _ingest(new, now, err, roots=None if _never_ingested(new) else [root.path], clock=clock)
        except (sqlite3.Error, OSError, store.StoreError) as e:  # the root stays configured
            raise root_ops.read_failed(root, e, "run `claude-cost ingest` to retry") from e
        _print_root(root, args.json, out)
        return 0
    if args.root_action == "rename":
        root = root_ops.rename_root(config, home, args.root, args.new_name)
        print(f"Renamed Data root {args.root} to {root.name}", file=err)
        _print_root(root, args.json, out)
        return 0
    if args.root_action == "remove":
        target, count = root_ops.plan_removal(config, home, args.root)
        shown = "an unknown number of" if count is None else count  # the store could not be read to count
        if args.dry_run:
            if args.json:
                print(json.dumps({**target.to_json(), "dry_run": True, "requests": count}), file=out)
            else:
                print(f"would remove Data root {target.name} ({target.path}) and {shown} requests", file=out)
            return 0
        if not args.yes:
            answer = _confirm(ask, is_terminal, f"Remove Data root {target.name} ({target.path}) and delete "
                                                f"{shown} requests from the store? [y/N] ")
            if answer == "no terminal":
                print("claude-cost: no terminal to confirm on, so nothing was removed. "
                      "Add --yes to remove, or --dry-run to preview.", file=err)
                return 2
            if answer != "yes":
                print("Nothing removed.", file=err)
                return 0
        root = root_ops.remove_root(config, home, args.root)
        print(f"Removed Data root {root.name} ({root.path}) and its data from the store", file=err)
        _print_root(target, args.json, out)
        return 0
    if args.json:
        print(json.dumps([r.to_json() for r in config.roots], indent=2), file=out)
        return 0
    for r in config.roots:
        account = f"{r.account.email} ({r.account.organization})" if r.account and r.account.organization \
            else r.account.email if r.account else "account unknown"
        print(f"{r.name}\n  path: {r.path}\n  account: {account}\n"
              f"  desktop store: {r.desktop_session_store or 'none'}", file=out)
    return 0


def cmd_config(args, path, env: Mapping[str, str], out, err, run_editor: Callable[[list[str]], object]) -> int:
    """`config` shows every setting; get/set/path/edit work on the file. Works even if the file is broken."""
    config_mod.ensure_config_file(path, env)
    action = args.config_action
    if action == "path":
        print(path, file=out)
    elif action == "get":
        setting = config_mod.get_setting(path, args.key, env)
        if args.json:
            print(json.dumps({"name": setting.name, "value": setting.typed_value, "source": setting.source}), file=out)
            return 0
        detected = "  (source: default (detected))" if setting.source == "default (detected)" else ""
        print(f"{setting.value}{detected}", file=out)
    elif action == "set":
        stored = config_mod.set_value(path, args.key, args.value)
        if args.json:  # `config set` shares the parent's --json (dest json)
            setting = config_mod.get_setting(path, args.key, env)
            print(json.dumps({"name": setting.name, "value": setting.typed_value, "source": setting.source}), file=out)
        else:
            print(f"{args.key} = {stored}", file=out)
    elif action == "edit":
        try:
            result = run_editor([*shlex.split(env.get("EDITOR") or "vi"), str(path)])  # split can raise ValueError
        except (OSError, ValueError) as e:  # missing editor; unbalanced quotes in $EDITOR
            print(f"claude-cost: cannot run the editor: {e}", file=err)
            return 1
        return getattr(result, "returncode", 0) or 0
    else:
        if action is None:
            print("claude-cost: `claude-cost config` without a subcommand is deprecated; "
                  "use `claude-cost config list`. It will be removed in the next major release.", file=err)
        _config_list(args, path, env, out)
    return 0


def _config_list(args, path, env, out) -> None:
    if args.json:
        print(json.dumps([{"name": v.name, "value": v.typed_value, "default": v.typed_default,
                           "source": v.source} for v in config_mod.describe_settings(path, env)], indent=2),
              file=out)
    else:
        for v in config_mod.describe_settings(path, env):
            print(f"{v.name} = {v.value}  (default: {v.default}, source: {v.source})", file=out)


def _positive_int(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {text!r}") from None
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


_DASHED = "\0"  # marks a value that starts with `-`; no real argument can hold a NUL


def _mark_project_keys(argv: list[str]) -> list[str]:
    """An encoded folder name (`-Users-me-app`) starts with a dash, so argparse would read it as an
    option. Mark such a value of `--project` and such a `project show` argument, no other word;
    `_unmarked` takes the mark off."""
    at = {i for i, a in enumerate(argv) if i and argv[i - 1] == "--project"}
    if argv[:2] == ["project", "show"]:  # its argument: the first word that is no option nor an option's value
        at.add(next((i for i in range(2, len(argv)) if not argv[i].startswith("--")
                     and argv[i - 1] not in ("--period", "--since", "--until", "--root", "--by")), -1))
    return [_DASHED + a if i in at and len(a) > 2 and a[0] == "-" and a[1] != "-" else a
            for i, a in enumerate(argv)]


def _unmarked(value: str) -> str:
    return value.removeprefix(_DASHED)


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None,
         now: datetime | None = None, out=None, err=None, run_server: Callable | None = None,
         open_browser: Callable[[str], object] = webbrowser.open,
         focus_tab: Callable[[str], bool] | None = None,
         probe_server: Callable[[str], str | None] | None = None,
         run_editor: Callable[[list[str]], object] = subprocess.run,
         releases: releases_mod.Releases | None = None,
         installer: Installer | None = None, dashboard: Dashboard | None = None,
         ask: Callable[[str], str] = _ask_on_stderr, clock: Callable[[], float] | None = None,
         is_terminal: Callable[[], bool] = lambda: sys.stdin.isatty()) -> int:
    """Entry point with injectable env/clock/server so tests never touch real state."""
    env = os.environ if env is None else env
    out = out or sys.stdout
    err = err or sys.stderr
    parser = argparse.ArgumentParser(
        prog="claude-cost",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Multi-value flags (--root, --session, --project, --include, --kind, --sort) repeat the flag: --root a --root b.\n"
               "Only --kind, which has a fixed list of values, also takes commas: --kind skill,mcp.\n\n"
               "Examples:\n  claude-cost today\n  claude-cost extensions list --top 5\n"
               "  claude-cost spotlight list\n  claude-cost serve")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {_version()}")
    sub = parser.add_subparsers(dest="command")
    root_help = "use only this Data root, by name or path (default: all)"

    def add_root(p, help=root_help):
        p.add_argument("--root", action="append", default=[], help=help)

    def add_cmd(subs, name, text, *examples, more=""):
        return subs.add_parser(name, help=text, description=text + more, formatter_class=argparse.RawDescriptionHelpFormatter,
                               epilog="Examples:\n" + "\n".join(f"  {e}" for e in examples))

    def add_show_args(p, item_help, helps=None, since_default=None, metavar=None, item_type=str):
        """`show`'s options, unset by default so `<noun> --period month show x` keeps what the parent read.
        `helps`: (--period, --since, --until) help when the noun's differs; `since_default=argparse.SUPPRESS`
        when the parent also takes `--since` (`drains`), or the parent's value is overwritten."""
        p.add_argument("item", metavar=metavar, type=item_type, help=item_help)
        period_text, since_text, until_text = helps or (period_help, since_help, until_help)
        p.add_argument("--period", choices=nouns.PERIOD_CHOICES, default=argparse.SUPPRESS, help=period_text)
        p.add_argument("--since", metavar="TIME|Nd", default=since_default, help=since_text)
        p.add_argument("--until", metavar="TIME", help=until_text)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=json_help)
        p.add_argument("--root", action="append", default=argparse.SUPPRESS, help=root_help)

    def add_no_by(p, noun, report, item="<item>"):
        """A `list` with no Breakdown: `--by` is taken only to say where one is, and is in no help."""
        p.add_argument("--by", type=_list_by(noun, report, item), help=argparse.SUPPRESS)

    def add_include_none(p, by=nouns.NONE_BREAKDOWNS, unit="requests"):
        """For a command with `--by`: `by` are its values that can have a `(none)` row, `unit` what
        the stderr line counts."""
        p.add_argument("--include-none", action="store_true",
                       help=f"with --by {'/'.join(by)}: print the (none) row too. It is left out by default "
                            f"and stderr gives its cost and {unit}; "
                            + ("shares stay shares of the full total, so without it they can add up to less than 100%%"
                               if unit == "requests" else "so without it the costs add up to less than those of all items"))
        p.set_defaults(none_by=by)

    def add_session(p):
        p.add_argument("--session", action="append", metavar="ID",
                       help="only this Session, by its id or the id of any of its transcripts, with its Subagents "
                            "but not its Side sessions or Forks (repeat for several; default: all)")

    def add_project(p):
        p.add_argument("--project", action="append", type=_unmarked,
                       help="only Requests filed under this Project: the name `project list` prints, its folder's "
                            "path (absolute, ~ or ./), or the folder name Claude Code encodes it as "
                            "(repeat for several; default: all)")

    def add_started_since(p):
        p.add_argument("--started-since", metavar="TIME|Nd",
                       help="only Sessions whose first Request ever is not before this date, time or N days ago "
                            "(the forms of --since); their Subagents come with them (default: any)")

    def add_top(p, help, **kw):
        p.add_argument("--top", type=_positive_int, metavar="N", help=help, **kw)

    def add_sort(p, report, default, tail=""):
        """`list`'s `--sort` and `--order`; `default` says in parentheses what an absent `--sort` does."""
        p.add_argument("--sort", action="append", metavar="KEY[:asc|:desc]",
                       help="sort by a column: " + ", ".join(nouns.sort_keys(report))
                       + f" ({default}). Repeat for up to {nouns.MAX_SORT_KEYS} keys, the first ranking first. "
                       "Without a direction, numbers sort high to low and text A to Z" + tail)
        p.add_argument("--order", choices=nouns.DIRECTIONS,
                       help="deprecated: use --sort KEY:asc|desc; works only with a single --sort that has no direction")

    def add_group(subs, name, text, dest, *examples):
        group = subs.add_parser(name, help=text, description=text, formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Examples:\n" + "\n".join(f"  {e}" for e in examples))
        return group, group.add_subparsers(dest=dest)
    json_help = "print JSON on stdout instead of text"
    changed_json_help = json_help + ": one object with id, name, key, kind, locked (default: the id)"
    root_json_help = json_help + ": the object `root list --json` prints (default: the name)"

    def add_changed_json(p, help=changed_json_help):
        """`--json` of a command that changes something."""
        p.add_argument("--json", action="store_true", help=help)
    for name, text, examples in (
            ("today", "print today's spend (stderr echoes `Period:` and `Data roots:`)",
             ("claude-cost today", "claude-cost today --json")),
            ("week", "print this calendar week's spend compared with the previous week (stderr echoes `Period:` and `Data roots:`)",
             ("claude-cost week", "claude-cost week --json --root work"))):
        p = add_cmd(sub, name, text, *examples)
        add_root(p)
        p.add_argument("--json", action="store_true", help=json_help)
    drains_text = "Drains and Opportunities (all time unless you choose a Period)"
    p_drains = add_cmd(sub, "drains", drains_text + ". Bare `drains` is deprecated: use `drains list` or `drains show`",
                       "claude-cost drains list", "claude-cost drains show cold-resume")
    p_drains.add_argument("--since", help="only requests from this date (2026-10-01), time (2026-10-01T09:00) or N days back (7d)")
    add_root(p_drains)
    p_drains.add_argument("--json", action="store_true", help=json_help)
    p_drains_sub = p_drains.add_subparsers(dest="drains_action", title="subcommands")
    p_compact = add_cmd(sub, "compact", "show the learned Compact threshold per model (stderr echoes `Period: all time` and `Data roots:`)",
                        "claude-cost compact", "claude-cost compact --json")
    p_compact.add_argument("--json", action="store_true", help=json_help)
    add_root(p_compact)
    ext_text = ("spend by Extension (skills, agents and MCP servers; MCP cost "
                "is an estimate): cost, share, invocations and average per invocation")
    p_ext = add_cmd(sub, "extensions", ext_text + ". Bare `extensions` is deprecated: use `extensions list`",
                    "claude-cost extensions list", "claude-cost extensions list --kind skill,mcp --top 5 --json")
    p_ext_sub = p_ext.add_subparsers(dest="extensions_action", title="subcommands")
    p_ext_list = add_cmd(p_ext_sub, "list", ext_text,
                         "claude-cost extensions list", "claude-cost extensions list --sort invocations:asc --sort cost:desc --top 5",
                         "claude-cost extensions list --since 2026-10-01 --until 2026-10-31",
                         "claude-cost extensions list --started-since 2026-10-01T21:00 --session 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05")
    p_skills = add_cmd(sub, "skills", "deprecated: use `extensions list --kind skill`", "claude-cost skills --top 5")
    period_help = "the Period, as on the dashboard, or all for all time (default " + DEFAULT_PERIOD_MODE + ")"
    since_help = ("a custom Period from this date (2026-10-01), this time (2026-10-01T09:00[:SS], with an optional "
                  "Z or ±HH:MM, else in the configured timezone) or N days back (7d), through today or --until; "
                  "not with --period")
    until_help = ("end the custom Period with this date (2026-10-31), included, or at this time "
                  "(2026-10-31T18:00), left out; needs --since")
    kind_help = "only this kind: " + ", ".join(EXTENSION_KINDS) + " (default all)"
    startup_kind_help = "only this kind: " + ", ".join(STARTUP_KINDS) + " (default all)"
    for p_cmd, noun in ((p_ext, "extensions"), (p_skills, "skills")):
        p_cmd.add_argument("--period", choices=nouns.PERIOD_CHOICES, default=DEFAULT_PERIOD_MODE, help=period_help)
        add_top(p_cmd, f"only the N costliest {noun}")
        p_cmd.add_argument("--json", action="store_true", help=json_help)
        add_root(p_cmd)
    p_ext.set_defaults(period=None)  # None: not given, so `list` can refuse it next to --since/--until
    p_ext.add_argument("--kind", action="append", type=_kinds, metavar="KIND", help=kind_help)
    # `list` repeats the flags without defaults, so `extensions --top 3 list` keeps what the parent read
    keep = argparse.SUPPRESS
    p_ext_list.add_argument("--period", choices=nouns.PERIOD_CHOICES, default=keep, help=period_help)
    p_ext_list.add_argument("--since", metavar="TIME|Nd", help=since_help)
    p_ext_list.add_argument("--until", metavar="TIME", help=until_help)
    add_top(p_ext_list, "only the first N rows, after sorting", default=keep)
    p_ext_list.add_argument("--json", action="store_true", default=keep, help=json_help)
    p_ext_list.add_argument("--root", action="append", default=keep, help=root_help)
    p_ext_list.add_argument("--kind", action="append", type=_kinds, dest="list_kind", metavar="KIND", help=kind_help)
    add_session(p_ext_list)
    add_project(p_ext_list)
    add_started_since(p_ext_list)
    add_sort(p_ext_list, nouns.ExtensionsReport, "default cost", "; sorting happens before --top")
    add_no_by(p_ext_list, "extensions", nouns.ExtensionsReport)
    p_ext_show = add_cmd(p_ext_sub, "show", "one skill, agent or MCP server: its cost, requests and invocations. A known one with nothing "
        "under the Period and filters exits 0, prints no text (--json: zero figures) and says on stderr "
        "when it was last used; an unknown name exits 1",
                         "claude-cost extensions show grilling",
                         "claude-cost extensions show grilling --by model --json",
                         "claude-cost extensions show grilling --by session --project ~/code/app --started-since 7d",
                         "claude-cost extensions show grilling --session 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05")
    add_show_args(p_ext_show, "an Extension: its name, or kind/name (skill, agent, mcp) when the name alone "
                              "matches more than one kind in the selected Data roots, whatever the Period and filters")
    add_session(p_ext_show)
    add_project(p_ext_show)
    add_started_since(p_ext_show)
    p_ext_show.add_argument("--by", choices=nouns.ExtensionsReport.by, metavar="DIM",
                            help="one row per value of a dimension, with cost, requests and share: "
                                 + ", ".join(nouns.ExtensionsReport.by))
    add_include_none(p_ext_show)
    startup_text = ("what each session and Subagent starts with: system prompt, tools, MCP servers (one row each, with its "
        "tools in --json), skills, agents, instruction files and reminders (with their types in --json), with tokens per start and "
        "Startup context cost, then the Unaccounted tokens no item explains. "
        "Per item: sessions that loaded it, sessions that used it and its uses in the Period (a dash, null in JSON, "
        "for the system prompt, reminders and instruction files, whose use cannot be seen). Token counts are estimates, so every figure "
        "that depends on one is shown with a leading ~ (JSON: fields named est_*). Costliest first, "
        f"{STARTUP_TOP} rows by default. For what using an Extension cost see `extensions`; "
        "for waste to remove see `drains`")
    p_startup = add_cmd(
        sub, "startup", startup_text + ". Bare `startup` is deprecated: use `startup list`",
        "claude-cost startup list", "claude-cost startup list --kind tool --top 10",
        "claude-cost startup list --period month --all --json")
    p_startup_sub = p_startup.add_subparsers(dest="startup_action", title="subcommands")
    p_startup_list = add_cmd(
        p_startup_sub, "list", startup_text + f". Sorted by --sort (default cost), then cut to {STARTUP_TOP} rows",
        "claude-cost startup list", "claude-cost startup list --by plugin --sort tokens --top 10",
        "claude-cost startup list --since 7d --kind tool,mcp --sort uses:asc --sort cost:desc --json",
        "claude-cost startup list --started-since 2026-10-01T21:00 --project . "
        "--session 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05")
    p_startup.add_argument("--period", choices=nouns.PERIOD_CHOICES, default=DEFAULT_PERIOD_MODE,
                           help=period_help)
    p_startup.set_defaults(period=None)
    p_startup.add_argument("--kind", action="append", type=_startup_kinds, metavar="KIND", help=startup_kind_help)
    startup_rows = p_startup.add_mutually_exclusive_group()
    add_top(startup_rows, f"only the N costliest items (default {STARTUP_TOP})")
    startup_rows.add_argument("--all", action="store_true", help="every item, however many")
    p_startup.add_argument("--json", action="store_true", help=json_help)
    add_root(p_startup)
    # `list` repeats the flags without defaults, so `startup --top 3 list` keeps what the parent read
    p_startup_list.add_argument("--period", choices=nouns.PERIOD_CHOICES, default=keep,
                                help=period_help)
    p_startup_list.add_argument("--kind", action="append", type=_startup_kinds, dest="list_kind", metavar="KIND",
                                help=startup_kind_help)
    p_startup_list.add_argument("--since", metavar="TIME|Nd", help=since_help)
    p_startup_list.add_argument("--until", metavar="TIME", help=until_help)
    startup_list_rows = p_startup_list.add_mutually_exclusive_group()
    add_top(startup_list_rows, f"only the first N rows, after sorting (default {STARTUP_TOP})", default=keep)
    startup_list_rows.add_argument("--all", action="store_true", default=keep, help="every item, however many")
    p_startup_list.add_argument("--json", action="store_true", default=keep, help=json_help)
    p_startup_list.add_argument("--root", action="append", default=keep, help=root_help)
    add_session(p_startup_list)
    add_project(p_startup_list)
    add_started_since(p_startup_list)
    add_sort(p_startup_list, nouns.StartupReport, "default cost",
             "; sorting happens before --top. With --by plugin: "
             + ", ".join(nouns.sort_keys(nouns.StartupPluginsReport)))
    p_startup_list.add_argument("--by", type=_list_by("startup", nouns.StartupReport, only="plugin"), metavar="plugin",
                                help="one row per Plugin instead of one per item, with everything it loads: its "
                                     "skills, agents and MCP servers. tokens is the median per start of their sum, "
                                     "loaded and used count Sessions, and items of no Plugin are the (none) row. "
                                     "A server whose Plugin has no skill or agent, or whose name fits two Plugins alike "
                                     "(a-b and a_b), is shown under its whole name. "
                                     "Text that a Plugin's hooks add at the start is not counted")
    add_include_none(p_startup_list, by=("plugin",), unit="items")
    p_startup_show = add_cmd(
        p_startup_sub, "show", "one Startup item: tokens, cost and use; an MCP server adds its instructions and tools, each "
        "tool with its uses in the Period and its last use in all history. Uses of — (--json: null) are unknown: "
        "some calls of the server have no tool name, as their transcript is gone. The reminders add each of their "
        "types, with the deny rules of auto mode as deny_rules (--json: parts). "
        "A known one with nothing under the Period and filters exits 0, prints no text (--json: zero figures) "
        "and says on stderr when it was last loaded; an unknown name exits 1",
        "claude-cost startup show instructions//abs/path/CLAUDE.md --period month",
        "claude-cost startup show reminders --json",
        "claude-cost startup show mcp/gh --by project --project app --project lib --started-since 7d --json",
        "claude-cost startup show mcp/gh --session 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05")
    add_show_args(p_startup_show, "a Startup item: its name, or kind/name (system, tool, mcp, skill, agent, "
                                  "instructions, reminders) when the name alone matches more than one kind in the selected Data roots, whatever the Period and filters")
    add_session(p_startup_show)
    add_project(p_startup_show)
    add_started_since(p_startup_show)
    p_startup_show.add_argument("--by", choices=nouns.StartupReport.by, metavar="DIM",
                                help="one row per value of a dimension, with the item's tokens (the median over the streams "
                                     "there that carried it; --json: est_tokens), Startup context cost, requests and "
                                     "share of the item's cost: "
                                     + ", ".join(nouns.StartupReport.by))
    add_include_none(p_startup_show)
    p_drains_list = add_cmd(
        p_drains_sub, "list", "one table of Drains then Opportunities, without their details; "
        "all time unless you choose a Period. Avoidable spend overlaps between findings: never add it up. "
        "--session, --project and --started-since narrow each finding's figures, not the history it is judged by; "
        "one with nothing selected is left out",
        "claude-cost drains list --sort avoidable --top 5",
        "claude-cost drains list --sort kind:desc --sort attributed",
        "claude-cost drains list --since 2026-10-01 --until 2026-10-31 --json",
        "claude-cost drains list --until 2026-10-31 --project . --session 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05")
    drains_helps = ("a Period preset, as on the dashboard, or all for all time (default: all time)", since_help,
                    "count up to this date (2026-10-31), included, or this time (2026-10-31T18:00), left out; "
                    "alone it means all time up to there")
    p_drains_list.add_argument("--period", choices=nouns.PERIOD_CHOICES, default=keep, help=drains_helps[0])
    p_drains_list.add_argument("--since", metavar="TIME|Nd", default=keep, help=drains_helps[1])
    p_drains_list.add_argument("--until", metavar="TIME", help=drains_helps[2])
    add_session(p_drains_list)
    add_project(p_drains_list)
    add_started_since(p_drains_list)
    add_top(p_drains_list, "only the first N rows, after sorting")
    p_drains_list.add_argument("--json", action="store_true", default=keep, help=json_help)
    p_drains_list.add_argument("--root", action="append", default=keep, help=root_help)
    add_sort(p_drains_list, nouns.DrainsReport, "default: Drains then Opportunities, in detector order; "
                                                "avoidable ranks by its lower bound", "; sorting happens before --top")
    add_no_by(p_drains_list, "drains", nouns.DrainsReport)
    p_drains_show = add_cmd(
        p_drains_sub, "show", "one Drain or Opportunity: its figures, formula, detail and rows. One that covers "
        "nothing in the Period but did in all time exits 0, prints no text (--json: zero figures) and says on "
        "stderr when it was last active. --session, --project and --started-since narrow its figures and leave out "
        "the detail line and table",
        "claude-cost drains show cold-resume",
        "claude-cost drains show cold-resume --since 2026-10-01 --until 2026-10-31",
        "claude-cost drains show cold-resume --by project --json",
        "claude-cost drains show unused-startup-item --session 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05")
    add_show_args(p_drains_show, "a finding id, as `drains list` prints it (a Drain or an Opportunity)",
                  helps=drains_helps, since_default=keep)
    add_session(p_drains_show)
    add_project(p_drains_show)
    add_started_since(p_drains_show)
    p_drains_show.add_argument("--by", choices=nouns.DrainsReport.by, metavar="DIM",
                               help="split the finding's attributed spend: one row per value of a dimension, with "
                                    "cost, requests and share: " + ", ".join(nouns.DrainsReport.by))
    add_include_none(p_drains_show)
    for noun, report, text, list_examples, show_examples, item_help, item_type in (
            ("session", nouns.SessionsReport,
             "Sessions with their cost, Requests and share of the Period's spend. A Session's figures include "
             "its Subagents, not its Side sessions or Forks, which are Sessions of their own",
             ("claude-cost session list", "claude-cost session list --since 30d --sort last_activity --top 5 --json",
              "claude-cost session list --project ~/code/app",
              "claude-cost session list --started-since 2026-10-01T21:00 --sort project --sort cost"),
             ("claude-cost session show 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05",
              "claude-cost session show 0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05 --by model --json"),
             "the full id of a Session or of any of its transcripts, as `session list` prints it (no prefixes, "
             "no titles)", str),
            ("project", nouns.ProjectsReport,
             "Projects with their cost, Requests, Sessions and share of the Period's spend; a worktree is a "
             "Project of its own",
             ("claude-cost project list", "claude-cost project list --period month --sort sessions --sort cost:asc --json",
              "claude-cost project list --project app --project lib",
              "claude-cost project list --started-since 7d"),
             ("claude-cost project show .", "claude-cost project show ~/code/app --by session",
              "claude-cost project show app --since 30d --json"),
             "a Project: the name `project list` prints, its folder's path (absolute, ~ or ./), or the folder "
             "name Claude Code encodes it as", _unmarked)):
        group, group_sub = add_group(sub, noun, f"list and show {report.plural} with their cost", f"{noun}_action",
                                     f"claude-cost {noun} list", show_examples[0])
        column_note = (". The Project is where the first counted Request was filed" if noun == "session" else "")
        p_list = add_cmd(group_sub, "list", text + ". Costliest first, 30 rows; times are to the minute "
                         "(--json: ISO 8601). Started and last activity are the first and latest Request "
                         "ever, the other figures count the Period" + column_note, *list_examples)
        p_list.add_argument("--period", choices=nouns.PERIOD_CHOICES, help=period_help)
        p_list.add_argument("--since", metavar="TIME|Nd", help=since_help)
        p_list.add_argument("--until", metavar="TIME", help=until_help)
        rows_cut = p_list.add_mutually_exclusive_group()
        add_top(rows_cut, f"only the first N rows, after sorting (default {report.default_top})")
        rows_cut.add_argument("--all", action="store_true", help="every row, however many")
        p_list.add_argument("--json", action="store_true", help=json_help)
        add_project(p_list)
        add_started_since(p_list)
        add_root(p_list)
        add_sort(p_list, report, "default cost", "; sorting happens before --top")
        add_no_by(p_list, noun, report, f"<{noun}>")
        p_show = add_cmd(group_sub, "show", f"one {noun.title()}: the fields of its `{noun} list` row. A known one "
                         "with nothing in the Period exits 0, prints no text (--json: zero figures) and says on "
                         "stderr when it was last active", *show_examples)
        add_show_args(p_show, item_help, metavar=noun, item_type=item_type)
        p_show.set_defaults(period=None, json=False, root=[])
        p_show.add_argument("--by", choices=report.by, metavar="DIM",
                            help="one row per value of a dimension, with cost, requests and share: "
                                 + ", ".join(report.by))
        add_include_none(p_show)
        if noun == "session":
            p_session = group
        else:
            p_project = group
    prices_text = "the price table in effect ($ per million tokens), the web search fee and unpriced models"
    p_prices = add_cmd(sub, "prices", prices_text + ". Bare `prices` is deprecated: use `prices list`",
                       "claude-cost prices list", "claude-cost prices show claude-opus-5-5")
    p_prices.add_argument("--json", action="store_true", help=json_help)
    p_prices_sub = p_prices.add_subparsers(dest="prices_action", title="subcommands")
    p_prices_list = add_cmd(p_prices_sub, "list", prices_text,
                            "claude-cost prices list", "claude-cost prices list --sort output --json",
                            "claude-cost prices list --sort output:asc --sort model")
    p_prices_list.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=json_help)
    add_sort(p_prices_list, nouns.PricesReport, "default model")
    p_prices_show = add_cmd(p_prices_sub, "show", "every dated price row of one model id",
                            "claude-cost prices show claude-opus-5-5", "claude-cost prices show claude-opus-5-5 --json")
    p_prices_show.add_argument("item", metavar="model", help="a model id exactly as `prices list` prints it")
    p_prices_show.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=json_help)
    p_ingest = add_cmd(sub, "ingest", "read new transcript data into the store; the reporting commands and `spotlight` show the store "
                       "as of the last ingest, so run this for fresh figures",
                       "claude-cost ingest", "claude-cost ingest --rebuild", "claude-cost ingest --json")
    p_ingest.add_argument("--json", action="store_true", help=json_help)
    add_root(p_ingest, help="use only this Data root, by name or path (default: all)")
    p_ingest.add_argument("--rebuild", action="store_true",
                          help="re-read every transcript that still exists and recompute all requests")
    p_update = add_cmd(sub, "update", "install the latest Release", "claude-cost update", "claude-cost update --dry-run", "claude-cost update --yes")
    p_update.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    p_update.add_argument("--dry-run", action="store_true",
                          help="print the latest Release, its notes and the steps, and change nothing")
    p_uninstall = add_cmd(sub, "uninstall", "remove claude-cost (never uv)",
                          "claude-cost uninstall --dry-run", "claude-cost uninstall --keep-data", "claude-cost uninstall --purge")
    uninstall_data = p_uninstall.add_mutually_exclusive_group()
    uninstall_data.add_argument("--purge", action="store_true", help="also delete your data, without asking")
    uninstall_data.add_argument("--keep-data", action="store_true",
                                help="keep your data (Spotlights, settings), without asking")
    p_uninstall.add_argument("--dry-run", action="store_true",
                             help="print what would be removed and kept, and change nothing")
    add_cmd(sub, "migrate", "bring the store up to date with this version", "claude-cost migrate")
    p_serve = add_cmd(sub, "serve", "start the web dashboard on 127.0.0.1",
                      "claude-cost serve", "claude-cost serve --browser none")
    p_serve.add_argument("--browser", choices=["default", "none"],
                         help="none: don't open a browser (also BROWSER=none)")
    spot, spot_sub = add_group(sub, "spotlight", "list, show, create and edit Spotlights", "spotlight_action",
                              "claude-cost spotlight list", "claude-cost spotlight show Checkout",
                              "claude-cost spotlight create Checkout")
    sp = add_cmd(spot_sub, "list", "every Spotlight with its total",
                 "claude-cost spotlight list", "claude-cost spotlight list --sort sessions --sort total:asc",
                 "claude-cost spotlight list --dismissed")
    sp.add_argument("--json", action="store_true", help=json_help)
    sp.add_argument("--dismissed", action="store_true", help="list Dismissed keys instead")
    add_sort(sp, nouns.SpotlightsReport, "default total")
    add_root(sp)
    for action, helptext in (("dismiss-key", "hide a key's Auto-spotlight"),
                             ("restore-key", "show a Dismissed key's Auto-spotlight again (does nothing if not dismissed)")):
        sp = add_cmd(spot_sub, action, helptext, f"claude-cost spotlight {action} PROJ-1")
        sp.add_argument("key", help="the key of an Auto-spotlight")
        add_changed_json(sp)
    sp = add_cmd(spot_sub, "show", "one Spotlight: included Spotlights and sessions",
                 "claude-cost spotlight show Checkout", "claude-cost spotlight show Checkout --json")
    sp.add_argument("name", metavar="spotlight", help="id, key or unique name")
    add_root(sp)
    sp.add_argument("--json", action="store_true", help=json_help)
    sp = add_cmd(spot_sub, "rename", "rename a Spotlight (any Spotlight, to a non-empty name)",
                 "claude-cost spotlight rename Checkout Payments")
    sp.add_argument("name", metavar="spotlight", help="id, key or unique name")
    sp.add_argument("new_name", help="the new name")
    add_changed_json(sp)
    for action, helptext in (("lock", "lock an Auto-spotlight: its Key matches become Picked sessions and "
                                      "sessions carrying its key are only suggested"),
                             ("unlock", "unlock an Auto-spotlight: Key matches join automatically again")):
        sp = add_cmd(spot_sub, action, helptext, f"claude-cost spotlight {action} PROJ-1")
        sp.add_argument("name", metavar="spotlight", help="id or key of an Auto-spotlight")
        add_changed_json(sp)
    sp = add_cmd(spot_sub, "suggestions", "every pending Suggested session, grouped by key",
                 "claude-cost spotlight suggestions", "claude-cost spotlight suggestions --json")
    add_root(sp)
    sp.add_argument("--json", action="store_true", help=json_help)
    sp = add_cmd(spot_sub, "search", "find sessions by key or text, ranked as the web picker does",
                 "claude-cost spotlight search checkout", "claude-cost spotlight search PROJ-1 --json",
                 more="\n\nPick every match for a Spotlight (search --json prints a list of objects with an id):\n"
                      "  claude-cost spotlight search PROJ-1 --json | jq -r '.[].id' \\\n"
                      "    | xargs -r claude-cost spotlight add Checkout")
    sp.add_argument("text", help="a key or words to look for")
    add_root(sp)
    sp.add_argument("--json", action="store_true", help=json_help)
    sp = add_cmd(spot_sub, "create", "create a Spotlight and print its id",
                 "claude-cost spotlight create Checkout",
                 "claude-cost spotlight create Checkout --session 1a2b3c4d")
    sp.add_argument("name", metavar="new_name", help="the new Spotlight's name (duplicates are allowed)")
    sp.add_argument("--session", action="append", default=[], help="Picked session id (repeatable)")
    sp.add_argument("--include", action="append", default=[], help="Spotlight to include (repeatable)")
    add_changed_json(sp)
    sp = add_cmd(spot_sub, "delete", "delete a Spotlight",
                 "claude-cost spotlight delete Checkout --dry-run", "claude-cost spotlight delete Checkout --yes",
                 more="\n\nTo unpick sessions from a Spotlight, use `spotlight remove`.")
    sp.add_argument("name", metavar="spotlight", help="id, key or unique name")
    sp.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    sp.add_argument("--dry-run", action="store_true", help="print what would be deleted and change nothing")
    add_changed_json(sp)
    pipe_more = {
        "add": "\n\nTo pick the sessions that `spotlight search --json` finds:\n"
               "  claude-cost spotlight search PROJ-1 --json | jq -r '.[].id' \\\n"
               "    | xargs -r claude-cost spotlight add Checkout",
        "remove": "\n\nTo delete a whole Spotlight, use `spotlight delete`.",
        "restore": "",
    }
    for action, helptext in (("add", "pick sessions, accepting suggestions (clears a dismissal)"),
                             ("remove", "unpick sessions; a session carrying an Auto-spotlight's key is dismissed (declines a suggestion)"),
                             ("restore", "restore an Auto-spotlight's Dismissed sessions (does nothing if none)")):
        sp = add_cmd(spot_sub, action, helptext, f"claude-cost spotlight {action} Checkout 1a2b3c4d 5e6f7a8b",
                     more=pipe_more[action])
        sp.add_argument("name", metavar="spotlight", help="id, key or unique name of the Spotlight")
        sp.add_argument("session", nargs="+", help="session id (one or more)")
        add_changed_json(sp)
    for action, helptext in (("include", "include Spotlights"), ("exclude", "stop including Spotlights")):
        sp = add_cmd(spot_sub, action, helptext, f"claude-cost spotlight {action} Checkout Payments")
        sp.add_argument("name", metavar="spotlight", help="id, key or unique name of the including Spotlight")
        sp.add_argument("other", nargs="+", metavar="spotlight", help="id, key or unique name of a Spotlight (one or more)")
        add_changed_json(sp)
    root, root_sub = add_group(sub, "root", "list, add, rename and remove Data roots", "root_action",
                               "claude-cost root list", "claude-cost root add ~/.claude-work --name work")
    sp = add_cmd(root_sub, "add", "add a Data root and read it (an existing one is read again)",
                 "claude-cost root add ~/.claude-work --name work")
    sp.add_argument("path", help="the Data root's folder (a Claude config folder)")
    sp.add_argument("--name", help="a unique name (default: the account email, then the folder name)")
    sp.add_argument("--desktop-store", help="Desktop session store folder of this root")
    add_changed_json(sp, root_json_help)
    sp = add_cmd(root_sub, "rename", "change a Data root's name; its data stays",
                 "claude-cost root rename work office")
    sp.add_argument("root", help="name or path")
    sp.add_argument("new_name", help="the new name")
    add_changed_json(sp, root_json_help)
    sp = add_cmd(root_sub, "remove", "remove a Data root and delete its requests from the store",
                 "claude-cost root remove work --dry-run", "claude-cost root remove work --yes")
    sp.add_argument("root", help="name or path")
    sp.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    sp.add_argument("--dry-run", action="store_true", help="print what would be removed and change nothing")
    sp.add_argument("--json", action="store_true", help=root_json_help + "; with --dry-run it adds dry_run and requests")
    add_cmd(root_sub, "list", "every Data root: name, path, account and Desktop session store",
            "claude-cost root list", "claude-cost root list --json") \
        .add_argument("--json", action="store_true", help=json_help)
    cfg = add_cmd(sub, "config", "list or change settings in config.toml. "
                  "Bare `config` is deprecated: use `config list`",
                  "claude-cost config list", "claude-cost config list --json")
    cfg.add_argument("--json", action="store_true", help=json_help)
    cfg_sub = cfg.add_subparsers(dest="config_action", title="subcommands")
    cfg_list = add_cmd(cfg_sub, "list", "print every setting with its default and source",
                       "claude-cost config list", "claude-cost config list --json")
    cfg_list.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=json_help)
    add_cmd(cfg_sub, "path", "print the config file location", "claude-cost config path")
    add_cmd(cfg_sub, "edit", "open the config file in $EDITOR", "claude-cost config edit")
    cfg_get = add_cmd(cfg_sub, "get", "print one setting",
                      "claude-cost config get port", "claude-cost config get port --json")
    cfg_get.add_argument("key", help="the setting's name (see `claude-cost config`)")
    cfg_get.add_argument("--json", action="store_true", default=argparse.SUPPRESS,  # keep `config --json get`
                         help=json_help)
    cfg_set = add_cmd(cfg_sub, "set", "validate and write one setting", "claude-cost config set timezone UTC", "claude-cost config set port 9321 --json")
    cfg_set.add_argument("key", help="the setting's name (see `claude-cost config`)")
    cfg_set.add_argument("value", help="the new value")
    cfg_set.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                         help=json_help)
    args = parser.parse_args(_mark_project_keys(list(sys.argv[1:] if argv is None else argv)))
    if getattr(args, "include_none", False) and args.by not in args.none_by:
        wanted = " or ".join(f"--by {d}" for d in args.none_by)
        print(f"claude-cost: --include-none needs a split that can have a (none) row: add {wanted}, "
              "or drop --include-none", file=err)
        return 2
    if getattr(args, "drains_action", None) == "show" and (new := RENAMED_IDS.get(args.item)):
        print(f"claude-cost: the finding id {args.item} is now {new}; run: claude-cost drains show {new}", file=err)
        return 2
    if args.command in ("extensions", "startup"):
        # `--kind` may come before and after the subcommand: both lists count, each kind once
        given = [k for group in (args.kind or []) + (getattr(args, "list_kind", None) or []) for k in group]
        args.kind = tuple(dict.fromkeys(given)) or (EXTENSION_KINDS if args.command == "extensions" else None)
    for missing, group in ((args.command is None, parser),
                           (args.command == "spotlight" and args.spotlight_action is None, spot),
                           (args.command == "root" and args.root_action is None, root),
                           (args.command == "session" and args.session_action is None, p_session),
                           (args.command == "project" and args.project_action is None, p_project)):
        if missing:
            group.print_help(err)
            return 2

    try:
        if args.command == "config":
            return cmd_config(args, config_mod.config_path_for(env), env, out, err, run_editor)
        config_mod.ensure_config_file(config_mod.config_path_for(env), env)
        config = load_config(env)
    except ConfigError as e:
        print(f"claude-cost: {e}", file=err)
        return 2
    except BrokenPipeError:
        raise
    except OSError as e:  # unwritable config directory, unreadable config file
        print(f"claude-cost: {e}", file=err)
        return 1
    now_fn = (lambda: now) if now else (lambda: _now(config))
    update_available = _update_checker(config, now_fn, releases)
    try:
        code = _dispatch(args, config, now_fn, env, out, err, run_server, open_browser, focus_tab,
                         probe_server, update_available, releases, installer, dashboard, ask, is_terminal, clock)
    except store.StoreError as e:
        return _store_failure(e, config.store_path, err)
    except BrokenPipeError:
        raise
    except (OSError, sqlite3.Error) as e:  # unreadable or unwritable store, corrupt database
        print(f"claude-cost: {e}", file=err)
        return 1
    except RootError as e:  # an unknown root and any other refusal exit 1 (ADR-0017)
        print(f"claude-cost: {e}", file=err)
        return 1
    if args.command not in ("serve", "config", "update", "uninstall") and not getattr(args, "json", False) and code == 0:
        if update_available():
            print(UPDATE_NOTICE, file=err)
    return code


def _run_drains(args, config, now_fn, env, err, out, selected, clock) -> int:
    common = dict(open_service=_opener(config, selected), filters=_filter_values(args, env),
                  now=now_fn, preset=getattr(args, "period", None),
                  as_json=args.json, selected=selected, out=out, err=err, reporting=lambda: _reporting(err, clock))
    if args.drains_action == "show":
        return nouns.run_show(nouns.DrainsReport(), args.item, since=args.since, until=args.until, by=args.by,
                              include_none=args.include_none, **common)
    return nouns.run_list(nouns.DrainsReport(), kinds=None, sort=args.sort, order=args.order, top=args.top,
                          since=args.since, until=args.until, **common)


def _dispatch(args, config, now_fn, env, out, err, run_server, open_browser, focus_tab,
              probe_server, update_available, releases, installer, dashboard, ask, is_terminal, clock) -> int:
    if args.command == "update":
        return cmd_update(config, env, out, err, yes=args.yes, dry_run=args.dry_run, releases=releases or releases_mod.github_latest,
                          installer=installer or UvToolInstaller(), dashboard=dashboard or Dashboard(),
                          probe_server=probe_server or _probe_server, ask=ask, is_terminal=is_terminal, clock=clock)
    if args.command == "uninstall":
        return cmd_uninstall(config, out, err, purge=args.purge, keep_data=args.keep_data, dry_run=args.dry_run,
                             installer=installer or UvToolInstaller(),
                             dashboard=dashboard or Dashboard(), probe_server=probe_server or _probe_server,
                             ask=ask, is_terminal=is_terminal)
    if args.command == "migrate":
        return cmd_migrate(config, out)
    if args.command == "root":
        return cmd_root(args, config, env, now_fn(), out, err, ask, is_terminal, clock)
    if args.command in ("today", "week", "drains", "compact"):
        selected = select_roots(config.roots, args.root, config_mod.home(env))
        if args.command == "compact":
            return cmd_compact(config, out, err, selected, args.json)
        if args.command == "drains":
            if args.drains_action:
                return _run_drains(args, config, now_fn, env, err, out, selected, clock)
            print("claude-cost: `claude-cost drains` without a subcommand is deprecated; "
                  "use `claude-cost drains list` or `claude-cost drains show <id>`. "
                  "It will be removed in the next major release.", file=err)
            try:
                return cmd_drains(config, now_fn(), out, err, args.since, selected, args.json, clock)
            except nouns.PeriodError as e:
                print(f"claude-cost: {e}", file=err)
                return 2
        return (cmd_today if args.command == "today" else cmd_week)(config, now_fn(), out, err, selected,
                                                                    args.json)
    if args.command == "startup":
        selected = select_roots(config.roots, args.root, config_mod.home(env))
        if args.startup_action == "show":
            return nouns.run_show(
                nouns.StartupReport(), args.item, open_service=_opener(config, selected),
                now=now_fn, preset=args.period, as_json=args.json, selected=selected,
                out=out, err=err, reporting=lambda: _reporting(err, clock), since=args.since, until=args.until,
                filters=_filter_values(args, env), by=args.by, include_none=args.include_none)
        if args.startup_action == "list":
            return nouns.run_list(
                nouns.StartupPluginsReport(args.include_none) if args.by else nouns.StartupReport(),
                open_service=_opener(config, selected),
                now=now_fn, preset=args.period, kinds=args.kind, sort=args.sort,
                order=args.order, top=args.top, as_json=args.json, selected=selected, out=out, err=err,
                show_all=args.all, reporting=lambda: _reporting(err, clock), since=args.since, until=args.until,
                filters=_filter_values(args, env))
        print("claude-cost: `claude-cost startup` without a subcommand is deprecated; "
              "use `claude-cost startup list`. It will be removed in the next major release.", file=err)
        return cmd_startup(config, now_fn(), out, err, args.period or DEFAULT_PERIOD_MODE, args.top, args.all, args.json,
                           args.kind, selected, clock)
    if args.command in ("session", "project"):
        selected = select_roots(config.roots, args.root, config_mod.home(env))
        report = nouns.SessionsReport() if args.command == "session" else nouns.ProjectsReport(config_mod.home(env))
        common = dict(open_service=_opener(config, selected), filters=_filter_values(args, env),
                      now=now_fn, preset=args.period, since=args.since, until=args.until,
                      as_json=args.json, selected=selected, out=out, err=err,
                      reporting=lambda: _reporting(err, clock))
        if getattr(args, f"{args.command}_action") == "show":
            return nouns.run_show(report, args.item, by=args.by, include_none=args.include_none, **common)
        return nouns.run_list(report, kinds=None, sort=args.sort, order=args.order, top=args.top,
                              show_all=args.all, **common)
    if args.command == "extensions":
        selected = select_roots(config.roots, args.root, config_mod.home(env))
        if args.extensions_action == "show":
            return nouns.run_show(
                nouns.ExtensionsReport(), args.item, open_service=_opener(config, selected),
                now=now_fn, preset=args.period, as_json=args.json, selected=selected,
                out=out, err=err, reporting=lambda: _reporting(err, clock), since=args.since, until=args.until,
                filters=_filter_values(args, env), by=args.by, include_none=args.include_none)
        if args.extensions_action == "list":
            return nouns.run_list(
                nouns.ExtensionsReport(), open_service=_opener(config, selected),
                now=now_fn, preset=args.period, kinds=args.kind, sort=args.sort,
                order=args.order, top=args.top, as_json=args.json, selected=selected, out=out, err=err,
                reporting=lambda: _reporting(err, clock), since=args.since, until=args.until,
                filters=_filter_values(args, env))
        print("claude-cost: `claude-cost extensions` without a subcommand is deprecated; "
              "use `claude-cost extensions list`. It will be removed in the next major release.", file=err)
        return cmd_extensions(config, now_fn(), out, err, args.period or DEFAULT_PERIOD_MODE, args.top, args.json,
                              args.kind, selected, clock=clock)
    if args.command == "skills":
        print("`claude-cost skills` is deprecated; use `claude-cost extensions list --kind skill`. "
              "It will be removed in the next major release.", file=err)
        selected = select_roots(config.roots, args.root, config_mod.home(env))
        return cmd_extensions(config, now_fn(), out, err, args.period, args.top, args.json, ("skill",),
                              selected, legacy_skills=True, clock=clock)
    if args.command == "prices":
        if args.prices_action:
            common = dict(open_service=lambda progress: _service(config, None),
                          now=now_fn, preset=None, as_json=args.json, selected=[],
                          out=out, err=err, reporting=lambda: _reporting(err, clock))
            if args.prices_action == "show":
                return nouns.run_show(nouns.PricesReport(), args.item, **common)
            return nouns.run_list(nouns.PricesReport(), kinds=None, sort=args.sort, order=args.order, top=None,
                                  **common)
        print("claude-cost: `claude-cost prices` without a subcommand is deprecated; "
              "use `claude-cost prices list`. It will be removed in the next major release.", file=err)
        return cmd_prices(config, now_fn(), out, err, args.json)
    if args.command == "spotlight":
        try:
            if args.spotlight_action == "list" and args.dismissed:
                for flag, given in (("--sort", args.sort), ("--order", args.order), ("--root", args.root)):
                    if given:
                        print(f"claude-cost: --dismissed lists Dismissed keys, which {flag} does not apply to; "
                              f"drop {flag}", file=err)
                        return 2
            selected = select_roots(config.roots, getattr(args, "root", []), config_mod.home(env))
            if args.spotlight_action == "list" and not args.dismissed:
                return nouns.run_list(
                    nouns.SpotlightsReport(), open_service=lambda progress: _service(config, selected),
                    now=now_fn, preset=DEFAULT_PERIOD_MODE, kinds=None,
                    sort=args.sort, order=args.order, top=None, as_json=args.json, selected=selected,
                    out=out, err=err, reporting=lambda: _reporting(err, clock))
            return cmd_spotlight(args, config, out, err, selected, ask, is_terminal)
        except UnknownSessionError as e:  # the store is as the last ingest left it: the Session may be new
            print(f"claude-cost: {e}; if it is a new session, run: claude-cost ingest", file=err)
            return 1
        except AmbiguousSpotlightError as e:
            print(f"claude-cost: {e}", file=err)
            return 2
        except SpotlightError as e:
            print(f"claude-cost: {e}", file=err)
            return 1
    if args.command == "ingest":
        try:
            home = config_mod.home(env)
            roots = [match_root(config.roots, r, home).path for r in args.root]
            return cmd_ingest(config, now_fn(), out, err, args.rebuild, roots, clock, args.json)
        except SpotlightError as e:
            print(f"claude-cost: {e}", file=err)
            return 1
    focus = focus_tab or _focus_chrome_tab
    if (args.browser or env.get("BROWSER")) == "none":
        show_tab = lambda url: None
    else:
        show_tab = lambda url: focus(url) or open_browser(url)
    return cmd_serve(config, now_fn, out, err, run_server or _run_server, show_tab,
                     probe_server or _probe_server, update_available, env, clock)


def main_entry() -> None:
    try:
        code = main()
        sys.stdout.flush()  # a small output is only written here, so a closed pipe surfaces here
    except KeyboardInterrupt:
        code = 130
    except BrokenPipeError:  # reader closed early (`| head`): quiet, and keep the exit-time flush quiet too
        code = 141
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):  # stdout has no file descriptor (captured)
            pass
    sys.exit(code)
