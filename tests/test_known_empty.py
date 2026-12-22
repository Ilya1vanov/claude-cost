"""`show` tells a known item with nothing under the filters from an unknown one (#261).
NOW is 2026-10-30; 1M output tokens = $20."""
import io
import json

import pytest

from conftest import NOW
from helpers import (DataRoot, ingested_main, mcp_listing_line, req, skill_listing_line, tool_use_line)
from test_findings import _cold_session

M = 1_000_000


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def data(root):
    """`old` (September) loaded the MCP server `gh`, and a skill and an MCP server both named `dup`;
    it used the skill `gone`, the agent `scout` and the MCP server `gh`. `new` is in the default
    Period with the skill `alpha` alone."""
    root.write_transcript(
        "-w-shop", "old",
        [req("o1", "2026-09-01T08:30:00Z", output=M, write_1h=1000, attribution_skill="gone")],
        extra_lines=[skill_listing_line("2026-09-01T08:00:00Z", {"gone": "d" * 200, "dup": "d" * 200}),
                     mcp_listing_line("2026-09-01T08:00:00Z", {"gh": "d" * 300, "dup": "d" * 300}),
                     tool_use_line("2026-09-01T08:31:00Z", "t1", "mcp__gh__a")])
    root.write_subagent_transcript("-w-shop", "old", "a1", [req("o2", "2026-09-01T09:00:00Z", output=M)],
                                   meta={"agentType": "scout"})
    root.write_transcript("-w-shop", "new", [req("n1", "2026-10-29T10:00:00Z", output=M, write_1h=1000)],
                          extra_lines=[skill_listing_line("2026-10-29T09:00:00Z", {"alpha": "d" * 200})])
    return root


@pytest.fixture
def shop(data, configure):
    return configure(data)


# the Period misses the item; the Session did not load it; the Session is idle in the Period
MISSES = ([], ["--session", "new"], ["--session", "old"])


@pytest.mark.parametrize("filters", MISSES)
def test_a_known_startup_item_with_nothing_is_empty_and_says_when_it_was_loaded(shop, filters):
    code, out, err = run(["startup", "show", "mcp/gh", *filters], shop)
    assert (code, out) == (0, "")
    note = next(line for line in err.splitlines() if "mcp/gh not loaded in 2026-10-24 to 2026-10-30" in line)
    assert note.endswith("last loaded 2026-09-01 08:30")
    assert ("Session filters" in note) == bool(filters)
    code, out, _ = run(["startup", "show", "mcp/gh", *filters, "--json"], shop)
    item = json.loads(out)
    assert code == 0
    assert (item["kind"], item["name"], item["last_loaded"]) == ("mcp", "gh", "2026-09-01")
    assert (item["est_cost"], item["est_tokens"], item["loaded"], item["tools"], item["instructions"]) \
        == (0, 0, 0, [], None)
    code, out, _ = run(["startup", "show", "gh", *filters, "--by", "project", "--json"], shop)
    assert (code, json.loads(out)) == (0, [])
    code, out, err = run(["startup", "show", "gh", *filters, "--by", "project"], shop)
    assert (code, out) == (0, "") and "no spend" not in err


@pytest.mark.parametrize("filters", MISSES)
@pytest.mark.parametrize("item,last", [("skill/gone", "08:30"), ("agent/scout", "09:00"), ("mcp/gh", "08:31")])
def test_a_known_extension_with_nothing_is_empty_and_says_when_it_was_used(shop, item, last, filters):
    code, out, err = run(["extensions", "show", item, *filters], shop)
    assert (code, out) == (0, "")
    assert f"claude-cost: {item} not used in 2026-10-24 to 2026-10-30" in err
    assert f"last used 2026-09-01 {last}" in err
    code, out, _ = run(["extensions", "show", item, *filters, "--json"], shop)
    got = json.loads(out)
    assert code == 0 and f"{got['kind']}/{got['name']}" == item
    assert [got[k] for k in ("cost", "requests", "share", "invocations", "avg_per_invocation")] \
        == [0, 0, 0, 0, None]
    code, out, _ = run(["extensions", "show", item, *filters, "--by", "model", "--json"], shop)
    assert (code, json.loads(out)) == (0, [])


def test_a_skills_last_use_counts_its_invocations(root, configure):
    # the Request is attributed to `p:tdd`; a later bare `tdd` call, with no Request after it, is its use too
    root.write_transcript(
        "-w-shop", "old", [req("o1", "2026-09-01T08:30:00Z", output=M, attribution_skill="p:tdd")],
        extra_lines=[tool_use_line("2026-09-02T11:15:00Z", "t1", "Skill", {"skill": "tdd"})])
    code, out, err = run(["extensions", "show", "p:tdd"], configure(root))
    assert (code, out) == (0, "")
    assert "claude-cost: skill/p:tdd not used in 2026-10-24 to 2026-10-30; last used 2026-09-02 11:15" in err


@pytest.mark.parametrize("filters", MISSES)
@pytest.mark.parametrize("noun", ("startup", "extensions"))
def test_an_unknown_item_still_exits_1(shop, noun, filters):
    code, out, err = run([noun, "show", "gonne", *filters], shop)
    assert (code, out) == (1, "")
    assert "no item named 'gonne'" in err and "gone" in err.split("similar:")[1]


@pytest.mark.parametrize("filters", MISSES)
def test_a_name_of_several_kinds_is_refused_with_the_choices(shop, filters):
    code, out, err = run(["startup", "show", "dup", *filters], shop)
    assert (code, out) == (2, "")
    assert "mcp/dup" in err and "skill/dup" in err


def test_a_known_item_outside_the_selected_data_roots_is_unknown(data, configure, tmp_path):
    other = DataRoot(tmp_path / "work")
    other.write_transcript("-w-lab", "lab", [req("l1", "2026-10-30T05:00:00Z", output=M)])
    env = configure(data, other)
    code, _, err = run(["startup", "show", "mcp/gh", "--root", "work"], env)
    assert code == 1 and "no item named 'mcp/gh'" in err
    assert run(["startup", "show", "mcp/gh", "--root", "claude"], env)[0] == 0


def test_a_known_finding_the_period_leaves_empty(root, configure):
    _cold_session(root)  # cold-resume on 2026-10-30
    env = configure(root)
    period = ["--since", "2026-10-01", "--until", "2026-10-15"]
    code, out, err = run(["drains", "show", "cold-resume", *period], env)
    assert (code, out) == (0, "")
    assert "claude-cost: cold-resume has no Requests in 2026-10-01 to 2026-10-15; last active 2026-10-30" in err
    code, out, _ = run(["drains", "show", "cold-resume", *period, "--json"], env)
    got = json.loads(out)
    assert code == 0 and got["id"] == "cold-resume"
    assert [got[k] for k in ("attributed", "requests", "sessions")] == [0, 0, 0]
    code, out, _ = run(["drains", "show", "cold-resume", *period, "--by", "model", "--json"], env)
    assert (code, json.loads(out)) == (0, [])
    assert run(["drains", "show", "cold-resum", *period], env)[0] == 1
    code, out, err = run(["drains", "show", "cold-resume", "--until", "2026-10-15"], env)
    assert (code, out) == (0, "") and "has no Requests up to 2026-10-15; last active" in err


def test_a_finding_that_never_covered_anything_still_prints(root, configure):
    _cold_session(root)
    code, out, err = run(["drains", "show", "fable-usage", "--period", "week"], configure(root))
    assert code == 0 and "id: fable-usage" in out and "has no Requests" not in err


@pytest.fixture
def later_kinds(data, configure):
    """`new`, in the Period, loads `gh` as a skill (a second kind: `old` has the MCP server) and uses it."""
    data.write_transcript(
        "-w-shop", "new", [req("n1", "2026-10-29T10:00:00Z", output=M, write_1h=1000, attribution_skill="gh")],
        extra_lines=[skill_listing_line("2026-10-29T09:00:00Z", {"gh": "d" * 200})])
    return configure(data)


@pytest.mark.parametrize("filters", ([], ["--session", "new"]))
@pytest.mark.parametrize("noun", ("startup", "extensions"))
def test_a_bare_name_is_looked_up_in_the_whole_store(later_kinds, noun, filters):
    code, out, err = run([noun, "show", "gh", *filters], later_kinds)
    assert (code, out) == (2, "")
    assert "mcp/gh" in err and "skill/gh" in err
    code, out, err = run([noun, "show", "skill/gh", *filters, "--json"], later_kinds)
    assert code == 0 and json.loads(out)["kind"] == "skill", err


@pytest.mark.parametrize("noun", ("startup", "extensions"))
def test_a_second_kind_in_an_unselected_data_root_does_not_make_a_name_ambiguous(data, configure, tmp_path, noun):
    other = DataRoot(tmp_path / "work")
    other.write_transcript(
        "-w-lab", "lab", [req("l1", "2026-10-30T05:00:00Z", output=M, write_1h=1000, attribution_skill="gh")],
        extra_lines=[skill_listing_line("2026-10-30T04:00:00Z", {"gh": "d" * 200})])
    env = configure(data, other)
    code, out, err = run([noun, "show", "gh", "--root", "work", "--json"], env)
    assert code == 0 and json.loads(out)["kind"] == "skill", err
    assert json.loads(out)["requests" if noun == "extensions" else "loaded"] == 1
