"""Seams: Explore grouped by Extension through the query service, the page and the CSV (#176)."""
import csv
import io
from datetime import date

import pytest

from claude_cost.explore import ExploreSpec
from claude_cost.query import Period
from helpers import req

from test_adapters import _client

M = 1_000_000  # output tokens: $20 on the test model
T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
ALL = ("skill", "agent", "mcp")


def _spec(kinds=ALL, **filters):
    return ExploreSpec("extension", {k: tuple(v) for k, v in filters.items()}, kinds=kinds)


def _rows(svc, **kw):
    return {r.value: r for r in svc.explore(_spec(**kw)).rows}


def _seed(root):
    root.write_transcript("p", "s1", [
        req("m0", T.format(0), output=M),
        req("m1", T.format(1), output=M, skills=("review",), attribution_skill="review")])
    root.write_subagent_transcript("p", "s1", "a1", [req("m2", T.format(2), output=M),
                                                      req("m3", T.format(3), output=M)],
                                   meta={"agentType": "review"})


def test_rows_are_kind_and_name_and_a_skill_and_an_agent_of_one_name_stay_separate(root, service_for):
    _seed(root)
    rows = _rows(service_for(root))
    assert set(rows) == {"skill:review", "agent:review", "(none)"}
    assert (rows["skill:review"].cost, rows["skill:review"].requests) == (pytest.approx(20), 1)
    assert (rows["agent:review"].cost, rows["agent:review"].requests) == (pytest.approx(40), 2)


def test_rows_carry_the_top_extensions_invocation_figures(root, service_for):
    _seed(root)
    svc = service_for(root)
    rows = _rows(svc)
    for e in svc.top_extensions(WEEK, ("skill", "agent")):
        r = rows[f"{e.kind}:{e.name}"]
        assert (r.cost, r.requests, r.invocations, r.avg_cost) == (
            pytest.approx(e.cost), e.requests, e.invocations, e.avg_per_invocation)
    assert rows["agent:review"].invocations == 1


def test_none_row_holds_what_no_selected_kind_claims(root, service_for):
    _seed(root)
    svc = service_for(root)
    assert _rows(svc)["(none)"].cost == pytest.approx(20)  # m0
    only_skills = _rows(svc, kinds=("skill",))
    assert set(only_skills) == {"skill:review", "(none)"}
    assert only_skills["(none)"].cost == pytest.approx(60)  # m0 and the agent's two


def test_overlapping_only_when_more_than_one_kind_is_selected(root, service_for):
    _seed(root)
    svc = service_for(root)
    assert svc.explore(_spec()).overlapping
    assert not svc.explore(_spec(kinds=("agent",))).overlapping


def test_filtering_another_breakdown_by_an_extension_keeps_its_requests(root, service_for):
    _seed(root)
    svc = service_for(root)
    res = svc.explore(ExploreSpec("project", {"extension": ("agent:review",)}))
    assert [(r.value, r.requests, r.cost) for r in res.rows] == [("p", 2, pytest.approx(40))]
    res = svc.explore(ExploreSpec("project", {"extension": ("skill:review", "agent:review")}))
    assert res.total_requests == 3


def test_subagent_type_group_by_is_unchanged(root, service_for):
    _seed(root)
    svc = service_for(root)
    assert {r.value for r in svc.explore(ExploreSpec("subagent_type")).rows} == {"review", "(main)"}


def test_old_skill_links_open_the_extension_view_with_only_skills():
    old = ExploreSpec.from_query([("group", "skill"), ("skill", "tdd"), ("skill", "review")])
    assert old == ExploreSpec.from_query([("group", "extension"), ("kind", "skill"),
                                          ("extension", "skill:tdd"), ("extension", "skill:review")])
    assert ExploreSpec.from_query([("group", "project"), ("skill", "tdd")]).kinds == ALL
    no_skill = ExploreSpec.from_query([("group", "project"), ("skill", "(no skill)")])
    assert no_skill == ExploreSpec("project", {"extension": ("(none)",)}, kinds=("skill",))
    assert ExploreSpec.from_query([("group", "skill"), ("kind", "agent")]).kinds == ("skill",)


def test_an_old_skill_link_opens_the_skills_only_extension_page(root, configure):
    _seed(root)
    page = _client(configure(root)).get("/explore?group=skill")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert '<option value="extension" selected>' in html
    assert 'type="checkbox" name="kind" value="skill" checked' in html
    table = html.split('id="breakdowns-table"')[1]
    assert "(none)" in table and "Invocations" in table and "agent:review" not in table


def test_kinds_round_trip_through_the_url():
    spec = ExploreSpec.from_query([("group", "extension"), ("kind", "skill"), ("kind", "agent")])
    assert spec.kinds == ("skill", "agent")
    assert ("kind", "agent") in spec.to_query()
    assert ExploreSpec.from_query(spec.to_query()) == spec
    default = ExploreSpec.from_query([("group", "extension")])
    assert default.kinds == ALL
    assert not [p for p in default.to_query() if p[0] == "kind"]
    with pytest.raises(ValueError):
        ExploreSpec.from_query([("kind", "bogus")])
    assert spec.without_dim("extension").kinds == spec.kinds
    assert spec.drill("extension", "(none)").kinds == spec.kinds


def test_page_shows_kind_toggles_invocation_columns_and_none(root, configure):
    _seed(root)
    html = _client(configure(root)).get("/explore?group=extension&kind=skill").get_data(as_text=True)
    assert 'name="kind"' in html and "Invocations" in html and "(none)" in html
    assert "agent:review" not in html


def test_csv_has_kind_invocations_and_average(root, configure):
    _seed(root)
    body = _client(configure(root)).get("/explore.csv?group=extension").get_data(as_text=True)
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0][:2] == ["Kind", "Extension"]
    assert rows[0][-2:] == ["Invocations", "Avg / invocation"]
    by = {(r[0], r[1]): r for r in rows[1:]}
    assert by[("agent", "review")][-2] == "1"
    assert ("", "(none)") in by


def test_kind_selection_survives_a_group_by_change_in_the_form(root, configure):
    _seed(root)
    html = _client(configure(root)).get("/explore?group=project&kind=skill&kind=agent").get_data(as_text=True)
    assert 'type="hidden" name="kind" value="skill"' in html
    assert 'type="hidden" name="kind" value="agent"' in html
    assert 'type="hidden" name="kind" value="mcp"' not in html
    assert 'type="checkbox" name="kind"' not in html
    default = _client(configure(root)).get("/explore?group=project").get_data(as_text=True)
    assert 'name="kind"' not in default


def test_the_last_checked_kind_cannot_be_unchecked(root, configure):
    _seed(root)
    html = _client(configure(root)).get("/explore?group=extension&kind=skill").get_data(as_text=True)
    assert html.count("input[name=kind]:checked") >= 1
