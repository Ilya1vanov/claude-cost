"""Seam: Explore's figures at the edges of a Period, through the query service (#254)."""
from datetime import date, datetime, timedelta, timezone

import pytest

from claude_cost import explore, ingest, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import Period, QueryService

from helpers import DataRoot, req, skill_body_line, slash_command_line, tool_use_line

M = 1_000_000  # one M output tokens of claude-opus-5-5 is $20

# Europe/Berlin is UTC+1 on these days, so the Period runs from 2026-10-26T23:00Z to 2026-10-28T23:00Z
ZONE = "Europe/Berlin"
DAYS = Period(date(2026, 10, 27), date(2026, 10, 28))
DATES = ("2026-10-27..2026-10-28",)


@pytest.fixture
def roots(root, tmp_path):
    other = DataRoot(tmp_path / "other")
    root.write_transcript("edges", "s1", [
        req("before", "2026-10-26T22:59:59.999Z", output=M),
        req("first", "2026-10-27T00:00:00+01:00", output=2 * M),
        req("last", "2026-10-28T22:59:59.999Z", output=4 * M),
        req("after", "2026-10-29T00:00:00+01:00", output=8 * M)])
    # a Skill tool call inside the Period whose Request is before it
    root.write_transcript("tool-call", "s2", [req("t0", "2026-10-26T22:59:00Z", output=M, git_branch="old")], [
        tool_use_line("2026-10-26T23:00:05Z", "u1", "Skill", {"skill": "late"})])
    root.write_transcript("tool-call", "s3", [req("t1", "2026-10-27T10:00:00Z", output=M, attribution_skill="late")])
    # a typed command inside the Period whose Request is after it
    root.write_transcript("typed", "s4", [req("y1", "2026-10-28T23:00:01Z", output=M, git_branch="new")], [
        slash_command_line("c1", "2026-10-28T22:59:59Z", "/typed"),
        skill_body_line("b1", "2026-10-28T22:59:59Z", "c1")])
    root.write_transcript("typed", "s5", [req("y2", "2026-10-27T11:00:00Z", output=M, attribution_skill="typed")])
    # a typed command before the Period whose Request is inside it: not an invocation of the Period
    root.write_transcript("early", "s6", [req("e1", "2026-10-26T23:00:10Z", output=M, attribution_skill="early")], [
        slash_command_line("c2", "2026-10-26T22:59:59Z", "/early"),
        skill_body_line("b2", "2026-10-26T22:59:59Z", "c2")])
    other.write_transcript("elsewhere", "o1", [
        req("o1", "2026-10-27T12:00:00Z", output=16 * M, skills=("late",), attribution_skill="late"),
        req("o2", "2026-10-29T12:00:00Z", output=32 * M)])
    return root, other


@pytest.fixture(params=[False, True], ids=["all-roots", "one-root"])
def selected(request):
    return request.param


@pytest.fixture
def svc(roots, selected, tmp_path):
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [r.path for r in roots])
    return QueryService(conn, ZONE, roots=[roots[0].path] if selected else None)


def _rows(svc, group, kinds=("skill",), **filters):
    spec = ExploreSpec(group, {"date": DATES, **{k: (v,) for k, v in filters.items()}}, kinds=kinds)
    return {r.value: (r.cost, r.requests, r.invocations, r.avg_cost) for r in svc.explore(spec).rows}


def _figures(svc, group, **filters):
    return {k: v[:2] for k, v in _rows(svc, group, **filters).items()}


def test_a_request_counts_from_the_first_instant_of_the_period_to_the_last(svc, selected):
    # edges: `first` and `last`; tool-call: `t1`; typed: `y2`; early: `e1`
    expected = {"edges": (120.0, 2), "tool-call": (20.0, 1), "typed": (20.0, 1), "early": (20.0, 1),
                **({} if selected else {"elsewhere": (320.0, 1)})}
    assert _figures(svc, "project") == expected
    assert _figures(svc, "date") == {
        "2026-10-27": (100.0, 4) if selected else (420.0, 5), "2026-10-28": (80.0, 1)}
    spec = ExploreSpec("date", {"date": DATES})
    assert svc.sessions(spec).total_requests == (5 if selected else 6)
    assert {o.value: o.count for o in svc.filter_options(spec, "date")} == {
        "2026-10-26": 2, "2026-10-27": 4 if selected else 5, "2026-10-28": 1, "2026-10-29": 2 if selected else 3,
        "2026-10-27..2026-10-28": 0}


def test_an_invocation_counts_by_its_own_time_wherever_its_request_is(svc, selected):
    rows = _rows(svc, "extension")
    late = (20.0, 1, 1, 20.0) if selected else (340.0, 2, 2, 170.0)
    assert rows["skill:late"] == late
    assert rows["skill:typed"] == (20.0, 1, 1, 20.0)
    assert rows["skill:early"] == (20.0, 1, 0, None)


@pytest.mark.parametrize("filters,skill", [
    ({"project": "tool-call"}, "late"), ({"project": "typed"}, "typed"),
    ({"model": "claude-opus-5-5"}, "late")])
def test_a_filter_applies_to_the_request_outside_the_period(svc, filters, skill):
    assert _rows(svc, "extension", **filters)[f"skill:{skill}"][2] >= 1


@pytest.mark.parametrize("branch,skill", [("old", "late"), ("new", "typed")])
def test_a_filter_only_the_outside_request_passes_keeps_its_invocation(svc, branch, skill):
    assert _rows(svc, "extension", git_branch=branch) == {f"skill:{skill}": (0.0, 0, 1, 0.0)}


def test_item_breakdown_at_the_edges(svc, selected):
    rows = {r.value: (r.cost, r.requests) for r in svc.item_breakdown(DAYS, ("skill", "late"), "project")}
    assert rows == {"tool-call": (20.0, 1), **({} if selected else {"elsewhere": (320.0, 1)})}
    assert {s.skill: s.invocations for s in svc.top_skills(DAYS)}["late"] == (1 if selected else 2)


def test_a_date_filter_of_several_days_leaves_the_days_between_out(svc, selected):
    spec = ExploreSpec("date", {"date": ("2026-10-26", "2026-10-29")})
    assert {r.value: r.cost for r in svc.explore(spec).rows} == {
        "2026-10-26": 40.0, "2026-10-29": 180.0 if selected else 820.0}


@pytest.mark.parametrize("dates", ["0001-01-01..9999-12-31", "not-a-date..9999-12-31"])
def test_an_extreme_or_malformed_date_filter_still_answers(svc, selected, dates):
    res = svc.explore(ExploreSpec("model", {"date": (dates,)}))
    assert res.total_requests == (9 if selected else 11) or dates.startswith("not")


def _at(text):
    return datetime.fromisoformat(text)


def test_a_period_of_dates_is_whole_days_and_exact_moments_replace_its_ends():
    berlin = timezone(timedelta(hours=1))
    assert DAYS.bounds(berlin) == (_at("2026-10-26T23:00:00Z").timestamp(), _at("2026-10-28T23:00:00Z").timestamp())
    exact = Period(DAYS.start, DAYS.end, _at("2026-10-27T08:00:00.5+01:00"), _at("2026-10-28T09:00:00Z"))
    assert exact.bounds(berlin) == (_at("2026-10-27T07:00:00.5Z").timestamp(), _at("2026-10-28T09:00:00Z").timestamp())


@pytest.mark.parametrize("by", ["project", "session", "date"])
def test_reports_on_a_period_of_exact_moments_leave_out_its_end(svc, by):
    # from `y2` (11:00Z) up to, not at, `last`
    exact = Period(DAYS.start, DAYS.end, _at("2026-10-27T11:00:00Z"), _at("2026-10-28T22:59:59.999Z"))
    assert sum(r.requests for r in svc.item_breakdown(exact, ("skill", "typed"), by)) == 1
    assert svc.item_breakdown(exact, ("skill", "early"), by) == ()
    assert svc.session_spend("s1", exact) == (0.0, 0)


def test_explore_reads_only_the_period_and_the_requests_behind_its_invocations(svc, monkeypatch):
    read, loaded = [], []
    items, load = explore._items, explore.Dimension.load

    def spy_items(*args, **kw):
        found = items(*args, **kw)
        read.append(sorted(i.message_id for i in found if i.message_id != "o1"))
        return found

    def spy_load(self, conn, ids=None):
        out = load(self, conn, ids)
        loaded.append(set(out))
        return out

    monkeypatch.setattr(explore, "_items", spy_items)
    monkeypatch.setattr(explore.Dimension, "load", spy_load)
    in_period = ["e1", "first", "last", "t1", "y2"]
    _figures(svc, "model")
    assert read == [in_period]
    read.clear()
    _rows(svc, "extension")
    assert read == [in_period, ["t0", "y1"]]
    assert set().union(*loaded) <= {*in_period, "t0", "y1", "o1"}


@pytest.mark.parametrize("by", ["project", "session"])
def test_a_split_of_one_item_does_not_name_the_sessions_of_the_whole_store(svc, monkeypatch, by):
    monkeypatch.setattr(svc, "session_labels", lambda: pytest.fail("reads every Request"))
    assert svc.item_breakdown(DAYS, ("skill", "late"), by)


def test_a_drain_splits_over_the_requests_it_covers_alone(root, service_for, monkeypatch):
    root.write_transcript("p", "s1", [
        req("first", "2026-10-30T10:01:00Z", write_1h=20_000),
        req("resume", "2026-10-30T13:00:00Z", write_1h=150_000),
        req("plain", "2026-10-30T13:01:00Z", cache_read=1_000)])
    svc = service_for(root)
    finding = next(f for f in svc.findings() if f.requests)
    read, items = [], explore._items

    def spy(*args, **kw):
        found = items(*args, **kw)
        read.append({i.message_id for i in found})
        return found

    monkeypatch.setattr(explore, "_items", spy)
    rows = svc.finding_breakdown(finding, "model")
    assert read == [{r.message_id for r in finding.requests}]
    assert rows[0].requests == len(finding.requests)
    assert rows[0].cost == pytest.approx(finding.attributed)
