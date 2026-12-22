"""Web server: thin Flask adapter over the query service. Server-rendered pages."""
from __future__ import annotations

import dataclasses
import re
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Callable, Sequence
from urllib.parse import urlsplit

from flask import Flask, Response, abort, g, has_request_context, jsonify, redirect, render_template, request, url_for
from markupsafe import Markup, escape

from . import explore
from .cache import COLD
from .config import ConfigError
from .explore import ExploreSpec
from .localtime import parse_since
from .findings import DRAIN, NOT_ADDITIVE_NOTE, OPPORTUNITY, RENAMED_IDS, format_avoidable
from .query import COMPARISON_MODES, CUSTOM_MODE, DEFAULT_PERIOD_MODE, PERIOD_MODES, Period, QueryService, resolve_periods
from .releases import Release
from .root_ops import RootManager
from .roots import DataRootInfo, RootError
from .store import StoreError
from .spotlights import SpotlightError
from .tooltips import TOOLTIPS

DASHBOARD_DAYS = 30
MAX_DAILY_COST_DAYS = 400  # longest span /api/daily-cost will serve
CHART_ROWS = 25  # Breakdown and Sessions charts show the top groups; the table shows up to explore.ROW_CAP and the CSV all
FINDING_ROWS = 100  # rows each table on a finding's page shows; its totals cover everything


PERIOD_LABELS = {"last7": "Last 7 days", "week": "Calendar week", "month": "Calendar month"}


def _short_day(d: date) -> str:
    return f"{d.day} {d:%b}"


def short_id(id: str, n: int = 8) -> str:
    """The leading characters of an id, as the `ui.sid` template macro shows it (minus the ellipsis)."""
    return id[:n]


_MODEL_ID = re.compile(r"claude-([a-z]+)-(\d+(?:-\d{1,2})*)(?:-\d{8})?")


def short_model(model_id: str) -> str:
    """A model ID by its display name (`claude-opus-5-5` -> "Opus 5.5"); an ID of another shape unchanged."""
    m = _MODEL_ID.fullmatch(model_id)
    return f"{m[1].title()} {m[2].replace('-', '.')}" if m else model_id


MODEL_FAMILIES = ("opus", "sonnet", "haiku", "fable")


def model_family(model_id: str) -> str:
    """The color family of a model ID ("opus", "sonnet", "haiku", "fable"); "unknown" for an old or other ID."""
    m = _MODEL_ID.fullmatch(model_id)
    return m[1] if m and m[1] in MODEL_FAMILIES else "unknown"


def setting_change_label(change) -> str:
    return (f"{setting_label(change.from_model, change.from_effort)} → "
            f"{setting_label(change.to_model, change.to_effort)}")


def setting_label(model: str, effort: str) -> str:
    """A model and Effort as shown in a Setting change ("Opus 5.5 high"; the model alone when no Effort)."""
    return f"{short_model(model)} {effort}" if effort else short_model(model)


LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


def _host_name(netloc: str) -> str:
    """The host of a Host header or Origin netloc, without its port."""
    return netloc.rpartition(":")[0] if netloc.rpartition(":")[2].isdigit() else netloc


DOT_COLORS = [f"var(--s{n})" for n in range(1, 7)]  # a Data root keeps its color by config position

HEALTH = "claude-cost"  # what GET /healthz answers, so `serve` recognises a running instance


def create_app(service_factory: Callable[..., QueryService],
               now: Callable[[], datetime],
               refresh: Callable[[], object] | None = None, top_n: int = 10,
               update_available: Callable[[], Release | None] | None = None,
               roots: Callable[[], Sequence[DataRootInfo]] | None = None,
               manage_roots: RootManager | None = None) -> Flask:
    """`service_factory` is called per request; with `roots` (the configured Data roots, read per request)
    it gets the selected roots (a list, in config order; None when no `root` parameter picks a subset),
    else no argument. The selection is the repeated `root=<name>` query parameter; names that are not
    configured are ignored, and none left means every root. `refresh` runs ingest: on page load when the
    last ingest is older than the refresh_stale_seconds setting (60 s), and on POST /refresh (the Refresh button).
    `manage_roots` (add, rename, remove; each raises RootError when it refuses) turns on POST /roots/add,
    /roots/rename and /roots/remove and the matching controls in the header panel."""
    app = Flask(__name__)

    @app.before_request
    def local_requests_only():
        """The server binds to loopback, but a web page can still reach it by DNS rebinding or a
        cross-site form post. Refuse a foreign Host (reads); refuse a state-changing request that a browser says came from
        another origin, including another local port (CSRF). The browser-set Origin and Sec-Fetch-Site
        headers stand in for a token: a page cannot forge them."""
        if _host_name(request.host) not in LOCAL_HOSTS:
            abort(400, "this server answers only on localhost")
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        origin = request.headers.get("Origin")
        # Compare the full netloc, port included, on purpose: another local port is another origin.
        if (origin and urlsplit(origin).netloc != request.host
                or request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")):
            abort(403, "cross-site request refused")

    app.jinja_env.globals["update_available"] = update_available or (lambda: None)
    app.jinja_env.globals["avoidable"] = format_avoidable
    app.jinja_env.globals["tooltip"] = TOOLTIPS.__getitem__  # a missing key raises KeyError
    make_service = service_factory

    def selected_roots() -> list[DataRootInfo]:
        """The Data roots this request counts: the valid `root` names in the URL, else every root."""
        every = list(roots())
        names = set(request.args.getlist("root"))
        return [r for r in every if r.name in names] or every

    def explicit_root_names() -> list[str]:
        """`root` names to carry in links: only when the URL picks a proper subset."""
        if roots is None or not has_request_context():
            return []
        chosen = selected_roots()
        return [] if len(chosen) == len(roots()) else [r.name for r in chosen]

    @app.template_global()
    def root_inputs() -> Markup:
        """Hidden `root` fields for a GET form: a browser replaces the action's query with the form's
        fields, so the picked Data roots must ride as fields."""
        return Markup("".join(f'<input type="hidden" name="root" value="{escape(n)}">'
                              for n in explicit_root_names()))

    @app.url_defaults
    def keep_root_selection(endpoint, values):
        if endpoint != "static" and "root" not in values and (names := explicit_root_names()):
            values["root"] = names

    @app.context_processor
    def root_select():
        if roots is None:
            return {}
        chosen = selected_roots()
        return {"data_roots": [(i, i in chosen, DOT_COLORS[n % len(DOT_COLORS)]) for n, i in enumerate(roots())],
                "all_roots_selected": len(chosen) == len(roots()), "can_manage_roots": manage_roots is not None}

    def service_factory() -> QueryService:
        if roots is None:
            svc = make_service()
        else:
            chosen = selected_roots()
            svc = make_service(None if len(chosen) == len(roots()) else chosen)
        g.setdefault("services", []).append(svc)
        return svc

    @app.teardown_appcontext
    def close_services(_exc):
        for svc in g.pop("services", []):
            svc.close()

    def helper_service() -> QueryService:
        """One service per request for the label helpers, so they share a single rollup."""
        if "helper_service" not in g:
            g.helper_service = service_factory()
        return g.helper_service

    @app.template_global()
    def session_label(session_id: str, link: bool = True, period: Period | None = None) -> Markup:
        """A Session by its label, the id on hover; linked to its Session page unless `link` is off.
        With `period`, the page also shows the Session's spend in that Period."""
        if "session_labels" not in g:
            g.session_labels = helper_service().session_labels()
        label, sid = escape(g.session_labels.get(session_id, session_id)), escape(session_id)
        if not link or session_id not in g.session_labels:  # unknown to the store: nothing to open
            return Markup(f'<span class="id" title="{sid}">{label}</span>')
        args = {"from": period.start.isoformat(), "to": period.end.isoformat()} if period else {}
        return Markup(f'<a href="{escape(url_for("session_timeline", session_id=session_id, **args))}" '
                      f'class="id" title="{sid}">{label}</a>')

    @app.template_global()
    def root_name(path: str) -> str:
        """A Data root by its configured name, the path when it is no longer configured."""
        return next((r.name for r in roots() if str(r.path) == path), path) if roots else path

    app.add_template_global(short_model)
    app.add_template_global(model_family)
    app.add_template_global(setting_change_label)

    @app.template_global()
    def project_name(key: str) -> str:
        """A project by its display name, the key when it has none."""
        if "project_names" not in g:
            g.project_names = helper_service().project_names()
        return g.project_names.get(key, key)

    if manage_roots is not None:
        def root_change(action: Callable[[], DataRootInfo | tuple[DataRootInfo, str | None]]):
            """Run a root change; the answer is JSON for the header panel: the root's name (with a
            `warning` when the change was made but something after it failed), or an error to show inline."""
            try:
                done = action()
                root, warning = done if isinstance(done, tuple) else (done, None)
                return jsonify(name=root.name, **({"warning": warning} if warning else {}))
            except RootError as e:
                return jsonify(error=str(e)), 400
            except (ConfigError, OSError, sqlite3.Error, StoreError) as e:  # the panel shows the real message
                return jsonify(error=str(e) or type(e).__name__), 500

        @app.post("/roots/add")
        def add_root():
            f = request.form
            return root_change(lambda: manage_roots.add(f.get("path", ""), f.get("name"), f.get("desktop_store")))

        @app.post("/roots/rename")
        def rename_root():
            return root_change(lambda: manage_roots.rename(request.form.get("root", ""), request.form.get("name", "")))

        @app.post("/roots/remove")
        def remove_root():
            return root_change(lambda: manage_roots.remove(request.form.get("root", "")))

    @app.get("/healthz")
    def healthz():
        return HEALTH, 200, {"Content-Type": "text/plain"}

    @app.post("/refresh")
    def force_refresh():
        if refresh:
            refresh()
        return redirect(url_for("dashboard"))  # url_defaults carries the selection

    @app.get("/")
    def dashboard():
        service = helper_service()
        mode = request.args.get("period", DEFAULT_PERIOD_MODE)
        if mode not in (*PERIOD_MODES, CUSTOM_MODE):
            abort(400, f"period must be one of {', '.join((*PERIOD_MODES, CUSTOM_MODE))}")
        custom = None
        if mode == CUSTOM_MODE:
            try:
                custom = Period(date.fromisoformat(request.args["start"]),
                                date.fromisoformat(request.args["end"]))
            except (KeyError, ValueError):
                abort(400, "a custom period needs start and end dates like 2026-10-01")
        # the form sends a hidden 0 before the checkbox's 1, so the last value wins
        include_today = request.args.getlist("include_today")[-1:] != ["0"]
        try:  # reject a bad Period before any ingest or query work
            resolve_periods(mode, service.today(now()), include_today, custom)
        except ValueError as e:
            abort(400, str(e))
        if refresh:
            last = service.last_ingest_epoch()
            if last is None or now().timestamp() - last > service.stale_after_seconds():
                refresh()
                g.pop("helper_service", None)
                g.pop("session_labels", None)
                g.pop("project_names", None)
                service = helper_service()
        today = service.today(now())
        days = service.daily_spend(today - timedelta(days=DASHBOARD_DAYS - 1), today)
        comparison = service.period_comparison(mode, now(), include_today, top_n, custom)
        first = service.first_request_day() or today
        custom_link = lambda start: url_for("dashboard", period=CUSTOM_MODE, start=start.isoformat(),
                                            end=today.isoformat())
        rail = [(PERIOD_LABELS[m], url_for("dashboard", period=m), m == mode) for m in PERIOD_MODES]
        shortcuts = [("Last 14 days", today - timedelta(days=13)), ("Last 30 days", today - timedelta(days=29)),
                     ("Last 90 days", today - timedelta(days=89)),
                     ("Year to date", max(today.replace(month=1, day=1), first)), ("All time", first)]
        cur = comparison.current
        return render_template(
            "dashboard.html",
            trigger_label=f"{PERIOD_LABELS.get(mode, 'Custom')} · {_short_day(cur.start)} – {_short_day(cur.end)}",
            rail=rail,
            first=first,
            today=today,
            shortcuts=[(label, custom_link(start)) for label, start in shortcuts],
            days=days,
            total=sum(d.cost for d in days),
            comparison=comparison,
            cache=service.cache_card(mode, now(), include_today, custom),
            include_today=include_today,
            unpriced=service.unpriced_models(),
            spotlights=service.top_spotlights(mode, now(), include_today, top_n, custom),
            top_findings=service.top_findings(mode, now(), include_today, top_n, custom),
            top_extensions=service.top_extensions(cur, limit=10),
            chart_data=[{"day": d.day.isoformat(), "cost": round(d.cost, 4)} for d in days],
        )

    startup_sorts = {  # sort key -> the figure it orders by; a missing use count sorts below 0
        "kind": lambda r: r.kind, "name": lambda r: r.name, "tokens": lambda r: r.tokens,
        "cost": lambda r: r.cost, "main": lambda r: r.main_cost, "subagent": lambda r: r.subagent_cost,
        "loaded": lambda r: r.loaded, "used": lambda r: -1 if r.used is None else r.used,
        "uses": lambda r: -1 if r.uses is None else r.uses, "last": lambda r: r.last_loaded}

    @app.get("/startup")
    def startup_page():
        mode = request.args.get("period", DEFAULT_PERIOD_MODE)
        if mode not in (*PERIOD_MODES, CUSTOM_MODE):
            abort(400, f"period must be one of {', '.join((*PERIOD_MODES, CUSTOM_MODE))}")
        custom = None
        if mode == CUSTOM_MODE:
            try:
                custom = Period(date.fromisoformat(request.args["start"]),
                                date.fromisoformat(request.args["end"]))
            except (KeyError, ValueError):
                abort(400, "a custom period needs start and end dates like 2026-10-01")
        try:  # reject a bad query before any ingest
            current, _, _ = resolve_periods(mode, service_factory().today(now()), True, custom)
        except ValueError as e:
            abort(400, str(e))
        sort = request.args.get("sort", "-cost")
        if sort.lstrip("-") not in startup_sorts:
            abort(400, f"sort must be one of {', '.join(startup_sorts)}, optionally with a leading -")
        service = page_service()
        report = service.startup(current)
        # ties keep the CLI's order (kind, name) in both directions: the sort is stable
        rows = sorted(sorted(report.rows, key=lambda r: (r.kind, r.name)),
                      key=startup_sorts[sort.lstrip("-")], reverse=sort.startswith("-"))
        spend = sum(d.cost for d in service.daily_spend(current.start, current.end))
        period_args = {"period": mode, **({"start": current.start.isoformat(), "end": current.end.isoformat()}
                                          if custom else {})}

        def sort_link(key: str) -> str:
            new = f"-{key}" if sort == key else key if sort == f"-{key}" else (
                key if key in ("kind", "name") else f"-{key}")
            return url_for("startup_page", **period_args, sort=new)
        return render_template(
            "startup.html", report=report, rows=rows, current=current, sort=sort, sort_link=sort_link,
            share=lambda cost: f"{cost / spend * 100:.1f}%" if spend else "0.0%",
            day=lambda epoch: service.local_time(epoch).date().isoformat(),
            rail=[(PERIOD_LABELS[m], url_for("startup_page", period=m), m == mode) for m in PERIOD_MODES],
            mode=mode)

    @app.get("/compact")
    def compact():
        return render_template("compact.html", a=service_factory().compact_thresholds())

    @app.get("/findings")
    def findings():
        service = service_factory()
        since = _since_arg()
        return render_template("findings.html", findings=service.findings(since, _until(service, since)), since=since,
                               note=NOT_ADDITIVE_NOTE, drain=DRAIN, opportunity=OPPORTUNITY)

    @app.get("/findings/<finding_id>")
    def finding_detail(finding_id: str):
        if new := RENAMED_IDS.get(finding_id):
            abort(404, f"The finding id {finding_id} is now {new}: see /findings/{new}")
        since = _since_arg()
        service = service_factory()
        try:
            f = service.finding(finding_id, since, _until(service, since))
        except KeyError:
            abort(404)
        return render_template("finding.html", f=f, since=since, note=NOT_ADDITIVE_NOTE, top=FINDING_ROWS)

    def _until(service, since):
        """With `since` the Period ends today, which the Unused startup item Drain looks back from."""
        return service.today(now()) if since else None

    def _since_arg():
        try:
            text = request.args.get("since")
            return parse_since(text, service_factory().today(now())) if text else None
        except ValueError:
            abort(400, "since must be a date like 2026-10-01 or days like 7d")

    @app.get("/compare")
    def compare():
        service = service_factory()
        mode = request.args.get("mode", "week")
        if mode not in COMPARISON_MODES:
            abort(400, f"mode must be one of {', '.join(COMPARISON_MODES)}")
        try:
            starts = [date.fromisoformat(v) for v in request.args.getlist("p")]
            baseline = (date.fromisoformat(request.args["baseline"])
                        if request.args.get("baseline") else None)
            result = service.comparison(mode, starts, now(), baseline) if len(set(starts)) >= 2 else None
        except ValueError as e:
            abort(400, str(e))
        chart = None
        if result:
            chart = {"labels": list(range(1, result.day_count + 1)),
                     "series": [{"label": f"{e.period.start}", "data": [round(c, 4) for c in e.daily]}
                                for e in result.entries]}
        return render_template(
            "compare.html", mode=mode, modes=COMPARISON_MODES, result=result, chart_data=chart,
            available=service.available_periods(mode, now()), selected=set(starts),
            baseline=result.baseline if result else None)

    @app.get("/spotlights")
    def spotlight_list():
        service = service_factory()
        return render_template("spotlights.html", spotlights=service.spotlights(),
                               auto_enabled=service.auto_spotlights_enabled(),
                               pending=sum(len(g.suggested) for g in service.suggestions()),
                               dismissed_keys=service.dismissed_key_rows())

    @app.get("/spotlights/triage")
    def spotlight_triage():
        return render_template("spotlight_triage.html", groups=service_factory().suggestions())

    def _triage(action):
        try:
            action(service_factory(), request.form.get("key", ""), request.form.get("session", ""))
        except SpotlightError as e:
            abort(400, str(e))
        return redirect(url_for("spotlight_triage"))

    @app.post("/spotlights/triage/accept")
    def spotlight_triage_accept():
        return _triage(lambda s, key, sid: s.add_sessions(key, [sid], create=False))

    @app.post("/spotlights/triage/dismiss")
    def spotlight_triage_dismiss():
        return _triage(lambda s, key, sid: s.remove_session(key, sid))

    @app.post("/spotlights/restore-key")
    def spotlight_restore_key():
        try:
            service_factory().restore_key(request.form.get("key", ""))
        except SpotlightError as e:
            abort(400, str(e))
        return redirect(url_for("spotlight_list"))

    @app.post("/spotlights")
    def spotlight_create():
        name = request.form.get("name", "")
        try:
            sp_id = service_factory().create_spotlight(
                name, request.form.getlist("session"), request.form.getlist("include"))
        except SpotlightError as e:
            abort(400, str(e))
        return redirect(url_for("spotlight_page", name=sp_id))

    @app.get("/spotlights/compare")
    def spotlight_compare():
        service = service_factory()
        names = request.args.getlist("s")
        try:
            details = service.spotlight_comparison(names) if len(set(names)) >= 2 else None
        except KeyError as e:
            abort(404, f"no Spotlight named {e.args[0]!r}")
        except SpotlightError as e:
            abort(400, str(e))
        chart = None
        if details:
            n = max(len(d.days) for d in details)
            chart = {"labels": list(range(1, n + 1)),
                     "series": [{"label": d.summary.name, "data": [round(x.cost, 4) for x in d.days]}
                                for d in details]}
        return render_template("spotlight_compare.html", details=details, chart_data=chart,
                               available=service.spotlights(), selected=set(names))

    @app.get("/spotlights/<path:name>")
    def spotlight_page(name):
        service = service_factory()
        try:
            detail = service.spotlight(name)
        except KeyError:
            abort(404, f"no Spotlight named {name!r}")
        except SpotlightError as e:
            abort(400, str(e))
        chart = {"labels": [d.day.isoformat() for d in detail.days],
                 "series": [{"label": c, "data": [round(d.components[c], 4) for d in detail.days]}
                            for c in detail.components]}
        return render_template("spotlight.html", d=detail, chart_data=chart,
                               includable=service.includable_spotlight_choices(name))

    @app.get("/api/daily-cost")
    def daily_cost():
        try:
            start = date.fromisoformat(request.args["start"])
            end = date.fromisoformat(request.args["end"])
        except (KeyError, ValueError):
            abort(400, "start and end must be dates like 2026-10-01")
        if end < start:
            abort(400, "end must not be before start")
        if (end - start).days >= MAX_DAILY_COST_DAYS:
            abort(400, f"span must be under {MAX_DAILY_COST_DAYS} days")
        return jsonify(days=[{"day": d.day.isoformat(), "cost": round(d.cost, 4), "requests": d.requests}
                             for d in service_factory().daily_spend(start, end)])

    @app.get("/api/session-search")
    def session_search():
        found = service_factory().search_sessions(
            request.args.get("q", ""), request.args.get("name", ""), request.args.getlist("exclude"))
        return jsonify(results=[
            {"id": c.session_id, "short_id": short_id(c.session_id), "label": c.label,
             "cost": round(c.cost, 2), "kind": c.kind, "suggested": c.suggested} for c in found])

    def _edit(name, action):
        service = service_factory()
        try:
            action(service)
            sp_id = service.resolve_spotlight(name)
        except SpotlightError as e:
            abort(400, str(e))
        return redirect(url_for("spotlight_page", name=sp_id))

    @app.post("/spotlights/<path:name>/add")
    def spotlight_add(name):
        return _edit(name, lambda s: s.add_sessions(name, request.form.getlist("session")))

    @app.post("/spotlights/<path:name>/remove")
    def spotlight_remove(name):
        return _edit(name, lambda s: s.remove_session(name, request.form.get("session", "")))

    @app.post("/spotlights/<path:name>/restore")
    def spotlight_restore(name):
        return _edit(name, lambda s: s.restore_session(name, request.form.get("session", "")))

    @app.post("/spotlights/<path:name>/dismiss-key")
    def spotlight_dismiss_key(name):
        try:
            service_factory().dismiss_key(name)
        except SpotlightError as e:
            abort(400, str(e))
        return redirect(url_for("spotlight_list"))

    @app.post("/spotlights/<path:name>/lock")
    def spotlight_lock(name):
        return _edit(name, lambda s: s.lock_spotlight(name))

    @app.post("/spotlights/<path:name>/unlock")
    def spotlight_unlock(name):
        return _edit(name, lambda s: s.unlock_spotlight(name))

    @app.post("/spotlights/<path:name>/rename")
    def spotlight_rename(name):
        return _edit(name, lambda s: s.rename_spotlight(name, request.form.get("name", "")))

    @app.post("/spotlights/<path:name>/include")
    def spotlight_include(name):
        def action(service):
            for other in request.form.getlist("spotlight"):
                service.include_spotlight(name, other)
        return _edit(name, action)

    @app.post("/spotlights/<path:name>/exclude")
    def spotlight_exclude(name):
        def action(service):
            for other in request.form.getlist("spotlight"):
                service.exclude_spotlight(name, other)
        return _edit(name, action)

    @app.post("/spotlights/<path:name>/delete")
    def spotlight_delete(name):
        try:
            service_factory().delete_spotlight(name)
        except SpotlightError as e:
            abort(400, str(e))
        return redirect(url_for("spotlight_list"))

    def page_service() -> QueryService:
        service = service_factory()
        if refresh:
            last = service.last_ingest_epoch()
            if last is None or now().timestamp() - last > service.stale_after_seconds():
                refresh()
                service = service_factory()
        return service

    def page_spec() -> ExploreSpec:
        try:
            return ExploreSpec.from_query(request.args.items(multi=True))
        except ValueError as e:
            abort(400, str(e))

    def run_page(service: QueryService, compute, spec: ExploreSpec):
        """Run `compute` (a `service` method) on the spec with Date presets resolved against today."""
        try:
            return compute(spec.resolved(service.today(now())))
        except ValueError as e:  # an unknown sort key
            abort(400, str(e))

    @app.template_filter()
    def tilde_tokens(n: int) -> str:
        """An estimated token count, like the CLI's: ~950, ~12.3k."""
        return f"~{n / 1000:.1f}k" if n >= 1000 else f"~{n}"

    @app.template_global()
    def sort_url(endpoint: str, spec: ExploreSpec, current: str, key: str) -> str:
        """Header link: sort by `key` (descending first for numbers and dates), or flip the direction when it is already the sort."""
        if current == key:
            new = f"-{key}"
        elif current == f"-{key}":
            new = key
        else:
            new = f"-{key}" if key in explore.DESC_FIRST else key
        return page_url(endpoint, replace(spec, sort=new))

    @app.template_global()
    def page_url(endpoint: str, spec: ExploreSpec, **extra) -> str:
        """URL of the Sessions or Explore page (or a CSV) for `spec`: filters live in the query string."""
        params: dict[str, list[str]] = {}
        for key, value in spec.to_query():
            params.setdefault(key, []).append(value)
        return url_for(endpoint, **{**params, **extra})

    def filter_ui(service: QueryService, spec: ExploreSpec) -> dict:
        """What the filter popover and chips need: the chips, and the filters the popover lists."""
        names = {k: service.value_names(k) for k in ("project", "session")}
        chips = explore.chips(spec, names)
        summary = {c.key: c.text for c in chips}
        today = service.today(now())
        date_view = {"presets": [list(p) for p in explore.DATE_PRESETS.items()],
                     "min": (service.first_request_day() or today).isoformat(), "max": today.isoformat(),
                     "costsUrl": url_for("daily_cost")}
        return {"chips": chips,
                "dims": [{"key": k, "label": d.label, "kind": {"date": "date", "session_name": "contains"}.get(k, "options"),
                          "values": spec.filters.get(k, ()), "summary": summary.get(k, ""),
                          **(date_view if k == "date" else {})}
                         for k, d in explore.DIMENSIONS.items() if d.filterable]}

    @app.get("/filter-options")
    def filter_options():
        key = request.args.get("dimension", "")
        filterable = [k for k, d in explore.DIMENSIONS.items() if d.filterable]
        if key not in filterable:
            abort(400, f"dimension must be one of {', '.join(filterable)}")
        if key == "date":  # presets, not the days that have requests
            return jsonify({"dimension": key, "options": [
                {"value": k, "label": label} for k, label in explore.DATE_PRESETS.items()]})
        service = page_service()
        options = service.filter_options(page_spec().resolved(service.today(now())), key,
                                         request.args.get("q", ""))
        return jsonify({"dimension": key, "options": [
            {"value": o.value, "label": o.label, "count": o.count, "id": o.id, "meta": o.meta}
            for o in options]})

    def top_by_cost(rows, tiebreak):
        """The chart's rows: the costliest CHART_ROWS, whatever the table's sort."""
        return sorted(rows, key=lambda r: (-r.cost, tiebreak(r)))[:CHART_ROWS]

    @app.get("/explore")
    def explore_page():
        spec = page_spec()
        service = page_service()
        result = run_page(service, service.explore, spec)
        top = top_by_cost(result.rows, lambda r: r.value)
        return render_template(
            "explore.html", spec=spec, result=result, split_extension=explore.split_extension,
            split_startup_item=explore.split_startup_item, breakdown_dims=explore.breakdowns(),
            filters=filter_ui(service, spec), fmt_cost=explore.fmt_cost,
            fmt_share=explore.fmt_share,
            chart_data={"label": result.label,
                        "labels": [project_name(r.value) if result.group == "project" else r.value
                                   for r in top],
                        "costs": [round(r.cost, 4) for r in top]})

    @app.get("/sessions")
    def sessions_page():
        spec = page_spec()
        service = page_service()
        result = run_page(service, service.sessions, spec)
        top = top_by_cost(result.rows, lambda r: r.session_id)
        return render_template(
            "sessions.html", spec=spec, result=result,
            filters=filter_ui(service, spec), fmt_cost=explore.fmt_cost,
            fmt_share=explore.fmt_share, short_id=short_id,
            chart_data={"label": "Session", "labels": [r.name for r in top],
                        "costs": [round(r.cost, 4) for r in top]})

    def csv_response(body: str, name: str) -> Response:
        return Response(body, mimetype="text/csv", headers={
            "Content-Disposition": f'attachment; filename="claude-cost-{name}.csv"'})

    @app.get("/sessions.csv")
    def sessions_csv():
        service = page_service()
        return csv_response(explore.sessions_to_csv(run_page(service, service.sessions, page_spec())),
                            "sessions")

    @app.get("/explore.csv")
    def explore_csv():
        spec = page_spec()
        service = page_service()
        return csv_response(explore.to_csv(run_page(service, service.explore, spec)), spec.group)

    @app.get("/api/session/<session_id>/timeline")
    @app.get("/api/session/<session_id>/agent/<agent_id>/timeline")
    def session_timeline_rows(session_id: str, agent_id: str | None = None):
        """The Timeline's rows as JSON: each a dict tagged by `kind`, with a local `time`."""
        service = service_factory()
        timeline = service.session_timeline(session_id, agent_id, with_rows=True)
        if timeline is None:
            abort(404)

        def encode(row) -> dict:
            flat = dataclasses.replace(row, rows=()) if row.kind == "subagent" else row
            out = dataclasses.asdict(flat)
            out["time"] = service.local_time(row.ts).strftime("%Y-%m-%d %H:%M:%S")
            if row.kind in ("request", "advisor_call", "subagent"):
                out["modelLabel"] = short_model(row.model)
                out["modelFamily"] = model_family(row.model)
            elif row.kind == "setting_change":
                out["label"] = setting_change_label(row)
            if row.kind == "subagent":
                out["rows"] = [encode(r) for r in row.rows]
            return out
        rows = [encode(r) for r in timeline.rows]
        return jsonify(rows=rows)

    @app.get("/session/<session_id>")
    @app.get("/session/<session_id>/agent/<agent_id>")
    def session_timeline(session_id: str, agent_id: str | None = None):
        service = service_factory()
        timeline = service.session_timeline(session_id, agent_id)
        if timeline is None:
            abort(404)
        period = in_period = None
        if "from" in request.args or "to" in request.args:
            try:
                period = Period(date.fromisoformat(request.args["from"]),
                                date.fromisoformat(request.args["to"]))
            except (KeyError, ValueError):
                abort(400, "from and to must both be dates like 2026-10-01")
            if agent_id is None:
                in_period = service.session_spend(session_id, period)
        advisor_cost: dict[str, float] = {}  # folded into the parent point's bar
        for a in timeline.advisor_calls:
            advisor_cost[a.parent_message_id] = advisor_cost.get(a.parent_message_id, 0.0) + a.cost
        chart = {"labels": [service.local_time(p.ts).strftime("%Y-%m-%d %H:%M:%S")
                            for p in timeline.points],
                 "context": [p.context_tokens for p in timeline.points],
                 "cost": [round(p.cost + advisor_cost.get(p.message_id, 0.0), 4)
                          for p in timeline.points],
                 "cold": [i for i, p in enumerate(timeline.points) if p.cache_event == COLD],
                 "idle": [i for i, p in enumerate(timeline.points) if p.idle],
                 "threshold": [p.threshold for p in timeline.points],
                 "over": [i for i, p in enumerate(timeline.points)
                          if p.threshold is not None and p.context_tokens > p.threshold],
                 "compactions": [{"index": c.before_index, "trigger": c.trigger,
                                  "pre": c.pre_tokens, "post": c.post_tokens, "late": c.late}
                                 for c in timeline.compactions],
                 "late": [{"index": c.before_index, "pre": c.pre_tokens}
                          for c in timeline.compactions if c.late],
                 "settingChanges": [
                     {"index": c.before_index,
                      "label": setting_change_label(c)}
                     for c in timeline.setting_changes]}
        return render_template("session.html", t=timeline, chart_data=chart,
                               period=period, in_period=in_period,
                               suggested_keys=service.session_suggestions(session_id) if agent_id is None else [],
                               when=lambda ts: service.local_time(ts).strftime("%Y-%m-%d %H:%M:%S %Z"))

    return app
