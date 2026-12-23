"""Seam: Explore's Drain filter and grouping judge over the Date filter's days, as `drains show` does
over the same Period (#272). The data is made as in test_drains_default_period: NOW is 2026-10-30."""
from datetime import date

import pytest

from claude_cost import findings
from claude_cost.explore import ExploreSpec

from helpers import req
from test_compact import _ramp_sessions
from test_drains_default_period import UNUSED, load, use
from test_session_filter import js

TITLE = "Unused startup item"
LAST7 = "2026-10-24..2026-10-30"


def spec(group="drain", dates=(LAST7,), **filters):
    return ExploreSpec(group, {**({"date": dates} if dates else {}), **{k: (v,) for k, v in filters.items()}})


def by_drain(svc, **kw):
    return {r.value: (r.cost, r.requests) for r in svc.explore(spec(**kw)).rows}


@pytest.fixture
def made(root, configure):
    """`tdd` is loaded in the last 7 days and was last used 40 days ago."""
    load(root)
    use(root, "2026-09-20T10:00:00Z")
    return configure(root)


@pytest.fixture
def svc(made, root, service_for):
    return service_for(root)


def shown(made):
    f = js(["drains", "show", UNUSED, "--period", "last7"], made)
    assert f["requests"] == 1
    return pytest.approx(f["attributed"]), f["requests"]


def test_grouped_by_drain_over_a_date_range_matches_drains_show(made, svc):
    assert by_drain(svc)[TITLE] == shown(made)


def test_filtered_by_the_drain_matches_drains_show(made, svc):
    cost, requests = shown(made)
    result = svc.explore(spec("model", drain=TITLE))
    assert (result.total_cost, result.total_requests) == (cost, requests)
    listed = svc.sessions(spec(drain=TITLE))
    assert (listed.total_cost, listed.total_requests) == (cost, requests)
    assert [r.session_id for r in listed.rows] == ["load"]


def test_the_filter_options_judge_over_the_date_range(svc):
    assert TITLE in [o.value for o in svc.filter_options(spec(), "drain")]
    assert [o.value for o in svc.filter_options(spec(drain=TITLE), "model")]
    assert [o.value for o in svc.filter_options(spec(drain=TITLE), "session_name", "load")]


def test_without_a_date_filter_the_drain_is_judged_over_all_time(svc):
    assert TITLE not in by_drain(svc, dates=())
    assert svc.sessions(spec(dates=(), drain=TITLE)).rows == ()


def test_dates_with_a_gap_are_judged_as_one_period_from_first_to_last(root, configure, service_for):
    """Used on a day in the gap: judged over the first day to the last, the item is used, though
    neither range alone would see the use."""
    load(root, "2026-08-01T10:00:00Z", "early")
    load(root)
    use(root, "2026-09-10T10:00:00Z")
    ranges = ("2026-08-01..2026-08-07", LAST7)
    assert TITLE not in by_drain(service_for(root), dates=ranges)
    assert TITLE in by_drain(service_for(root), dates=ranges[:1])
    assert TITLE in by_drain(service_for(root), dates=ranges[1:])


def test_a_reversed_date_range_keeps_nothing(svc):
    assert svc.sessions(spec(dates=("2026-10-30..2026-10-24",), drain=TITLE)).rows == ()


def test_the_other_findings_cover_the_same_requests_in_a_range_as_over_all_time(root, service_for):
    """Only the Unused startup item verdict depends on the Period: Explore uses which Requests a
    finding covers, and these ones decide that per Request."""
    _ramp_sessions(root, 20)
    for day in ("10", "28"):
        at = lambda hour: f"2026-10-{day}T{hour}:00:00Z"  # noqa: E731
        root.write_transcript("p", f"s{day}", [
            req(f"first-{day}", at(10), write_1h=20_000),
            req(f"resume-{day}", at(13), write_1h=200_000),  # Cold resume
            req(f"fable-{day}", f"2026-10-{day}T13:30:00Z", model="claude-fable-5-2", output=1_000),
            req(f"big-{day}", at(14), cache_read=400_000)])  # Oversized context
        for agent, meta in (("wide", {"agentType": "x"}), ("fork", {"agentType": "fork", "isFork": True})):
            root.write_subagent_transcript("p", f"s{day}", f"{agent}{day}",
                                           [req(f"{agent}-{day}", at(11), write_1h=300_000)], meta=meta)
    svc = service_for(root)
    ever = {f.id: f.requests for f in svc.findings() if f.id != UNUSED}
    ranged = {f.id: {r.message_id for r in f.requests}
              for f in svc.findings(date(2026, 10, 24), date(2026, 10, 30)) if f.id != UNUSED}
    assert set(ever) == {"cold-resume", "oversized-context", "wide-subagent", "fable-usage", "fork-subagent"}
    for id_, requests in ever.items():
        inside = {r.message_id for r in requests if svc.local_time(r.ts).date() >= date(2026, 10, 24)}
        assert inside and len(inside) < len(requests), id_
        assert ranged[id_] == inside, id_


def test_one_page_finds_once(svc, monkeypatch):
    calls, real = [], svc.findings
    monkeypatch.setattr(svc, "findings", lambda *a, **kw: calls.append(a) or real(*a, **kw))
    opportunity = next(d.title for d in findings.all_findings() if d.kind == "opportunity")
    svc.explore(spec("drain", opportunity=opportunity))
    assert calls == [(date(2026, 10, 24), date(2026, 10, 30))]


def test_the_stored_startup_item_grouping_follows_the_date_filter(svc):
    for dates, requests in (((LAST7,), 1), ((), 0), ((LAST7,), 1)):
        assert svc.explore(spec("startup_item", dates=dates, drain=TITLE)).total_requests == requests
