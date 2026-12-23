"""Daily spend reads only the days it shows (#288): the same figures, from fewer Requests."""
from datetime import date

import pytest

from claude_cost import ingest, store
from claude_cost.query import QueryService
from claude_cost.session_filters import SessionFilters

from conftest import NOW
from helpers import DataRoot, req

M = 1_000_000  # output tokens = $20 on opus-5-5


def money(amount):
    return pytest.approx(amount, abs=1e-6)


def _service(tmp_path, data_roots, timezone="UTC", **kw):
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [r.path for r in data_roots])
    return QueryService(conn, timezone, **kw)


def _days(svc, start, end):
    return [(d.day, d.requests, d.cost) for d in svc.daily_spend(start, end)]


# Berlin is UTC+2 in summer, UTC+1 in winter. Each case: the day, its first second and the next day's.
@pytest.mark.parametrize("day,first,after", [
    (date(2026, 3, 29), "2026-03-28T23:00:00", "2026-03-29T22:00:00"),    # 23 hours
    (date(2026, 10, 25), "2026-10-24T22:00:00", "2026-10-25T23:00:00"),   # 25 hours
    (date(2026, 6, 15), "2026-06-14T22:00:00", "2026-06-15T22:00:00"),    # an ordinary day
])
def test_requests_around_local_midnight_land_on_their_local_day(root, tmp_path, day, first, after):
    def second_before(ts):
        return f"{ts[:11]}{int(ts[11:13]) - 1:02}:59:59"

    root.write_transcript("p", "s1", [
        req("before", second_before(first) + "Z", output=M),
        req("first", first + "Z", output=2 * M),
        req("last", second_before(after) + "Z", output=4 * M),
        req("after", after + "Z", output=8 * M),
    ])
    svc = _service(tmp_path, [root], "Europe/Berlin")
    previous, following = date.fromordinal(day.toordinal() - 1), date.fromordinal(day.toordinal() + 1)
    assert _days(svc, previous, previous) == [(previous, 1, money(20))]
    assert _days(svc, day, day) == [(day, 2, money(120))]
    assert _days(svc, following, following) == [(following, 1, money(160))]


# Havana changes its clocks at midnight: 00:00 does not exist on 8 March and happens twice on 1 November.
@pytest.mark.parametrize("day,first,before", [
    (date(2026, 3, 8), "2026-03-08T05:00:00Z", "2026-03-08T04:59:59Z"),
    (date(2026, 11, 1), "2026-11-01T04:00:00Z", "2026-11-01T03:59:59Z"),
])
def test_a_clock_change_at_midnight_keeps_requests_on_their_local_day(root, tmp_path, day, first, before):
    root.write_transcript("p", "s1", [req("before", before, output=M), req("first", first, output=2 * M)])
    svc = _service(tmp_path, [root], "America/Havana")
    previous = date.fromordinal(day.toordinal() - 1)
    assert _days(svc, previous, previous) == [(previous, 1, money(20))]
    assert _days(svc, day, day) == [(day, 1, money(40))]


@pytest.fixture
def two_roots(tmp_path):
    """Week of 7 Sep and week of 26 Oct, with Requests before, between and after them. s2 is in
    the second Data root."""
    one, two = DataRoot(tmp_path / "one"), DataRoot(tmp_path / "two")
    one.write_transcript("p", "s1", [
        req("a1", "2026-09-06T23:59:59Z", output=100 * M),  # the Sunday before
        req("a2", "2026-09-07T00:00:00Z", output=M),        # Monday of the first week
        req("a3", "2026-09-13T23:59:59Z", output=2 * M),    # its Sunday
        req("a4", "2026-09-14T00:00:00Z", output=100 * M),  # between the weeks
        req("a5", "2026-10-25T23:59:59Z", output=100 * M),
        req("a6", "2026-10-28T12:00:00Z", output=3 * M),
    ])
    two.write_transcript("p", "s2", [
        req("b1", "2026-09-07T12:00:00Z", output=4 * M),
        req("b2", "2026-10-26T00:00:00Z", output=5 * M),
        req("b3", "2026-10-30T11:00:00Z", output=6 * M),
    ])
    return one, two


# Requests and cost per day of 26-30 October
SELECTIONS = {
    "none": (None, None, [(1, 100), (0, 0), (1, 60), (0, 0), (1, 120)], [100, 0, 0, 0, 0, 0, 40]),
    "root": ("two", None, [(1, 100), (0, 0), (0, 0), (0, 0), (1, 120)], [80, 0, 0, 0, 0, 0, 0]),
    "session": (None, "s1", [(0, 0), (0, 0), (1, 60), (0, 0), (0, 0)], [20, 0, 0, 0, 0, 0, 40]),
}


def _selected(tmp_path, roots, selection):
    root_name, session, this_week, first_week = SELECTIONS[selection]
    kw = {}
    if root_name:
        kw["roots"] = [r.path for r in roots if r.path.name == root_name]
    if session:
        kw["filters"] = SessionFilters((session,))
    return _service(tmp_path, roots, **kw), this_week, first_week


@pytest.mark.parametrize("selection", SELECTIONS)
def test_days_shown_and_compared_follow_the_selection(two_roots, tmp_path, selection):
    svc, this_week, first_week = _selected(tmp_path, two_roots, selection)
    assert _days(svc, date(2026, 10, 26), date(2026, 10, 30)) == [
        (date(2026, 10, 26 + i), n, money(cost)) for i, (n, cost) in enumerate(this_week)]
    c = svc.comparison("week", [date(2026, 10, 26), date(2026, 9, 7)], NOW)
    assert [e.daily for e in c.entries] == [
        [money(x) for x in first_week], [money(cost) for _, cost in this_week]]
    # the running week has 5 days, so both are summed over their first 5
    assert [e.cost for e in c.entries] == [money(sum(first_week[:5])), money(sum(n for _, n in this_week))]


def _request_plans(svc, call) -> list[str]:
    """How SQLite reads `requests` in each query `call` makes on it."""
    seen: list[str] = []
    svc._conn.set_trace_callback(seen.append)
    try:
        call()
    finally:
        svc._conn.set_trace_callback(None)
    return [" / ".join(r["detail"] for r in svc._conn.execute("EXPLAIN QUERY PLAN " + q))
            for q in seen if "requests" in q]


@pytest.mark.parametrize("selection", ["none", "root"])
def test_only_the_days_asked_for_are_read(two_roots, tmp_path, selection):
    svc = _selected(tmp_path, two_roots, selection)[0]
    today = _request_plans(svc, lambda: svc.daily_spend(date(2026, 10, 30), date(2026, 10, 30)))
    compared = _request_plans(
        svc, lambda: svc.comparison("week", [date(2026, 10, 26), date(2026, 9, 7)], NOW))
    assert len(today) == 1 and len(compared) == 2  # one query per Period, not one over all of them
    for plan in today + compared:
        assert "requests_ts (ts_epoch>? AND ts_epoch<?)" in plan


def test_a_surface_narrows_the_days_shown(root, tmp_path):
    root.write_transcript("p", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M, entrypoint="cli")])
    root.write_transcript("p", "s2", [req("m2", "2026-10-30T02:00:00Z", output=2 * M, entrypoint="sdk-cli")])
    day = date(2026, 10, 30)
    (spend,) = _service(tmp_path, [root]).daily_spend(day, day, surface="SDK")
    assert (spend.requests, spend.cost) == (1, money(40))
