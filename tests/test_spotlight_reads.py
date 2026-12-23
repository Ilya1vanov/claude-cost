"""Seam: Spotlight figures from the query service, and what is read to work them out (#287)."""
import re
import sqlite3
from datetime import date

import pytest

from helpers import DataRoot, req

M = 1_000_000  # opus-5-5: $4 input, $20 output
KEY = r"PROJ-\d+"
MONEY = 0.000001


@pytest.fixture
def build(tmp_path, desktop, service_for):
    """A factory of services over two Data roots, with the Spotlights already made; `selection`
    picks roots by letter."""
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "s1", [req("m1", "2026-10-25T10:00:00Z", output=M),
                                   req("m2", "2026-10-29T10:00:00Z", input=M)], branch="proj-1")
    a.write_subagent_transcript("p", "s1", "x1", [req("m3", "2026-10-29T11:00:00Z", output=M // 2)],
                                meta={"agentType": "Explore", "description": "dig"})
    a.write_transcript("p", "s1b", [req("m4", "2026-10-29T12:00:00Z", output=M // 4)])  # s1, resumed
    a.write_transcript("p", "side", [req("m5", "2026-10-28T01:00:00Z", output=M // 4)])
    a.write_transcript("p", "fork", [req("m6", "2026-10-28T02:00:00Z", output=M // 2)])
    a.write_transcript("p", "sugg", [req("m7", "2026-10-28T03:00:00Z", output=M // 10)],
                       prompt="look at PROJ-1")
    a.write_transcript("p", "gone", [req("m8", "2026-10-28T04:00:00Z", output=3 * M // 20)],
                       branch="proj-1")
    b.write_transcript("p", "b1", [req("m9", "2026-10-29T13:00:00Z", output=M)], branch="proj-1")
    b.write_transcript("p", "w", [req("m10", "2026-10-29T14:00:00Z", output=M)])
    desktop.write_session("d1", "s1b", priorCliSessionIds=["s1"])
    desktop.write_session("d2", "side", spawnedFrom={"sessionId": "local_d1", "sideSession": True})
    desktop.write_session("d3", "fork", forkedFromSessionId="local_d1")
    paths = {"a": a.path, "b": b.path}

    def make(selection: str = "ab"):
        return service_for(a, b, desktop=desktop, key_pattern=KEY,
                           selection=None if selection == "ab" else [paths[s] for s in selection])
    svc = make()
    svc.remove_session("PROJ-1", "gone")
    svc.create_spotlight("Work", ["w"], includes=["PROJ-1"])
    svc.create_spotlight("Zed", ["w"])
    svc.create_spotlight("Solo", ["b1"])
    return make


def money(value):
    return pytest.approx(value, abs=MONEY)


def listed(svc):
    return [(s.name, s.total, s.requests, s.sessions, s.first_activity, s.last_activity, s.includes)
            for s in svc.spotlights()]


def row(name, total, requests, sessions, first, last, includes=0):
    return (name, money(total), requests, sessions, date(2026, 10, first), date(2026, 10, last), includes)


def test_the_list(build):
    assert listed(build()) == [row("Work", 84, 7, 4, 25, 29, 1), row("PROJ-1", 64, 6, 3, 25, 29),
                               row("Solo", 20, 1, 1, 29, 29), row("Zed", 20, 1, 1, 29, 29)]


def test_the_list_under_a_data_root_selection(build):
    assert listed(build("b")) == [row("Work", 40, 2, 2, 29, 29, 1), row("PROJ-1", 20, 1, 1, 29, 29),
                                  row("Solo", 20, 1, 1, 29, 29), row("Zed", 20, 1, 1, 29, 29)]
    assert listed(build("a")) == [row("PROJ-1", 44, 5, 2, 25, 29), row("Work", 44, 5, 2, 25, 29, 1)]


def test_a_spotlight_in_full(build):
    d = build().spotlight("PROJ-1")
    assert (d.summary.total, d.summary.requests, d.summary.sessions) == (money(64), 6, 3)
    assert [(s.session_id, s.cost, s.subagent_cost, s.requests, s.joined_as, s.also_in, s.depth,
             s.subtree_cost) for s in d.sessions] == [
        ("s1", money(39), money(10), 4, "Key match", ("Work",), 0, money(44)),
        ("side", money(5), 0, 1, "Side session of s1", ("Work",), 1, money(5)),
        ("b1", money(20), 0, 1, "Key match", ("Solo", "Work"), 0, money(20))]
    assert [(a.session_id, a.agent_id, a.agent_type, a.description, a.cost) for a in d.subagents] == [
        ("s1", "x1", "Explore", "dig", money(10))]
    assert [(r.session_id, r.cost, r.parent_id) for r in d.related] == [("fork", money(10), "s1")]
    assert [(x.session_id, x.cost) for x in d.dismissed] == [("gone", money(3))]
    assert [(x.session_id, x.cost, x.field) for x in d.suggested] == [("sugg", money(2), "prompt")]
    assert [(x.day.day, x.cost) for x in d.days] == [
        (25, money(20)), (26, 0), (27, 0), (28, money(5)), (29, money(39))]
    assert d.days[-1].sessions == {"s1": money(19), "b1": money(20)}
    assert (d.days[-1].subagent.total, d.days[-1].subagent.runs, d.days[-1].subagent.top_type) == (
        money(10), 1, "Explore")
    assert d.days[-1].components["input"] == money(4) and d.days[-1].components["output"] == money(35)
    assert d.components["input"] == money(4) and d.components["output"] == money(60)


def test_included_spotlights_in_full(build):
    d = build().spotlight("Work")
    assert (d.summary.total, d.summary.requests, d.summary.sessions) == (money(84), 7, 4)
    assert [(i.name, i.cost, i.sessions) for i in d.included] == [("PROJ-1", money(64), 3)]
    assert {s.session_id: s.via for s in d.sessions} == {"s1": "PROJ-1", "b1": "PROJ-1", "side": None, "w": None}
    assert [(r.session_id, r.cost) for r in d.related] == [("fork", money(10))]


def test_a_spotlight_under_a_data_root_selection(build):
    d = build("b").spotlight("Work")
    assert [(s.session_id, s.cost) for s in d.sessions] == [("b1", money(20)), ("w", money(20))]
    assert [(i.name, i.cost, i.sessions) for i in d.included] == [("PROJ-1", money(20), 1)]
    assert (d.related, d.dismissed, d.suggested, d.subagents) == ((), (), (), ())
    assert [(x.day.day, x.cost) for x in d.days] == [(29, money(40))]


def test_a_spotlight_with_no_members(build):
    build().create_spotlight("Empty")
    for svc in (build(), build("b")):
        d = svc.spotlight("Empty")
        assert (d.summary.total, d.summary.requests, d.summary.sessions) == (0, 0, 0)
        assert (d.summary.first_activity, d.sessions, d.days, d.subagents) == (None, (), (), ())


def test_a_comparison_shows_each_in_full(build):
    svc = build()
    work, proj, zed = svc.spotlight_comparison(["Work", "PROJ-1", "Zed"])
    assert [work, proj, zed] == [build().spotlight(n) for n in ("Work", "PROJ-1", "Zed")]
    assert [x.summary.total for x in (work, proj, zed)] == [money(84), money(64), money(20)]
    assert [s.session_id for s in zed.sessions] == ["w"] and zed.days[0].sessions == {"w": money(20)}


# ---- less work --------------------------------------------------------------------------

def statements(svc, call) -> list[str]:
    seen: list[str] = []
    svc._conn.set_trace_callback(seen.append)
    try:
        call(svc)
    finally:
        svc._conn.set_trace_callback(None)
    return seen


def reads_of_requests(sql: list[str]) -> list[str]:
    """The statements that read Requests other than as per-Session totals."""
    return [s for s in sql if re.search(r"\bFROM requests\b", s)
            and not re.search(r"GROUP BY sid( ORDER BY first, sid)?$", s)]


def test_the_list_reads_only_per_session_totals(build):
    assert reads_of_requests(statements(build(), lambda s: s.spotlights())) == []


def test_showing_one_reads_only_the_members_requests(build):
    reads = reads_of_requests(statements(build(), lambda s: s.spotlight("Zed")))
    assert reads
    for sql in reads:
        assert """json_each('["w"]')""" in sql


def test_comparing_more_spotlights_takes_no_more_queries(build):
    two = statements(build(), lambda s: s.spotlight_comparison(["Work", "PROJ-1"]))
    four = statements(build(), lambda s: s.spotlight_comparison(["Work", "PROJ-1", "Zed", "Solo"]))
    assert len(four) == len(two)


@pytest.mark.parametrize("selected", [False, True])
def test_equal_day_costs_keep_the_order_the_requests_were_stored_in(tmp_path, service_for, selected):
    a = DataRoot(tmp_path / "a")

    def make():
        return service_for(a, selection=[a.path] if selected else None)
    # stored z first: the other way round from their ids
    a.write_transcript("p", "z", [req("m1", "2026-10-25T10:00:00Z", output=M)])
    make()
    a.write_transcript("p", "a", [req("m2", "2026-10-25T11:00:00Z", output=M)])
    make().create_spotlight("Tie", ["a", "z"])
    assert list(make().spotlight("Tie").days[0].sessions) == ["z", "a"]


def test_more_members_than_sqlite_takes_as_variables(build):
    svc = build()
    svc._conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 5)
    assert svc.spotlight("PROJ-1").summary.total == money(64)
