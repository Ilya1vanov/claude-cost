"""Seam: Explore's Drain filter and grouping judge over the Date filter's days, as `drains show` does
over the same Period (#272). The data is made as in test_drains_default_period: NOW is 2026-10-30."""
import pytest

from claude_cost.explore import ExploreSpec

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
