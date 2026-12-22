"""`extensions show` and `startup show` (#220): one item, found by the shared name resolver."""
import io
import json

import pytest

from claude_cost import cli, nouns
from conftest import NOW
from helpers import (ingested_main, agent_listing_line, instructions_line, mcp_listing_line, prompt_snapshot_line,
                     req, skill_listing_line)

T = "2026-10-29T10:0{}:00Z"
M = 1_000_000


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env(root, configure):
    root.write_transcript("p", "s1", [
        req("m1", T.format(1), output=M, skills=("review",), attribution_skill="review", write_5m=12_000),
        req("m2", T.format(2), output=M, skills=("list",), attribution_skill="list"),
        req("m3", T.format(3), output=M, skills=("plug:fix",), attribution_skill="plug:fix")],
        extra_lines=[
            prompt_snapshot_line(T.format(0), system=("x" * 4_000,),
                                 tools=[{"name": "mcp__gh__a", "description": "d" * 300, "server": "gh"}],
                                 uuid="full"),
            mcp_listing_line(T.format(0), {"gh": "i" * 100}),
            skill_listing_line(T.format(0), {"review": "r", "list": "l", "plug:fix": "f"}),
            agent_listing_line(T.format(0), {"review": "r"}),
            instructions_line(T.format(0), {"/repo/CLAUDE.md": "x" * 280})])
    root.write_subagent_transcript("p", "s1", "a1", [req("m4", T.format(4), output=M)],
                                   meta={"agentType": "review"})
    return configure(root)


def fields(out):
    return dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)


# --- extensions show ---

def test_extensions_show_prints_a_field_block_for_a_qualified_name(env):
    code, out, err = run(["extensions", "show", "agent/review"], env)
    assert code == 0
    assert fields(out)["kind"] == "agent" and fields(out)["name"] == "review"
    assert {"cost", "requests", "share", "invocations", "avg/invocation"} <= set(fields(out))
    assert "Period: 2026-10-24 to 2026-10-30 (last7)" in err.splitlines()
    assert "Data roots: claude" in err.splitlines()


def test_extensions_show_json_is_one_object_with_a_list_rows_fields(env):
    code, out, _ = run(["extensions", "show", "skill/review", "--json"], env)
    _, listing, _ = run(["extensions", "list", "--json"], env)
    row = next(r for r in json.loads(listing) if (r["kind"], r["name"]) == ("skill", "review"))
    assert code == 0 and json.loads(out) == row


def test_a_bare_name_is_exact_and_case_sensitive(env):
    assert run(["extensions", "show", "plug:fix"], env)[0] == 0
    code, out, err = run(["extensions", "show", "Plug:fix"], env)
    assert (code, out) == (1, "") and "plug:fix" in err


def test_a_bare_name_in_more_than_one_kind_exits_2_and_lists_the_qualified_names(env):
    code, out, err = run(["extensions", "show", "review"], env)
    assert (code, out) == (2, "")
    assert "skill/review" in err and "agent/review" in err


def test_an_item_named_list_is_reached_with_its_kind(env):
    code, out, _ = run(["extensions", "show", "skill/list"], env)
    assert code == 0 and fields(out)["name"] == "list"


def test_no_match_exits_1_and_lists_similar_names(env):
    code, out, err = run(["extensions", "show", "reviw"], env)
    assert (code, out) == (1, "")
    assert "skill/review" in err


def test_period_and_root_apply_to_show(env):
    code, _, err = run(["extensions", "show", "skill/review", "--period", "month", "--root", "claude"], env)
    assert code == 0 and "Period: 2026-10-01 to 2026-10-30 (month)" in err.splitlines()


def test_options_before_the_name_still_apply(env):
    code, _, err = run(["extensions", "--period", "month", "show", "skill/review"], env)
    assert code == 0 and "(month)" in err


# --- startup show ---

def test_startup_show_prints_a_field_block(env):
    code, out, err = run(["startup", "show", "system prompt"], env)
    assert code == 0 and fields(out)["kind"] == "system"
    assert fields(out)["tokens"].startswith("~") and fields(out)["cost"].startswith("~$")
    assert "Period: 2026-10-24 to 2026-10-30 (last7)" in err.splitlines()


def test_an_instruction_file_works_bare_and_qualified(env):
    for name in ("/repo/CLAUDE.md", "instructions//repo/CLAUDE.md"):
        code, out, _ = run(["startup", "show", name], env)
        assert code == 0 and fields(out)["name"] == "/repo/CLAUDE.md"


def test_startup_names_shared_by_two_kinds_exit_2(env):
    code, _, err = run(["startup", "show", "review"], env)
    assert code == 2 and "skill/review" in err and "agent/review" in err
    assert run(["startup", "show", "skill/review"], env)[0] == 0


def test_an_mcp_server_shows_its_parts_after_the_block(env):
    code, out, _ = run(["startup", "show", "mcp/gh"], env)
    lines = out.splitlines()
    assert code == 0
    header = next(i for i, l in enumerate(lines) if l.split()[:3] == ["part", "tokens", "cost"])
    assert [l.split()[0] for l in lines[header + 1:]] == ["instructions", "a"]
    assert fields("\n".join(lines[:header]))["kind"] == "mcp"


def test_startup_show_json_is_one_object(env):
    code, out, _ = run(["startup", "show", "mcp/gh", "--json"], env)
    _, listing, _ = run(["startup", "list", "--json", "--kind", "mcp"], env)
    assert code == 0 and json.loads(out) == json.loads(listing)["items"][0]
    assert [t["name"] for t in json.loads(out)["tools"]] == ["a"]


def test_startup_show_misses(env):
    code, out, err = run(["startup", "show", "nope"], env)
    assert (code, out) == (1, "")


# --- the resolver, on its own ---

CANDIDATES = [("skill", "review"), ("agent", "review"), ("skill", "list"), ("instructions", "/a/CLAUDE.md"),
              ("skill", "plug:fix")]
KINDS = ("skill", "agent", "instructions")


def test_resolve_cases():
    pick = lambda t: nouns.resolve(t, CANDIDATES, KINDS)
    assert pick("skill/list") == ("skill", "list")
    assert pick("/a/CLAUDE.md") == ("instructions", "/a/CLAUDE.md")
    assert pick("instructions//a/CLAUDE.md") == ("instructions", "/a/CLAUDE.md")
    assert pick("plug:fix") == ("skill", "plug:fix")
    assert pick("review").exit_code == 2 and pick("nope").exit_code == 1


def test_resolve_without_kinds_matches_bare_ids():
    assert nouns.resolve("cold-resume", [("", "cold-resume"), ("", "x/y")], ()) == ("", "cold-resume")
    assert nouns.resolve("x/y", [("", "x/y")], ()) == ("", "x/y")


# --- extensions show --by (#227) ---

BY = ["root", "project", "date", "model", "subagent", "branch", "surface", "component"]


def breakdown(out, by):
    lines = out.splitlines()
    assert lines[0].split()[0] == by
    return lines


@pytest.mark.parametrize("by", BY)
def test_by_prints_one_row_per_value_with_cost_requests_and_share(env, by):
    none = ["--include-none"] if by == "branch" else []  # no Request records a branch
    code, out, err = run(["extensions", "show", "skill/review", "--by", by, *none], env)
    assert code == 0
    assert breakdown(out, by)[0].split() == [by, "cost", "requests", "share"]
    assert len(out.splitlines()) >= 2


def test_by_model_rows_add_up_to_the_items_cost(env):
    _, shown, _ = run(["extensions", "show", "skill/review", "--json"], env)
    code, out, _ = run(["extensions", "show", "skill/review", "--by", "model", "--json"], env)
    rows = json.loads(out)
    assert code == 0 and all(set(r) == {"model", "cost", "requests", "share"} for r in rows)
    assert sum(r["cost"] for r in rows) == pytest.approx(json.loads(shown)["cost"], abs=1e-3)
    assert sum(r["requests"] for r in rows) == json.loads(shown)["requests"]


def test_by_date_splits_per_local_day(env):
    _, out, _ = run(["extensions", "show", "agent/review", "--by", "date", "--json"], env)
    assert [r["date"] for r in json.loads(out)] == ["2026-10-29"]


def test_by_matches_the_explore_page_for_the_same_filters(env, root, service_for):
    from claude_cost import explore
    page = {r.value: (r.cost, r.requests) for r in service_for(root).explore(explore.ExploreSpec(
        "project", {"extension": ("skill:review",), "date": ("2026-10-24..2026-10-30",)})).rows}
    _, out, _ = run(["extensions", "show", "skill/review", "--by", "project", "--json"], env)
    got = {r["project"]: (r["cost"], r["requests"]) for r in json.loads(out)}
    assert got.keys() == page.keys() and got
    assert all(got[k] == (pytest.approx(page[k][0], abs=1e-4), page[k][1]) for k in got)


def test_an_unknown_by_exits_2_and_lists_the_values(env, capsys):
    with pytest.raises(SystemExit) as e:
        run(["extensions", "show", "skill/review", "--by", "weather"], env)
    captured = capsys.readouterr()
    assert e.value.code == 2 and captured.out == ""
    assert all(v in captured.err for v in BY)


def test_by_is_rejected_on_list(env, capsys):
    with pytest.raises(SystemExit) as e:
        run(["extensions", "list", "--by", "model"], env)
    captured = capsys.readouterr()
    assert e.value.code == 2 and captured.out == "" and "--by" in captured.err


def test_by_keeps_the_name_resolver_errors(env):
    code, _, err = run(["extensions", "show", "nope", "--by", "model"], env)
    assert code == 1 and "no item named 'nope'" in err


def test_by_session_lists_the_top_sessions_behind_the_item(env):
    code, out, _ = run(["extensions", "show", "skill/review", "--by", "session"], env)
    assert code == 0
    head, *rows = out.splitlines()
    assert head.split() == ["session", "name", "cost", "requests", "share"]
    assert len(rows) == 1 and rows[0].split()[0] == "s1"


def test_by_session_json_has_the_id_name_and_the_items_cost(env):
    _, shown, _ = run(["extensions", "show", "skill/review", "--json"], env)
    code, out, _ = run(["extensions", "show", "skill/review", "--by", "session", "--json"], env)
    rows = json.loads(out)
    assert code == 0 and [r["session"] for r in rows] == ["s1"] and rows[0]["name"]
    assert set(rows[0]) == {"session", "name", "cost", "requests", "share"}
    assert rows[0]["cost"] == pytest.approx(json.loads(shown)["cost"], abs=1e-3)


# --- show --since / --until (#220) ---

@pytest.mark.parametrize("noun,item", [("extensions", "skill/review"), ("startup", "system prompt")])
def test_show_takes_a_custom_period(env, noun, item):
    code, _, err = run([noun, "show", item, "--since", "2026-10-20", "--until", "2026-10-30"], env)
    assert code == 0 and "Period: 2026-10-20 to 2026-10-30 (custom)" in err.splitlines()


@pytest.mark.parametrize("noun,item", [("extensions", "skill/review"), ("startup", "system prompt")])
def test_show_period_errors_name_show(env, noun, item):
    code, out, err = run([noun, "show", item, "--period", "week", "--since", "7d"], env)
    assert code == 2 and out == "" and f"Example: claude-cost {noun} show --since" in err
    code, _, err = run([noun, "show", item, "--until", "2026-10-15"], env)
    assert code == 2 and f"claude-cost {noun} show --since" in err


# --- startup show --by (#228) ---

def startup_costs(env, *extra):
    _, out, _ = run(["startup", "show", "system prompt", "--json", *extra], env)
    return json.loads(out)["est_cost"]


@pytest.mark.parametrize("by", ["project", "date", "model", "subagent"])
def test_startup_by_slices_add_up_to_the_items_startup_cost(env, by):
    code, out, _ = run(["startup", "show", "system prompt", "--by", by, "--json"], env)
    rows = json.loads(out)
    fields = {by, "est_tokens", "cost", "requests", "share"} | ({"key"} if by == "project" else set())
    assert code == 0 and rows and all(set(r) == fields for r in rows)
    assert sum(r["cost"] for r in rows) == pytest.approx(startup_costs(env), abs=1e-3)
    assert sum(r["share"] for r in rows) == pytest.approx(1, abs=1e-3)


def test_startup_by_each_row_equals_the_items_cost_within_that_slice(env):
    _, out, _ = run(["startup", "show", "system prompt", "--by", "date", "--json"], env)
    rows = json.loads(out)
    for r in rows:
        assert r["cost"] == pytest.approx(
            startup_costs(env, "--since", r["date"], "--until", r["date"]), abs=1e-4)


def test_startup_by_prints_a_table_with_estimated_costs(env):
    code, out, _ = run(["startup", "show", "system prompt", "--by", "model"], env)
    lines = out.splitlines()
    assert code == 0 and lines[0].split() == ["model", "tokens", "cost", "requests", "share"]
    assert lines[1].split()[1].startswith("~") and lines[1].split()[2].startswith("~$")


def test_startup_by_does_not_confuse_a_startup_skill_with_an_extension(env):
    _, out, _ = run(["startup", "show", "skill/review", "--by", "model", "--json"], env)
    _, ext, _ = run(["extensions", "show", "skill/review", "--by", "model", "--json"], env)
    assert json.loads(out) != json.loads(ext)


def test_startup_unknown_by_exits_2(env, capsys):
    with pytest.raises(SystemExit) as e:
        run(["startup", "show", "system prompt", "--by", "weather"], env)
    assert e.value.code == 2 and "component" in capsys.readouterr().err


def test_startup_by_keeps_the_name_resolver_errors(env):
    code, _, err = run(["startup", "show", "nope", "--by", "model"], env)
    assert code == 1 and "no item named 'nope'" in err


# --- startup show --by session ---

def test_startup_by_session_lists_sessions_with_names_and_adds_up_to_the_items_cost(env):
    code, out, _ = run(["startup", "show", "system prompt", "--by", "session", "--json"], env)
    rows = json.loads(out)
    assert code == 0 and [r["session"] for r in rows] == ["s1"]
    assert set(rows[0]) == {"session", "name", "est_tokens", "cost", "requests", "share"}
    assert sum(r["cost"] for r in rows) == pytest.approx(startup_costs(env), abs=1e-3)
    code, table, _ = run(["startup", "show", "system prompt", "--by", "session"], env)
    head, row = table.splitlines()
    assert head.split() == ["session", "name", "tokens", "cost", "requests", "share"] and "~$" in row


def test_startup_by_session_is_capped_like_extensions(env, monkeypatch):
    from claude_cost import explore
    monkeypatch.setattr(explore, "ROW_CAP", 0)
    code, out, err = run(["startup", "show", "system prompt", "--by", "session"], env)
    assert code == 0 and out.strip().count("\n") == 0 and "showing the top 0 of 1 sessions" in err


def test_startup_help_lists_session_among_the_by_values(capsys):
    with pytest.raises(SystemExit):
        cli.main(["startup", "show", "--help"])
    assert "session" in capsys.readouterr().out.rsplit("--by DIM", 1)[1]


# --- --sort accepts a column's JSON key ---

@pytest.mark.parametrize("argv,key", [(["extensions", "list", "--sort", "avg_per_invocation"], "avg_per_invocation"),
                                      (["startup", "list", "--sort", "last_loaded"], "last_loaded"),
                                      (["startup", "list", "--sort", "main_cost"], "main_cost")])
def test_sort_takes_the_json_key_of_a_column(env, argv, key):
    code, out, err = run(argv, env)
    assert code == 0 and out
    assert any(l.startswith("Sort: ") and key.split("_")[0] in l for l in err.splitlines())


def test_sort_key_aliases_sort_like_the_header_name(env):
    assert run(["extensions", "list", "--sort", "avg_per_invocation"], env)[1] == \
        run(["extensions", "list", "--sort", "avg/invocation"], env)[1]


def test_unknown_sort_key_and_help_list_the_shell_safe_keys(env, capsys):
    _, _, err = run(["startup", "list", "--sort", "bogus"], env)
    assert "last_loaded" in err and "last loaded" not in err
    with pytest.raises(SystemExit):
        cli.main(["extensions", "list", "--help"])
    help_text = capsys.readouterr().out
    assert "avg_per_invocation" in help_text and "avg/invocation" not in help_text
