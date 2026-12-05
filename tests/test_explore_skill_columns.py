"""Seams: Explore grouped by Extension, Skills only, through the query service, the page and the CSV (#163)."""
import re
from datetime import date

from claude_cost.explore import ExploreSpec
from claude_cost.query import Period
from helpers import req, skill_body_line, slash_command_line

from test_adapters import _client

M = 1_000_000
T = "2026-10-29T10:0{}:00Z"
DAY = Period(date(2026, 10, 29), date(2026, 10, 29))


def _spec(group="extension", **filters):
    """Skills only; a `skill=` filter is the Extension value `skill:<name>`."""
    f = {k: tuple(v) for k, v in filters.items() if k != "skill"}
    if "skill" in filters:
        f["extension"] = tuple(f"skill:{v}" for v in filters["skill"])
    return ExploreSpec(group, f, kinds=("skill",))


def _rows(res):
    """Rows by skill name, the `skill:` prefix dropped."""
    return {r.value.removeprefix("skill:"): r for r in res.rows}


def _seed(root):
    root.write_transcript("proj-a", "s1", [
        req("m1", T.format(0), output=M, skills=("a",)),
        req("m2", T.format(1), output=M, attribution_skill="a"),
        req("m3", T.format(2), output=M, attribution_skill="a"),
        req("m4", T.format(3), output=M)])
    root.write_transcript("proj-b", "s2", [
        req("m5", T.format(0), model="claude-sonnet-5", output=M, skills=("a",)),
        req("m6", T.format(1), model="claude-sonnet-5", output=M, attribution_skill="a")])


def test_a_skill_with_invocations_but_no_attributed_cost_gets_a_row(root, service_for):
    root.write_transcript("proj-a", "s1", [req("m1", T.format(0), output=M, attribution_skill="big")])
    root.write_subagent_transcript("proj-a", "s1", "ag1", [req("m2", T.format(1), output=M, skills=("quiet",))])
    rows = _rows(service_for(root).explore(_spec()))
    assert (rows["quiet"].cost, rows["quiet"].requests, rows["quiet"].invocations,
            rows["quiet"].avg_cost, rows["quiet"].share) == (0, 0, 1, 0.0, 0)
    other = set(_rows(service_for(root).explore(_spec(project=["proj-b"]))))
    assert "quiet" not in other


def test_explore_bounded_by_a_date_range_counts_only_invocations_inside_it(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", "2026-10-20T10:00:00Z", output=M, skills=("a",), attribution_skill="a"),
        req("m2", "2026-10-29T10:00:00Z", output=M, skills=("a",), attribution_skill="a")])
    rows = _rows(service_for(root).explore(_spec(date=["2026-10-28..2026-10-30"])))
    assert rows["a"].invocations == 1


def test_skill_rows_carry_the_top_skills_figures(root, service_for):
    _seed(root)
    svc = service_for(root)
    rows = _rows(svc.explore(_spec()))
    top = {r.skill: r for r in svc.top_skills(DAY)}
    assert top["a"].invocations == 2
    assert (rows["a"].invocations, rows["a"].avg_cost) == (2, top["a"].avg_per_invocation)
    assert rows["a"].avg_cost == rows["a"].cost / 2


def test_no_skill_is_a_row_with_no_average(root, service_for):
    _seed(root)
    row = _rows(service_for(root).explore(_spec()))["(none)"]
    assert (row.invocations, row.avg_cost) == (0, None)


def test_invocations_respect_the_filters(root, service_for):
    _seed(root)
    svc = service_for(root)
    rows = _rows(svc.explore(_spec(project=["proj-a"])))
    assert rows["a"].invocations == 1
    rows = _rows(svc.explore(_spec(model=["claude-sonnet-5"])))
    assert rows["a"].invocations == 1
    assert svc.explore(_spec(date=["2026-10-30"])).rows == ()


def test_a_typed_command_counts_under_the_filters_of_the_request_it_starts(root, service_for):
    root.write_transcript("proj-a", "s1", [req("m1", T.format(2), output=M, attribution_skill="review")],
                          extra_lines=[slash_command_line("c1", T.format(0), "/review"),
                                       skill_body_line("b1", T.format(1), "c1")])
    svc = service_for(root)
    assert {k: r.invocations for k, r in _rows(svc.explore(_spec(project=["proj-a"]))).items()} == {"review": 1}
    assert svc.explore(_spec(project=["proj-b"])).rows == ()


def test_other_groupings_have_no_invocation_figures(root, service_for):
    _seed(root)
    res = service_for(root).explore(_spec("project"))
    assert not res.invocation_columns
    assert all(r.invocations is None and r.avg_cost is None for r in res.rows)


def test_page_shows_the_columns_only_when_grouped_by_extension(root, configure):
    _seed(root)
    client = _client(configure(root))
    table = client.get("/explore?group=extension&kind=skill").get_data(as_text=True).split('id="breakdowns-table"')[1]
    assert "Invocations" in table and "Avg / invocation" in table
    assert "(none)" in table and "—" in table
    other = client.get("/explore?group=project").get_data(as_text=True).split('id="breakdowns-table"')[1]
    assert "Invocations" not in other and "Avg / invocation" not in other


def test_csv_includes_the_columns_only_when_grouped_by_extension(root, configure):
    _seed(root)
    client = _client(configure(root))
    lines = client.get("/explore.csv?group=extension&kind=skill").get_data(as_text=True).splitlines()
    assert lines[0] == "Kind,Extension,Cost,Requests,Share %,Invocations,Avg / invocation"
    by = {ln.split(",")[1]: ln for ln in lines[1:]}
    assert re.fullmatch(r"skill,a,[\d.]+,\d+,[\d.]+,2,[\d.]+", by["a"])
    assert by["(none)"].endswith(",0,")
    assert client.get("/explore.csv?group=project").get_data(as_text=True).splitlines()[0] == \
        "Project,Cost,Requests,Share %"


def test_a_skill_filter_matches_the_invoked_skill_not_the_calling_request(root, service_for):
    _seed(root)  # `a` is invoked from m1 and m5, requests attributed to no skill
    res = service_for(root).explore(_spec(skill=["a"]))
    assert {k: r.invocations for k, r in _rows(res).items()} == {"a": 2}
    res = service_for(root).explore(_spec(skill=["a"], project=["proj-a"]))
    assert {k: r.invocations for k, r in _rows(res).items()} == {"a": 1}


def test_a_malformed_date_filter_does_not_fail_the_extension_grouping(root, service_for):
    _seed(root)
    svc = service_for(root)
    for bad in ("garbage", "2026-13-45..x"):
        svc.explore(_spec(date=[bad]))  # no exception


def test_invocations_match_their_requests_when_the_session_id_differs_from_the_file_stem(root, service_for):
    root.write_transcript("proj-a", "s1", [
        req("m1", T.format(0), model="claude-sonnet-5", output=M, skills=("a",), forked_from="orig"),
        req("m2", T.format(1), output=M)])
    root.write_transcript("proj-a", "s2", [  # the owner copy of m1: the call is stored under s1
        req("m1", T.format(0), model="claude-sonnet-5", output=M, skills=("a",), session_id="zz")])
    svc = service_for(root)
    other = {k: r.invocations for k, r in _rows(svc.explore(_spec(model=["claude-opus-5-5"]))).items()}
    assert "a" not in other  # the call was made by a Sonnet request
    same = {k: r.invocations for k, r in _rows(svc.explore(_spec(model=["claude-sonnet-5"]))).items()}
    assert same["a"] == 1


def test_a_skill_filter_keeps_only_that_skills_invocations_and_rows(root, service_for):
    root.write_transcript("proj-a", "s1", [
        req("m1", T.format(0), output=M, skills=("a",), attribution_skill="a"),
        req("m2", T.format(1), output=M, skills=("other",), attribution_skill="a")])
    res = service_for(root).explore(_spec(skill=["a"]))
    assert {k: r.invocations for k, r in _rows(res).items()} == {"a": 1}
