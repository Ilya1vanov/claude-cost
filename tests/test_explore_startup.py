"""Seams: Explore's Startup item group-by through the query service and the CSV (#201, #209)."""
import csv
import io
import re
from datetime import date

import pytest

from claude_cost.explore import ExploreSpec
from claude_cost.query import Period
from helpers import agent_listing_line, prompt_snapshot_line, req, skill_listing_line

from test_adapters import _client

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
# opus-5-5 per token: input 4e-6, 5m write 5e-6, read 2e-7; 28_000 characters = 10_000 tokens
WRITE, READ = 5e-6, 2e-7
SYSTEM = ("x" * 28_000,)


def _seed(root, project="p", session="s1", extra=()):
    root.write_transcript(project, session, [
        req(f"{session}-m1", T.format(1), write_5m=12_000, output=1_000),
        req(f"{session}-m2", T.format(2), cache_read=12_000, input=50)],
        extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM), *extra])


def _rows(svc, **filters):
    spec = ExploreSpec("startup_item", {k: tuple(v) for k, v in filters.items()})
    res = svc.explore(spec)
    return res, {r.value: r for r in res.rows}


def test_rows_are_items_and_not_startup_context_and_add_up_to_the_total(root, service_for):
    _seed(root)
    res, rows = _rows(service_for(root))
    assert set(rows) == {"system:system prompt", "(not startup context)"}
    assert sum(r.cost for r in res.rows) == pytest.approx(res.total_cost)
    assert not res.overlapping
    assert rows["(not startup context)"].cost == pytest.approx(res.total_cost - rows["system:system prompt"].cost)


def test_an_items_cost_equals_its_cost_in_the_startup_report(root, service_for):
    _seed(root)
    svc = service_for(root)
    ledger = {(r.kind, r.name): r.cost for r in svc.startup(WEEK).rows}
    _, rows = _rows(svc)
    assert rows["system:system prompt"].cost == pytest.approx(ledger[("system", "system prompt")])
    assert rows["system:system prompt"].cost == pytest.approx(10_000 * WRITE + 10_000 * READ)
    assert rows["system:system prompt"].requests == 2


def test_items_of_different_kinds_with_the_same_name_stay_apart(root, service_for):
    _seed(root, extra=[skill_listing_line(T.format(0), {"review": "r" * 280}),
                       agent_listing_line(T.format(0), {"review": "a" * 280})])
    _, rows = _rows(service_for(root))
    assert "skill:review" in rows and "agent:review" in rows


def test_every_filter_applies_and_a_cost_component_narrows_the_items_cost(root, service_for):
    _seed(root)
    _seed(root, project="q", session="s2")
    svc = service_for(root)
    res, rows = _rows(svc, component=("cache read",))
    assert rows["system:system prompt"].cost == pytest.approx(2 * 10_000 * READ)
    assert rows["(not startup context)"].cost == pytest.approx(res.total_cost - rows["system:system prompt"].cost)
    res, rows = _rows(svc, project=("p",))
    assert rows["system:system prompt"].cost == pytest.approx(10_000 * WRITE + 10_000 * READ)
    res, rows = _rows(svc, cache_event=("warm write",))
    assert rows["system:system prompt"].cost == pytest.approx(2 * 10_000 * WRITE)
    assert sum(r.cost for r in res.rows) == pytest.approx(res.total_cost)


def test_a_request_outside_the_date_filter_is_not_charged(root, service_for):
    _seed(root)
    _, rows = _rows(service_for(root), date=("2026-10-30",))
    assert rows == {}


def test_startup_item_is_a_group_by_not_a_filter():
    spec = ExploreSpec.from_query([("group", "startup_item"), ("startup_item", "system:system prompt")])
    assert spec.group == "startup_item" and spec.filters == {}


def test_a_store_without_startup_records_is_all_not_startup_context(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(1), input=1_000)])
    res, rows = _rows(service_for(root))
    assert list(rows) == ["(not startup context)"]
    assert rows["(not startup context)"].cost == pytest.approx(res.total_cost)


def test_csv_has_kind_and_item_columns(root, configure):
    _seed(root)
    body = _client(configure(root)).get("/explore.csv?group=startup_item").get_data(as_text=True)
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == ["Kind", "Startup item", "Cost", "Requests", "Share %"]
    by = {(r[0], r[1]): r for r in rows[1:]}
    assert ("system", "system prompt") in by and ("", "(not startup context)") in by


def test_the_page_renders_with_estimates_marked(root, configure):
    _seed(root)
    html = _client(configure(root)).get("/explore?group=startup_item").get_data(as_text=True)
    assert "system prompt" in html and "(not startup context)" in html


def test_every_row_adds_up_to_the_total_under_each_cost_component_filter(root, service_for):
    _seed(root, extra=[skill_listing_line(T.format(0), {"review": "r" * 2_800}),
                       agent_listing_line(T.format(0), {"Explore": "a" * 2_800})])
    svc = service_for(root)
    for component in ("input", "output", "cache write (5m)", "cache read"):
        res, _ = _rows(svc, component=(component,))
        assert sum(r.cost for r in res.rows) == pytest.approx(res.total_cost), component


def test_the_share_of_a_startup_item_is_marked_as_an_estimate(root, configure):
    _seed(root)
    html = _client(configure(root)).get("/explore?group=startup_item").get_data(as_text=True)
    shares = {name: cells for name, cells in re.findall(
        r"<tr><td>.*?(system prompt|\(not startup context\))</td>(.*?)</tr>", html, re.S)}
    assert re.search(r"<td class=\"num\">~\d+\.\d</td>", shares["system prompt"])
    assert "~" not in shares["(not startup context)"].split("</td>")[2]


def test_not_startup_context_is_what_the_items_leave_of_every_request(root, service_for):
    # m3 costs nothing beyond its items: it adds no Request to the leftover row
    root.write_transcript("p", "s1", [
        req("m1", T.format(1), write_5m=12_000), req("m2", T.format(2), cache_read=12_000),
        req("m3", T.format(3), cache_read=10_000)],
        extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM)])
    _, rows = _rows(service_for(root))
    left = rows["(not startup context)"]
    assert (left.cost, left.requests) == (pytest.approx(2_000 * WRITE + 2_000 * READ), 2)


def test_a_startup_item_row_has_no_sessions_link(root, configure):
    """Startup item is no filter, so the link would open every Session."""
    _seed(root)
    client = _client(configure(root))
    assert "sessions</a>" not in client.get("/explore?group=startup_item").get_data(as_text=True)
    assert "sessions</a>" in client.get("/explore?group=model").get_data(as_text=True)


def test_items_the_filters_leave_no_cost_have_no_row(root, service_for):
    """A Startup item is never charged for output."""
    _seed(root)
    res, rows = _rows(service_for(root), component=["output"])
    assert set(rows) == {"(not startup context)"}
    assert rows["(not startup context)"].cost == pytest.approx(res.total_cost)


def test_the_split_does_not_need_the_stored_parts(root, service_for):
    _seed(root)
    svc = service_for(root)
    spec = ExploreSpec("startup_item", {"component": ("cache read",)})
    before = [(r.value, r.cost, r.requests) for r in svc.explore(spec).rows]
    svc._conn.execute("DELETE FROM startup_items")  # what load time used to price
    assert [(r.value, r.cost, r.requests) for r in svc.explore(spec).rows] == before


def test_the_split_leaves_no_transaction_open_to_block_an_ingest(root, service_for):
    _seed(root)
    svc = service_for(root)
    _rows(svc)
    assert not svc._conn.in_transaction
