"""Seams: the query service and `drains show` after an ingest: one Computed result per detector
(#285), shared by the Drains list, a finding's page and Explore, with the same figures."""
import io
from dataclasses import replace

import pytest

from claude_cost import cache, cli, findings, ingest, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import QueryService
from claude_cost.session_filters import LearnedFigureError, SessionFilters

from conftest import NOW
from helpers import DataRoot, req
from test_session_filter import js

DAYS = "2026-10-24..2026-10-30"
SINCE, UNTIL = NOW.date().replace(day=24), NOW.date()
COLD, FABLE, FORK = "Cold resume", "Fable usage", "Fork subagent"


@pytest.fixture
def roots(root, tmp_path):
    """Opus 5.5 1h writes cost $8/M, Fable 5.2's $16/M. First contexts of the main Streams: 100K in
    `a`, 50K in `b`, so the median is 75K over both and 100K over `a` alone."""
    root.write_transcript("p", "s1", [
        req("a1", "2026-10-28T10:00:00Z", write_1h=100_000),                           # $0.80
        req("a2", "2026-10-28T13:00:00Z", write_1h=200_000),                           # $1.60, Cold resume
        req("a3", "2026-10-28T13:01:00Z", model="claude-fable-5-2", write_1h=100_000)])  # $1.60
    root.write_subagent_transcript("p", "s1", "f1", [req("f1-1", "2026-10-28T13:02:00Z", write_1h=10_000)],
                                   meta={"agentType": "fork", "isFork": True})          # $0.08
    other = DataRoot(tmp_path / "other")
    other.write_transcript("p", "s2", [
        req("b1", "2026-10-28T11:00:00Z", model="claude-fable-5-2", write_1h=50_000)])  # $0.80
    return root, other


@pytest.fixture
def db(tmp_path, roots):
    path = tmp_path / "store.sqlite"
    conn = store.connect(path)
    ingest.ingest(conn, [r.path for r in roots])
    conn.close()
    return path


@pytest.fixture
def ran(monkeypatch):
    """Which detectors ran, by id."""
    log = []
    defs = [replace(d, detect=lambda ctx, d=d: log.append(d.id) or d.detect(ctx)) for d in findings.all_findings()]
    monkeypatch.setattr(findings, "all_findings", lambda: defs)
    return log


ALL_IDS = [d.id for d in findings.all_findings()]


def service(db, **kw):
    return QueryService(store.connect(db), "UTC", **kw)


def money(x):
    return None if x is None else pytest.approx(x, abs=1e-6)


def figures(f):
    return f.attributed, f.avoidable, len(f.requests), len(f.sessions)


def expected(cost, avoidable, requests, sessions):
    return money(cost), money(avoidable), requests, sessions


# (root selection is `a`, Sessions kept) -> title -> attributed, avoidable, requests, sessions
CASES = {
    "all": (False, None, {COLD: (1.6, 1.0, 1, 1), FABLE: (2.4, 1.2, 2, 2), FORK: (0.08, None, 1, 1)}),
    "root": (True, None, {COLD: (1.6, 0.8, 1, 1), FABLE: (1.6, 0.8, 1, 1), FORK: (0.08, None, 1, 1)}),
    # judged by the unfiltered history: the median stays 75K (ADR-0021)
    "session": (False, ("s1",), {COLD: (1.6, 1.0, 1, 1), FABLE: (1.6, 0.8, 1, 1), FORK: (0.08, None, 1, 1)}),
}


def services(db, roots, case):
    selected, sessions, _ = CASES[case]
    paths = [roots[0].path] if selected else None
    within = None if sessions is None else service(db, roots=paths, filters=SessionFilters(sessions=sessions))
    return service(db, roots=paths), within


@pytest.mark.parametrize("case", CASES)
def test_the_list_and_each_finding_give_these_figures(db, roots, case):
    svc, within = services(db, roots, case)
    listed = svc.findings(SINCE, UNTIL, within=within)
    assert [f.id for f in listed] == ALL_IDS
    want = CASES[case][2]
    assert {f.title: figures(f) for f in listed if f.requests} == {t: expected(*v) for t, v in want.items()}
    if within is None:
        for f in listed:
            assert svc.finding(f.id, SINCE, UNTIL) == f


def explore(db, roots, group, case="all", **filters):
    """Explore on the dates, as the web does: the filters narrow the view, never the judging."""
    svc, _ = services(db, roots, case)
    spec = ExploreSpec(group, {"date": (DAYS,), **filters})
    return {r.value: (r.cost, r.requests) for r in svc.explore(spec).rows}


@pytest.mark.parametrize("case", ["all", "root"])
def test_explore_grouped_by_drain_agrees_with_the_list(db, roots, case):
    want = CASES[case][2]
    rows = explore(db, roots, "drain", case)
    assert rows.pop(COLD) == (money(want[COLD][0]), want[COLD][2])
    assert list(rows) == ["(none)"]
    assert explore(db, roots, "opportunity", case)[FABLE] == (money(want[FABLE][0]), want[FABLE][2])


def test_explore_filtered_by_findings(db, roots):
    # every Request: $0.80 + $1.60 + $1.60 + $0.08 + $0.80 = $4.88
    opus = "claude-opus-5-5"
    assert explore(db, roots, "model", drain=(COLD,)) == {opus: (money(1.6), 1)}
    assert explore(db, roots, "drain", drain=(COLD,)) == {COLD: (money(1.6), 1)}
    assert explore(db, roots, "model", drain=("(none)",)) == {
        opus: (money(0.88), 2), "claude-fable-5-2": (money(2.4), 2)}
    assert explore(db, roots, "drain", opportunity=(FORK,)) == {"(none)": (money(0.08), 1)}
    assert explore(db, roots, "model", drain=(COLD, "(none)"), opportunity=(FABLE,)) == {
        "claude-fable-5-2": (money(2.4), 2)}
    assert explore(db, roots, "model", drain=("no such",)) == {}
    listed = service(db).sessions(ExploreSpec(filters={"date": (DAYS,), "opportunity": (FABLE,)}))
    assert {r.session_id: (r.cost, r.requests) for r in listed.rows} == {
        "s1": (money(1.6), 1), "s2": (money(0.8), 1)}
    assert [(o.value, o.count) for o in service(db).filter_options(ExploreSpec(), "opportunity")] == [
        (FABLE, 2), ("(none)", 1), (FORK, 1)]


def test_drains_show_with_a_session_filter(root, roots, configure):
    env = configure(*roots)
    shown = js(["drains", "show", "cold-resume", "--session", "s1", "--period", "last7"], env)
    assert (shown["attributed"], shown["avoidable_low"], shown["requests"], shown["sessions"]) == (
        money(1.6), money(1.0), 1, 1)


# --- only the detectors that have no result run ---

def test_after_the_list_nothing_that_reads_it_runs_a_detector(db, roots, ran):
    service(db).findings(SINCE, UNTIL)
    assert ran == ALL_IDS
    ran.clear()
    svc = service(db)
    for i in ALL_IDS:
        svc.finding(i, SINCE, UNTIL)
    for group in ("drain", "opportunity"):
        explore(db, roots, group)
    explore(db, roots, "model", drain=(COLD,))
    assert ran == []


def test_after_one_finding_the_list_runs_only_the_others(db, ran):
    svc = service(db)
    one = svc.finding("fable-usage", SINCE, UNTIL)
    assert ran == ["fable-usage"]
    ran.clear()
    listed = svc.findings(SINCE, UNTIL)
    assert ran == [i for i in ALL_IDS if i != "fable-usage"]
    assert one in listed and [f.id for f in listed] == ALL_IDS


@pytest.mark.parametrize("group, filters, want", [
    ("model", {"drain": (COLD,)}, ["cold-resume"]),
    ("model", {"drain": (COLD,), "opportunity": (FORK,)}, ["cold-resume", "fork-subagent"]),
    ("model", {"opportunity": ("no such",)}, []),
    ("drain", {"drain": (COLD,)}, [d.id for d in findings.all_findings() if d.kind == findings.DRAIN]),
    ("model", {"opportunity": ("(none)",)},
     [d.id for d in findings.all_findings() if d.kind == findings.OPPORTUNITY]),
])
def test_explore_runs_only_the_detectors_it_needs(db, roots, ran, group, filters, want):
    explore(db, roots, group, **filters)
    assert ran == want


def test_the_sessions_listing_ignores_the_group_by(db, ran):
    service(db).sessions(ExploreSpec("drain", {"opportunity": (FABLE,)}))
    assert ran == ["fable-usage"]


def test_listing_a_filters_options_needs_every_detector_of_the_kind(db, ran):
    service(db).filter_options(ExploreSpec(filters={"drain": (COLD,)}), "drain")
    assert ran == [d.id for d in findings.all_findings() if d.kind == findings.DRAIN]


def test_each_session_filter_and_selection_has_results_of_its_own(db, roots, ran):
    for case in CASES:
        svc, within = services(db, roots, case)
        svc.findings(SINCE, UNTIL, within=within)
    assert ran == ALL_IDS * 3
    ran.clear()
    svc, within = services(db, roots, "session")
    svc.findings(SINCE, UNTIL, within=within)
    assert ran == []


def _drains(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["drains", *argv], env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("filters", [[], ["--session", "s1"]])
def test_drains_show_runs_only_the_finding_named(roots, configure, ran, filters):
    env = configure(*roots)
    assert cli.main(["ingest"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0
    assert _drains(["show", "fable-usage", *filters], env)[0] == 0
    assert ran == ["fable-usage"]
    ran.clear()
    assert _drains(["show", "fable-usage", "--by", "model", *filters], env)[0] == 0
    code, _, err = _drains(["show", "fable", *filters], env)
    assert code == 1 and "similar: fable-usage" in err
    assert ran == []


def test_drains_list_and_show_share_results_under_a_session_filter(roots, configure, ran):
    env = configure(*roots)
    assert cli.main(["ingest"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0
    assert _drains(["show", "fable-usage", "--session", "s1"], env)[0] == 0
    ran.clear()
    assert _drains(["list", "--session", "s1"], env)[0] == 0
    assert ran == [i for i in ALL_IDS if i != "fable-usage"]
    ran.clear()
    assert _drains(["show", "cold-resume", "--session", "s1"], env)[0] == 0
    assert ran == []


def test_drains_show_of_an_empty_finding_runs_only_it(roots, configure, ran):
    env = configure(*roots)
    assert cli.main(["ingest"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0
    code, _, err = _drains(["show", "cold-resume", "--since", "2026-10-29"], env)
    assert code == 0 and "has no Requests" in err and "last active 2026-10-28" in err
    assert set(ran) == {"cold-resume"}


# --- learned figures, only for the detectors that use them ---

@pytest.fixture
def loaded(monkeypatch):
    log = []

    def counted(owner, name):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *a, **kw: log.append(name) or real(*a, **kw))
    counted(cache, "median_first_context")
    counted(cache, "bare_subagent_context")
    counted(QueryService, "compact_thresholds")
    return log


@pytest.mark.parametrize("finding, want", [
    ("fable-usage", []), ("fork-subagent", []), ("unused-startup-item", []),
    ("cold-resume", ["median_first_context"]), ("oversized-context", ["compact_thresholds"]),
    ("wide-subagent", []),  # no Wide subagent here, so no Bare subagent context either
])
def test_a_detector_run_alone_loads_only_what_it_uses(db, loaded, finding, want):
    service(db).finding(finding)
    assert loaded == want


def test_a_service_with_session_filters_never_judges(db):
    narrowed = service(db, filters=SessionFilters(sessions=("s1",)))
    with pytest.raises(LearnedFigureError):
        narrowed.finding("fable-usage")
