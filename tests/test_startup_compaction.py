"""Seam: the query service and `claude-cost startup`: what a compaction ends and starts again
(#264, ADR-0015): removed deferred tools, and the announcements read after each boundary."""
import io
import json
from datetime import date

import pytest

from claude_cost.query import Period
from conftest import NOW
from helpers import (compact_line, deferred_tools_line, ingested_main, mcp_listing_line, prompt_snapshot_line, req,
                     skill_listing_line)

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
WRITE, READ = 5e-6, 2e-7  # opus-5-5 per token: 5m write, cache read
# deferred names of 1_700 characters: 1_000 tokens each at the name rate
MCP, BUILTIN = "mcp__Gone__" + "x" * 1_689, "B" * 1_700
KINDS = [pytest.param(MCP, "gone", id="mcp"), pytest.param(BUILTIN, BUILTIN, id="builtin")]


def _reqs(*minutes):
    """A first Request that writes the prompt, then Requests that read all of it."""
    first, *rest = minutes
    return [req(f"m{first}", T.format(first), write_5m=12_000),
            *(req(f"m{m}", T.format(m), cache_read=12_000) for m in rest)]


def _listed(minute, *names, removed=(), uuid="d"):
    return deferred_tools_line(T.format(minute), names, removed=removed, uuid=f"{uuid}{minute}")


def _compacted(minute, uuid="c"):
    return compact_line(f"{uuid}{minute}", T.format(minute), 20_000, 5_000)


def _cost(reads, writes=1, tokens=1_000):
    return pytest.approx(tokens * (writes * WRITE + reads * READ))


def _row(root, service_for):
    (row,) = service_for(root).startup(WEEK).rows
    return row


# --- a removed deferred tool ---

@pytest.mark.parametrize("name, item", KINDS)
def test_a_removed_deferred_tool_counts_before_the_compaction_and_not_after_it(root, configure, name, item):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7),
                          extra_lines=[_listed(0, name), _listed(4, removed=(name,)), _compacted(6)])
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(["startup", "list", "--json"], env=configure(root), now=NOW, out=out, err=err)
    (got,) = json.loads(out.getvalue())["items"]
    assert code == 0
    assert (got["name"], got["est_tokens"], got["est_cost"]) == (item, 1_000, _cost(reads=2))


@pytest.mark.parametrize("name, item", KINDS)
def test_a_removed_deferred_tool_that_returns_is_charged_for_both_copies(root, service_for, name, item):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _listed(0, name), _listed(2, removed=(name,)), _listed(4, name)])
    row = _row(root, service_for)
    assert (row.tokens, row.cost) == (1_000, _cost(reads=5))  # one at 10:03, two at 10:05 and 10:07


def test_removing_one_deferred_tool_leaves_the_servers_others(root, service_for):
    other = "mcp__Gone__" + "y" * 1_689
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _listed(0, MCP, other), _listed(4, removed=(MCP,)), _compacted(6), _listed(6, other, uuid="again")])
    row = _row(root, service_for)
    assert row.cost == pytest.approx(2 * _cost(reads=2).expected + 1_000 * READ)


# --- what a compaction ends and the announcements after it start again ---

BODY = {"Gone": "i" * 2_792}  # with its "## Gone\n" head 2_800 characters: 1_000 tokens


def _instructed(minute, uuid="ml"):
    return mcp_listing_line(T.format(minute), BODY, uuid=f"{uuid}{minute}")


@pytest.mark.parametrize("line", [_instructed(0), _listed(0, MCP), _listed(0, BUILTIN)],
                         ids=["instructions", "mcp-name", "builtin-name"])
def test_a_part_missing_after_a_compaction_with_no_removal_stops_there(root, service_for, line):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[line, _compacted(4)])
    assert _row(root, service_for).cost == _cost(reads=1)


def test_a_compaction_read_by_a_later_ingest_ends_what_is_not_announced_again(root, service_for):
    path = root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[_instructed(0)])
    assert _row(root, service_for).cost == _cost(reads=3)
    with path.open("a") as fh:
        fh.write(_compacted(4) + "\n")
    assert _row(root, service_for).cost == _cost(reads=1)


@pytest.mark.parametrize("stamp", ["2026-10-29T10:03:59.800Z", "2026-10-29T10:04:00.100Z"],
                         ids=["before-the-boundary", "after-it"])
def test_an_item_announced_again_is_charged_once_per_request_and_counts_one_copy(root, service_for, stamp):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _instructed(0), _listed(0, MCP), _listed(0, BUILTIN), _compacted(4),
        mcp_listing_line(stamp, BODY, uuid="again"), deferred_tools_line(stamp, (MCP, BUILTIN), uuid="dagain")])
    report = service_for(root).startup(WEEK)
    assert {r.name: (r.tokens, r.cost) for r in report.rows} == {
        "gone": (2_000, _cost(reads=3, tokens=2_000)), BUILTIN: (1_000, _cost(reads=3))}
    assert report.main_tokens_median == 3_000


def test_a_re_announcement_stamped_before_its_boundary_counts_from_the_boundary_on(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000),
                                      req("late", "2026-10-29T10:03:59.900Z", cache_read=12_000),
                                      req("m5", T.format(5), cache_read=12_000)],
                          extra_lines=[_compacted(4), mcp_listing_line("2026-10-29T10:03:59.800Z", BODY)])
    assert _row(root, service_for).cost == pytest.approx(1_000 * READ)  # 10:05 only


def test_names_announced_again_without_a_compaction_change_nothing(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5), extra_lines=[_instructed(0), _instructed(2)])
    assert _row(root, service_for).cost == _cost(reads=2)


# --- tool definitions, recorded after the first Request that follows a boundary ---

def _tool(name="mcp__Gone__tool"):
    """A tool whose definition is 2_800 characters: 1_000 tokens."""
    bare = json.dumps({"name": name, "description": "", "input_schema": {"type": "object"}}, separators=(",", ":"))
    return {"name": name, "description": "d" * (2_800 - len(bare))}


def _snapshot(minute, *tools, uuid="ps"):
    return prompt_snapshot_line(T.format(minute), tools=list(tools), uuid=f"{uuid}{minute}")


def test_definitions_recorded_after_the_first_request_are_charged_on_it(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _snapshot(1, _tool()), _compacted(4), _snapshot(6, _tool(), uuid="after")])
    row = _row(root, service_for)
    assert (row.tokens, row.cost) == (1_000, _cost(reads=3))


@pytest.mark.parametrize("after", [(), (_tool("Other"),)], ids=["no-tools", "another-tool"])
def test_a_server_the_next_snapshot_lacks_stops_at_the_compaction(root, service_for, after):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7),
                          extra_lines=[_snapshot(1, _tool()), _compacted(4), _snapshot(5, *after, uuid="after")])
    (row,) = [r for r in service_for(root).startup(WEEK).rows if r.kind == "mcp"]
    assert row.cost == _cost(reads=1)


def test_definitions_keep_counting_while_no_later_snapshot_is_recorded(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[_snapshot(1, _tool()), _compacted(4)])
    assert _row(root, service_for).cost == _cost(reads=3)


def test_a_built_in_definition_keeps_counting_after_a_compaction(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7),
                          extra_lines=[_snapshot(1, _tool("Other")), _compacted(4), _snapshot(5, uuid="after")])
    assert _row(root, service_for).cost == _cost(reads=3)


def test_a_server_that_returns_after_a_compaction_is_charged_for_its_definitions_again(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7, 9), extra_lines=[
        _snapshot(1, _tool()), _compacted(4), _snapshot(5, uuid="gone"),
        _compacted(6), _snapshot(7, _tool(), uuid="back")])
    row = _row(root, service_for)
    assert (row.tokens, row.cost) == (1_000, _cost(reads=3))  # 10:01 written; 10:03, 10:07, 10:09 read


def test_a_tool_once_defined_in_full_is_charged_as_a_name_when_it_returns_deferred(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _snapshot(1, _tool(MCP)), _compacted(4), _listed(4, MCP), _snapshot(5, uuid="after")])
    row = _row(root, service_for)
    assert (row.tokens, row.cost) == (1_000, _cost(reads=3))


def test_skills_keep_their_figures_over_a_compaction(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        skill_listing_line(T.format(0), {"big": "d" * 2_793}), _compacted(4)])
    assert _row(root, service_for).cost == _cost(reads=3)


@pytest.mark.parametrize("where, reads", [("sub", 1), ("main", 3)])
def test_a_subagents_parts_end_at_the_subagents_own_compaction(root, service_for, where, reads):
    root.write_transcript("p", "s1", [req("main", T.format(1), input=10)],
                          extra_lines=[_compacted(4, "cm")] if where == "main" else [])
    root.write_subagent_transcript(
        "p", "s1", "a1", _reqs(1, 3, 5, 7), meta={"agentType": "Explore"},
        extra_lines=[_instructed(0)] + ([_compacted(4, "cs")] if where == "sub" else []))
    assert _row(root, service_for).cost == _cost(reads)


def test_built_in_definitions_come_from_the_streams_first_snapshot_only(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _snapshot(1, _tool("Other")), _compacted(4), _snapshot(6, _tool("Other"), _tool("New"), uuid="after")])
    assert _row(root, service_for).name == "Other"


def test_a_removed_deferred_name_does_not_end_a_built_in_definition(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _snapshot(1, _tool("Other")), _listed(2, removed=("Other",)), _compacted(4)])
    assert _row(root, service_for).cost == _cost(reads=3)


# --- a boundary that a resumed Stream replays, and a return beside a definition ---

def test_a_replayed_boundary_ends_a_removed_servers_definitions(root, service_for):
    """A resumed Session copies the boundary, uuid and all, which `compactions` keeps under one of them."""
    root.write_transcript("p", "a-first", [req("other", T.format(1), input=10)], extra_lines=[_compacted(4)])
    root.write_transcript("p", "resumed", _reqs(1, 3, 5, 7), extra_lines=[
        _snapshot(1, _tool()), mcp_listing_line(T.format(2), {}, removed=("Gone",), uuid="rm"), _compacted(4)])
    assert _row(root, service_for).cost == _cost(reads=1)


def test_a_server_without_instructions_that_returns_as_names_beside_its_definition_is_paid_twice(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _snapshot(1, _tool(MCP)), _listed(2, removed=(MCP,)), _listed(4, MCP, uuid="back"), _compacted(6)])
    row = _row(root, service_for)  # the definition on all four, the name's copy on 10:05
    assert (row.tokens, row.cost) == (1_000, _cost(reads=4))


@pytest.mark.parametrize("name, item", KINDS)
def test_a_tool_listed_both_ways_with_no_removal_counts_once(root, service_for, name, item):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _listed(0, name), _snapshot(1, _tool(name)), _listed(4, name, uuid="again")])
    row = _row(root, service_for)
    assert (row.tokens, row.cost) == (1_000, _cost(reads=3))


def test_a_removed_server_that_returns_as_names_is_paid_beside_its_old_definition(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _instructed(0), _snapshot(1, _tool(MCP)),
        mcp_listing_line(T.format(2), {}, removed=("Gone",), uuid="rm"), _listed(2, removed=(MCP,)),
        _listed(4, MCP, uuid="back"), _compacted(6)])
    row = _row(root, service_for)  # instructions and definition to 10:05, the name's copy on 10:05
    assert (row.tokens, row.cost) == (2_000, _cost(reads=5, writes=2))


@pytest.mark.parametrize("name, item", KINDS)
@pytest.mark.parametrize("returns, compacted, reads", [(True, 6, 4), (False, 4, 3)],
                         ids=["back-before-it", "back-after-it"])
def test_only_a_return_before_the_compaction_is_a_second_copy(root, service_for, name, item, returns, compacted, reads):
    back = [_listed(4, name, uuid="back")] if returns else []
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[
        _snapshot(1, _tool(name)), _listed(2, removed=(name,)), *back, _compacted(compacted),
        _listed(compacted, name, uuid="again")])
    row = _row(root, service_for)  # the definition on all four, and the return's copy on 10:05
    assert (row.tokens, row.cost) == (1_000, _cost(reads))
