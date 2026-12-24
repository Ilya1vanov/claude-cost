"""Seam: `claude-cost startup list --by plugin` and the query service: one row per Plugin with
everything it loads (#269)."""
import io
import json
from datetime import date

import pytest

from claude_cost.query import Period
from conftest import NOW
from helpers import (agent_listing_line, ingested_main, mcp_listing_line, prompt_snapshot_line, req,
                     skill_listing_line, tool_use_line)

LOADED = "2026-10-29T09:00:00Z"
SERVER = "plugin:my-plugin:srv"  # stored as plugin_my_plugin_srv


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def _session(root, sid, skills=(), agents=(), servers=(), calls=(), system=("s" * 2_000,), agent=None):
    """A Session whose start loads these items and whose one Request makes `calls` ((tool, input))."""
    lines = [prompt_snapshot_line(LOADED, system=system)]
    if skills:
        lines.append(skill_listing_line(LOADED, {n: "d" * 900 for n in skills}))
    if agents:
        lines.append(agent_listing_line(LOADED, {n: "d" * 900 for n in agents}))
    if servers:
        lines.append(mcp_listing_line(LOADED, {n: "i" * 900 for n in servers}))
    reqs = [req(f"m-{sid}-{agent}", "2026-10-29T10:00:00Z", write_5m=30_000, tool_calls=tuple(calls))]
    if agent:
        return root.write_subagent_transcript("p", sid, agent, reqs, extra_lines=lines)
    return root.write_transcript("p", sid, reqs, extra_lines=lines)


def _doc(env, *argv):
    code, out, err = run(["startup", "list", "--by", "plugin", "--json", *argv], env)
    assert code == 0, err
    return json.loads(out)


def _plugins(env, *argv):
    return {p["plugin"]: p for p in _doc(env, *argv)["plugins"]}


def test_a_dashed_plugins_server_counts_with_its_skills_and_agents(root, configure):
    _session(root, "s1", skills=("my-plugin:review",), agents=("my-plugin:helper",), servers=(SERVER,))
    rows = _plugins(configure(root))
    assert list(rows) == ["my-plugin"] and rows["my-plugin"]["items"] == 3


def test_the_columns_in_text_and_json(root, configure):
    _session(root, "s1", skills=("my-plugin:review",), calls=[("Skill", {"skill": "my-plugin:review"})])
    env = configure(root)
    code, out, err = run(["startup", "list", "--by", "plugin"], env)
    assert code == 0, err
    header, row = out.splitlines()
    assert header.split() == ["plugin", "items", "tokens", "cost", "main", "cost", "subagent", "cost", "sessions", "loaded", "sessions", "used", "uses",
                              "last", "loaded"]
    cells = row.split()
    assert (cells[:2], cells[-4:]) == (["my-plugin", "1"], ["1", "1", "1", "2026-10-29"])
    assert set(_plugins(env)["my-plugin"]) == {
        "plugin", "items", "est_tokens", "est_cost", "est_main_cost", "est_subagent_cost", "loaded", "used",
        "sessions_loaded", "sessions_used", "uses", "last_loaded"}


def test_tokens_are_the_median_of_each_starts_sum_and_sessions_count_once(root, configure):
    # three starts load one, the other, and both: the items' medians are each one item's size
    calls = [("Skill", {"skill": "p:a"}), ("Skill", {"skill": "p:b"})]
    _session(root, "one", skills=("p:a",))
    _session(root, "other", skills=("p:b",))
    _session(root, "both", skills=("p:a", "p:b"), calls=calls)
    _session(root, "both2", skills=("p:a", "p:b"))
    env = configure(root)
    code, out, _ = run(["startup", "list", "--json", "--kind", "skill"], env)
    sizes = {r["name"]: r["est_tokens"] for r in json.loads(out)["items"]}
    row = _plugins(env)["p"]
    # sums per start: x, x, 2x, 2x, so their median is 1.5x; the sum of the items' medians would be 2x
    assert sizes["p:a"] == sizes["p:b"]
    assert row["est_tokens"] == round(1.5 * sizes["p:a"])
    assert (row["items"], row["loaded"], row["used"], row["uses"]) == (2, 4, 1, 2)


def test_a_subagent_counts_toward_its_sessions_one(root, configure):
    _session(root, "s1", skills=("p:a",))
    _session(root, "s1", skills=("p:b",), agent="a1")
    row = _plugins(configure(root))["p"]
    assert row["loaded"] == 1 and row["est_subagent_cost"] > 0 and row["est_main_cost"] > 0


@pytest.mark.parametrize("argv", [(), ("--kind", "mcp"), ("--session", "server-only")],
                         ids=["plain", "kind", "session"])
def test_the_longest_known_plugin_takes_a_server_whatever_the_filters(root, configure, argv):
    _session(root, "skills-only", skills=("my:a", "my-plugin:b"))
    _session(root, "server-only", servers=(SERVER,))
    rows = _plugins(configure(root), *argv)
    assert rows["my-plugin"]["items"] >= 1 and "plugin_my_plugin_srv" not in rows
    if argv:
        assert list(rows) == ["my-plugin"] and rows["my-plugin"]["items"] == 1


def test_what_is_no_plugins_and_an_unknown_plugins_server(root, configure):
    _session(root, "s1", skills=("dir/sub:lint", "tidy", "p:a"), servers=("plugin:ghost:srv", "gh"))
    rows = _plugins(configure(root), "--include-none")
    assert set(rows) == {"p", "plugin_ghost_srv", "(none)"}
    assert rows["(none)"]["items"] == 4  # system prompt, the two skills and the plain server
    assert rows["(none)"]["used"] == 0 and rows["plugin_ghost_srv"]["uses"] == 0


@pytest.mark.parametrize("kinds", [(), ("--kind", "skill,system")], ids=["all", "kinds"])
def test_with_include_none_the_costs_add_up_to_those_of_all_items(root, configure, kinds):
    _session(root, "s1", skills=("p:a", "tidy"), agents=("p:helper",), servers=("gh",))
    env = configure(root)
    items = json.loads(run(["startup", "list", "--json", *kinds], env)[1])
    doc = _doc(env, "--include-none", *kinds)
    assert sum(p["est_cost"] for p in doc["plugins"]) == pytest.approx(items["totals"]["est_cost"])
    assert sum(p["items"] for p in doc["plugins"]) == items["items_total"]
    assert doc["totals"] == pytest.approx(items["totals"])
    # without it the totals stay those of every item
    assert _doc(env, *kinds)["totals"] == doc["totals"]


def test_the_none_row_is_left_out_and_named_on_stderr(root, configure):
    _session(root, "s1", skills=("p:a",), system=("s" * 40_000,))
    env = configure(root)
    code, out, err = run(["startup", "list", "--by", "plugin", "--top", "1", "--json"], env)
    doc = json.loads(out)
    assert [p["plugin"] for p in doc["plugins"]] == ["p"] and doc["plugins_total"] == 1
    assert "Not shown: (none) ~$" in err and ", 1 item\n" in err
    assert "hooks add at the start is not counted" in err and "showing" not in err


def test_when_every_row_is_hidden_stderr_says_that(root, configure):
    _session(root, "s1")
    code, out, err = run(["startup", "list", "--by", "plugin"], configure(root))
    assert code == 0 and out == ""
    assert "every row is (none)" in err and "no startup items" not in err


def test_sort_and_top(root, configure):
    _session(root, "s1", skills=("b:one", "b:two", "a:one"))
    env = configure(root)
    names = lambda *argv: [p["plugin"] for p in _doc(env, *argv)["plugins"]]
    assert names() == ["b", "a"]
    assert names("--sort", "plugin") == ["a", "b"]
    assert names("--sort", "items:asc", "--top", "1") == ["a"]
    assert names("--sort", "last_loaded", "--sort", "used", "--sort", "uses") == ["b", "a"]


def test_a_second_read_gives_the_same_rows(root, service_for):
    _session(root, "s1", skills=("p:a",))
    svc = service_for(root)
    week = Period(date(2026, 10, 1), date(2026, 10, 31))
    first = svc.startup(week, by="plugin")
    assert svc.startup(week, by="plugin") == first and [r.plugin for r in first.rows] == [None, "p"]
    assert [r.name for r in svc.startup(week).rows] != []


@pytest.mark.parametrize("argv, message", [
    (["--by", "model"], "claude-cost startup show <item> --by model"),
    (["--include-none"], "add --by plugin"),
    (["--by", "plugin", "--sort", "name"], "plugin, items, tokens"),
], ids=["by", "include-none", "sort"])
def test_usage_errors(root, configure, capsys, argv, message):
    _session(root, "s1")
    env = configure(root)
    try:
        code, out, err = run(["startup", "list", *argv], env)
    except SystemExit as e:  # argparse reports its own errors on the real stderr
        code, (out, err) = e.code, capsys.readouterr()
    assert code == 2 and out == "" and message in err


def test_help_says_hook_text_is_left_out(root, configure, capsys):
    with pytest.raises(SystemExit):
        run(["startup", "list", "--help"], configure(root))
    text = " ".join(capsys.readouterr().out.split())
    assert "hooks add at the start is not counted" in text
    assert "costs add up to less than those of all items" in text


@pytest.mark.parametrize("extra", [(), ("a:z",)], ids=["alone", "beside a shorter name"])
def test_a_server_that_two_plugins_names_fit_alike_keeps_its_whole_name(root, configure, extra):
    # `a-b` and `a_b` are both stored as a_b in a server's name, so neither can be told to own it
    _session(root, "s1", skills=("a-b:x", "a_b:y", *extra), servers=("plugin:a_b:t",))
    rows = _plugins(configure(root))
    assert set(rows) == {"a-b", "a_b", "plugin_a_b_t", *(name.split(":")[0] for name in extra)}
    assert all(row["items"] == 1 for row in rows.values())


def test_the_longest_plugin_name_that_fits_still_wins_beside_a_tie(root, configure):
    _session(root, "s1", skills=("a-b:x", "a_b:y", "a-b-c:z"), servers=("plugin:a-b-c:t",))
    assert _plugins(configure(root))["a-b-c"]["items"] == 2


def test_a_call_that_fits_two_skills_of_a_row_counts_once(root, configure):
    _session(root, "s1", skills=("review", "apps/web:review"), calls=[("Skill", {"skill": "review"})])
    row = _plugins(configure(root), "--include-none", "--kind", "skill")["(none)"]
    assert (row["items"], row["used"], row["uses"]) == (2, 1, 1)
