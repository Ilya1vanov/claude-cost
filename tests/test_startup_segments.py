"""The Unused startup item Drain reads Startup items pre-aggregated by segment (#232, ADR-0019), through
ingest and the query service (seam 1). Its figures are those of the Startup ledger's report, which
prices items from the stored parts: each test compares the two, and some pin a worked value."""
import datetime
import sqlite3

import pytest

from claude_cost import ingest, pricing, startup, store
from claude_cost.query import Period, QueryService

from helpers import instructions_line, mcp_listing_line, req, skill_listing_line
from test_unused_listing import HAIKU, _drain, _skill

D29, D30 = datetime.date(2026, 10, 29), datetime.date(2026, 10, 30)
READ = 2e-7  # claude-opus-5-5 per token read


def _report_cost(svc, since, until=None):
    """What the Startup report says the unused-able kinds cost over the days: the Drain's oracle."""
    rows = svc.startup(Period(since, until or since)).rows
    return sum(r.cost for r in rows if r.kind in ("skill", "mcp", "agent", "tool"))


def _sees(svc, since=None, until=None):
    f = _drain(svc, since, until)
    return f.avoidable if f.requests else 0.0


def test_a_period_cutting_a_stream_charges_only_its_requests_inside_it(root, service_for):
    root.write_transcript("p", "s1", [
        req("a", "2026-10-29T10:00:00Z", write_1h=100_000),
        req("b", "2026-10-30T10:00:00Z", cache_read=100_000),
        req("c", "2026-10-30T10:05:00Z", cache_read=100_000),
    ], extra_lines=[skill_listing_line("2026-10-29T09:59:00Z", _skill("big", 10_000))])
    svc = service_for(root)
    assert _sees(svc, D30, D30) == pytest.approx(2 * 10_000 * READ)
    assert _sees(svc, D30, D30) == pytest.approx(_report_cost(svc, D30))
    assert _sees(svc, D29, D29) == pytest.approx(10_000 * 8e-6)
    assert _sees(svc, D29, D30) == pytest.approx(10_000 * 8e-6 + 2 * 10_000 * READ)


def test_a_stream_filed_under_two_projects_is_charged_to_its_first_project_in_the_period(root, service_for):
    listing = [skill_listing_line("2026-10-28T09:59:00Z", _skill("big", 10_000))]
    root.write_transcript("p1", "s1", [req("a", "2026-10-28T10:00:00Z", write_1h=100_000)], extra_lines=listing)
    root.write_transcript("p2", "s1", [req("b", "2026-10-30T10:00:00Z", cache_read=100_000)])
    svc = service_for(root)
    assert _drain(svc, None, None).table.rows[0][2].items[0].startswith("p1:")
    assert _drain(svc, D30, D30).table.rows[0][2].items[0].startswith("p2:")


def test_a_late_connecting_server_a_removal_and_a_return_cost_what_the_report_says(root, service_for):
    body = {"srv": "x" * 28_000}
    root.write_transcript("p", "s1", [
        req("r1", "2026-10-30T10:00:00Z", write_1h=1000),
        req("r2", "2026-10-30T10:05:00Z", cache_read=50_000),
        req("r3", "2026-10-30T10:10:00Z", cache_read=50_000),
        req("r4", "2026-10-30T10:15:00Z", cache_read=50_000),
        req("r5", "2026-10-30T10:20:00Z", cache_read=50_000),
    ], extra_lines=[mcp_listing_line("2026-10-30T10:03:00Z", body),
                    mcp_listing_line("2026-10-30T10:07:00Z", {}, uuid="rm", removed=("srv",)),
                    mcp_listing_line("2026-10-30T10:12:00Z", body, uuid="back")])
    svc = service_for(root)
    f = _drain(svc)
    assert f.avoidable == pytest.approx(_report_cost(svc, D30))
    assert {r.message_id for r in f.requests} == {"r2", "r4", "r5"}  # r3 came while it was gone


def test_a_fork_is_charged_only_for_its_own_requests(root, service_for):
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))]
    root.write_transcript("p", "parent", [req("m1", "2026-10-30T10:00:00Z", write_1h=100_000)], extra_lines=listing)
    root.write_transcript("p", "fork", [req("m1", "2026-10-30T10:00:00Z", write_1h=100_000, forked_from="parent"),
                                        req("f1", "2026-10-30T10:05:00Z", cache_read=100_000)], extra_lines=listing)
    svc = service_for(root)
    assert _sees(svc) == pytest.approx(10_000 * 8e-6 + 10_000 * READ)
    assert _sees(svc) == pytest.approx(_report_cost(svc, D30))


def test_the_tier_surcharge_is_counted_for_a_request_inside_the_period(root, service_for):
    root.write_transcript("p", "s1", [req("r", "2026-10-30T10:00:00Z", model=HAIKU, input=110_000)],
                          extra_lines=[skill_listing_line("2026-10-29T09:59:00Z", _skill("a", 20_000))])
    svc = service_for(root)
    cost = _report_cost(svc, D30)
    request = _drain(svc, D30, D30).requests[0]
    assert _sees(svc, D30, D30) == pytest.approx(cost + (request.cost - cost) * 4 / 5)
    assert _sees(svc, D29, D29) == 0.0


def test_a_selection_charges_only_the_selected_roots_requests_of_a_shared_stream(tmp_path, service_for):
    from helpers import DataRoot
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))]
    a.write_transcript("p", "s1", [req("a1", "2026-10-30T10:00:00Z", write_1h=100_000),
                                   req("a2", "2026-10-30T10:10:00Z", cache_read=100_000)], extra_lines=listing)
    b.write_transcript("p", "s1", [req("b1", "2026-10-30T10:05:00Z", cache_read=100_000),
                                   req("b2", "2026-10-30T10:15:00Z", cache_read=100_000)], extra_lines=listing)
    for roots, expect in ((None, 4), ([a.path], 2), ([b.path], 2)):
        svc = service_for(a, b, selection=roots)
        f = _drain(svc, D30, D30)
        assert len(f.requests) == expect
        assert f.avoidable == pytest.approx(_report_cost(svc, D30))
    only_b = _sees(service_for(a, b, selection=[b.path]), D30, D30)
    assert only_b == pytest.approx(2 * 10_000 * READ)  # b's two reads; a's write is not its cost


def test_a_transcript_that_grows_adds_its_requests_and_only_its_stream_is_worked_out_again(
        root, tmp_path, monkeypatch):
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))]
    root.write_transcript("p", "grows", [req("g1", "2026-10-30T10:00:00Z", write_1h=100_000)], extra_lines=listing)
    root.write_transcript("p", "still", [req("t1", "2026-10-30T10:00:00Z", write_1h=100_000)], extra_lines=listing)
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [root.path])
    first = _drain(QueryService(conn, "UTC"), D30, D30).avoidable
    seen = []
    real = startup.refresh
    monkeypatch.setattr(startup, "refresh", lambda c, streams=None: (seen.append(streams), real(c, streams)))
    root.append_to_transcript("p", "grows", [req("g2", "2026-10-30T10:05:00Z", cache_read=100_000)])
    ingest.ingest(conn, [root.path])
    assert _drain(QueryService(conn, "UTC"), D30, D30).avoidable == pytest.approx(first + 10_000 * READ)
    assert [set(s) for s in seen] == [{("grows", "")}]


def test_a_timezone_change_moves_day_periods_with_no_reingest(root, service_for):
    root.write_transcript("p", "s1", [req("a", "2026-10-30T23:30:00Z", write_1h=100_000)],
                          extra_lines=[skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    conn = service_for(root)._conn
    assert _sees(QueryService(conn, "UTC"), D30, D30) == pytest.approx(10_000 * 8e-6)
    auckland = QueryService(conn, "Pacific/Auckland")  # that instant is 31 October there
    assert _sees(auckland, D30, D30) == 0.0
    assert _sees(auckland, datetime.date(2026, 10, 31), datetime.date(2026, 10, 31)) == pytest.approx(10_000 * 8e-6)


def test_a_price_change_re_prices_the_figures_with_the_rest_of_the_store(root, service_for):
    root.write_transcript("p", "s1", [req("a", "2026-10-30T10:00:00Z", write_1h=100_000),
                                      req("b", "2026-10-30T10:05:00Z", cache_read=100_000)],
                          extra_lines=[skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    assert _sees(service_for(root)) == pytest.approx(10_000 * 8e-6 + 10_000 * READ)
    svc = service_for(root, prices={"claude-opus-5-5": {"input": 8, "output": 20, "cache_read": 1}})
    assert _sees(svc) == pytest.approx(10_000 * 16e-6 + 10_000 * 1e-6)
    assert _sees(svc) == pytest.approx(_report_cost(svc, D30))


def test_mid_day_period_edges_and_equal_timestamps_never_split_a_request(root, tmp_path):
    root.write_transcript("p", "s1", [
        req("a", "2026-10-30T10:00:00Z", write_1h=100_000),
        req("b", "2026-10-30T10:05:00Z", cache_read=100_000),
        req("c", "2026-10-30T10:05:00Z", cache_read=60_000),  # the same instant as b
        req("d", "2026-10-30T10:10:00Z", cache_read=100_000),
    ], extra_lines=[skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [root.path])
    at = lambda hh, mm: datetime.datetime(2026, 10, 30, hh, mm, tzinfo=datetime.timezone.utc).timestamp()
    for lo, hi in ((at(10, 0), at(10, 5)), (at(10, 5), at(10, 10)), (at(10, 1), at(10, 7)), (at(10, 5), at(10, 6))):
        charged = startup.charge_items(conn, lo, hi, lambda p, k, n: True)
        report = sum(r.cost for r in startup.report(conn, lo, hi).rows if r.kind == "skill")
        assert sum(i.cost for i in charged.items.values()) == pytest.approx(report)
    both = startup.charge_items(conn, at(10, 5), at(10, 6), lambda p, k, n: True)
    assert set(both.requests) == {"b", "c"}


def test_a_store_from_before_the_segments_gets_them_when_it_migrates(root, tmp_path):
    root.write_transcript("p", "s1", [req("a", "2026-10-30T10:00:00Z", write_1h=100_000)],
                          extra_lines=[skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    db = tmp_path / "store.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)
    for table in ("startup_item_ids", "startup_streams", "startup_segments", "startup_segment_items",
                  "startup_request_rates"):
        raw.execute(f"DROP TABLE {table}")
    raw.execute("PRAGMA user_version = 13")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # migrates, and fills them
    assert _sees(QueryService(conn, "UTC"), D30, D30) == pytest.approx(10_000 * 8e-6)


def test_items_of_kinds_the_drain_ignores_never_pass_for_another_projects_items(root, tmp_path):
    skill = skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))
    files = {f"/repo/{n}.md": "x" * 4000 for n in "abc"}  # instructions items, which no Drain charges
    root.write_transcript("p0", "s-0", [req("a-p0", "2026-10-30T10:00:00Z", write_1h=100_000)], extra_lines=[skill])
    for project in ("p1", "p2"):
        root.write_transcript(project, f"s-{project}", [
            req(f"a-{project}", "2026-10-30T10:00:00Z", write_1h=100_000),
            req(f"b-{project}", "2026-10-30T10:05:00Z", cache_read=100_000),
        ], extra_lines=[skill, instructions_line("2026-10-30T09:59:30Z", files)])
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [root.path])
    charged = startup.charge_items(conn, float("-inf"), float("inf"), lambda project, kind, name: project == "p2")
    assert set(charged.requests) == {"a-p2", "b-p2"}
    assert sum(c.cost for c in charged.requests.values()) == pytest.approx(sum(i.cost for i in charged.items.values()))


def test_a_change_of_the_token_rates_refreshes_every_stream_at_the_next_ingest(root, tmp_path, monkeypatch):
    from claude_cost import tokens
    root.write_transcript("p", "s1", [req("a", "2026-10-30T10:00:00Z", write_1h=100_000)],
                          extra_lines=[skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [root.path])
    ingest.ingest(conn, [root.path])  # the rates did not change: nothing is worked out again
    rates = lambda: [r[0] for r in conn.execute("SELECT chars_per_token FROM startup_request_rates")]
    assert rates() == [tokens.NEWER_RATES["startup"]]
    monkeypatch.setitem(tokens.NEWER_RATES, "startup", 5.6)
    ingest.ingest(conn, [root.path])
    assert rates() == [5.6]
