"""Seams: MCP servers in Explore's Extension group-by and filter, through the query service and
the CSV (#178)."""
import csv
import io
from datetime import date

import pytest

from claude_cost.explore import ExploreSpec
from claude_cost.query import Period
from helpers import mcp_result_line, req, tool_use_line

from test_adapters import _client

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
CTX = 100_000  # input tokens of a request: $0.40 on the test model
TEXT = "x" * 36_000  # a tenth of CTX
TENTH = 0.04
M = 1_000_000  # output tokens: $20


def _spec(kinds=("mcp",), group="extension", **filters):
    return ExploreSpec(group, {k: tuple(v) for k, v in filters.items()}, kinds=kinds)


def _rows(svc, **kw):
    return {r.value: r for r in svc.explore(_spec(**kw)).rows}


def _seed(root, **kw):
    """m1 makes the call, m3 and m4 carry the result (a tenth of each one's input cost)."""
    root.write_transcript("p", "s1", [
        req("m1", T.format(1), input=CTX), req("m3", T.format(3), input=CTX, **kw),
        req("m4", T.format(4), input=CTX)],
        extra_lines=[tool_use_line(T.format(2), "tu1", "mcp__figma__tool"),
                     mcp_result_line(T.format(2), "tu1", TEXT)])


def test_a_server_row_is_its_shares_and_none_holds_the_rest_so_rows_add_up_to_the_total(root, service_for):
    _seed(root)
    svc = service_for(root)
    res = svc.explore(_spec())
    rows = {r.value: r for r in res.rows}
    assert set(rows) == {"mcp:figma", "(none)"}
    figma = rows["mcp:figma"]
    assert (figma.cost, figma.requests, figma.invocations) == (pytest.approx(2 * TENTH), 2, 1)
    assert figma.avg_cost == pytest.approx(2 * TENTH)
    assert figma.cost == pytest.approx(svc.top_extensions(WEEK, ("mcp",))[0].cost)
    assert rows["(none)"].cost == pytest.approx(3 * 0.4 - 2 * TENTH)
    assert sum(r.cost for r in res.rows) == pytest.approx(res.total_cost)


def test_none_keeps_the_output_cost_of_a_request_whose_input_side_a_server_shares(root, service_for):
    _seed(root, output=M)
    none = _rows(service_for(root))["(none)"]
    assert none.cost == pytest.approx(3 * 0.4 + 20 - 2 * TENTH)


def test_a_request_another_selected_kind_claims_is_not_left_in_none(root, service_for):
    _seed(root, skills=("review",), attribution_skill="review")
    rows = _rows(service_for(root), kinds=("skill", "mcp"))
    assert rows["(none)"].cost == pytest.approx(0.4 + 0.4 - TENTH)  # m1 and m4; m3 belongs to the skill
    assert rows["mcp:figma"].cost == pytest.approx(2 * TENTH)


def test_filtering_another_breakdown_by_a_server_keeps_only_its_share(root, service_for):
    _seed(root)
    svc = service_for(root)
    res = svc.explore(ExploreSpec("project", {"extension": ("mcp:figma",)}))
    assert res.total_cost == pytest.approx(svc.top_extensions(WEEK, ("mcp",))[0].cost)
    assert [(r.value, r.requests, r.cost) for r in res.rows] == [("p", 2, pytest.approx(2 * TENTH))]


def test_grouping_by_extension_under_a_server_filter_shows_just_that_server(root, service_for):
    _seed(root)
    res = service_for(root).explore(_spec(extension=("mcp:figma",)))
    assert [(r.value, r.cost) for r in res.rows] == [("mcp:figma", pytest.approx(2 * TENTH))]
    assert res.total_cost == pytest.approx(2 * TENTH)


def test_csv_has_mcp_rows_with_kind_and_invocations(root, configure):
    _seed(root)
    body = _client(configure(root)).get("/explore.csv?group=extension&kind=mcp").get_data(as_text=True)
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0][:2] == ["Kind", "Extension"] and rows[0][-2:] == ["Invocations", "Avg / invocation"]
    by = {(r[0], r[1]): r for r in rows[1:]}
    assert by[("mcp", "figma")][2:] == ["0.08", "2", "6.7", "1", "0.08"]
    assert ("", "(none)") in by


def test_a_column_filter_narrows_a_servers_share_too_so_rows_never_exceed_the_total(root, service_for):
    _seed(root, output=M)
    res = service_for(root).explore(_spec(component=("output",)))
    assert res.total_cost == pytest.approx(20)
    assert sum(r.cost for r in res.rows) == pytest.approx(res.total_cost)
    assert {r.value: r.cost for r in res.rows}["mcp:figma"] == pytest.approx(0)


def test_a_server_filter_after_a_column_filter_keeps_its_share_of_the_narrowed_cost(root, service_for):
    _seed(root, output=M)
    res = service_for(root).explore(_spec(extension=("mcp:figma",), component=("cache read", "input")))
    assert res.total_cost == pytest.approx(2 * TENTH)
    assert [(r.value, r.cost) for r in res.rows] == [("mcp:figma", pytest.approx(2 * TENTH))]


def test_filter_options_honour_the_kind_toggles(root, service_for):
    _seed(root, skills=("review",), attribution_skill="review")
    svc = service_for(root)
    both = {o.value for o in svc.filter_options(_spec(kinds=("skill", "mcp")), "extension")}
    assert both == {"skill:review", "mcp:figma", "(none)"}
    assert {o.value for o in svc.filter_options(_spec(kinds=("mcp",)), "extension")} == {"mcp:figma", "(none)"}
