"""The `claude-cost startup` contract (#201, #203): columns, `~`, JSON shape, stdout and stderr,
exit codes. The figures themselves are tested through the query service in test_startup.py."""
import io
import json

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import (ingested_main, deferred_tools_line, instructions_line, mcp_listing_line, prompt_snapshot_line,
                     reminder_line, req)

LAST_INGEST = "Last ingest: 2026-10-30 12:00"
T = "2026-10-29T10:0{}:00Z"


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def started(root, configure):
    root.write_transcript(
        "p", "s1", [req("m1", T.format(1), write_5m=12_000), req("m2", T.format(2), cache_read=12_000)],
        extra_lines=[prompt_snapshot_line(T.format(0), system=("x" * 28_000,)),
                     deferred_tools_line(T.format(0), ("WebFetch",))])
    return configure(root)


def test_one_line_per_item_costliest_first_with_estimates_marked(started):
    code, out, err = run(["startup"], started)
    lines = out.splitlines()
    assert code == 0
    assert lines[0].split() == ["kind", "name", "tokens", "cost", "main", "subagent", "loaded", "used", "uses",
                                "last", "loaded"]
    assert lines[1].split() == ["system", "system", "prompt", "~10.0k", "~$0.05", "~$0.05", "~$0.00", "1", "—", "—", "2026-10-29"]
    assert lines[2].split()[:3] == ["tool", "WebFetch", "~5"]
    assert len(lines) == 3  # rows only: the note below the table is no row
    assert "claude-cost: unaccounted tokens ~2.0k per start\n" in err


def test_json_is_one_object_with_estimated_fields_named_as_such(started):
    code, out, _ = run(["startup", "--json"], started)
    data = json.loads(out)
    assert code == 0
    assert data["period"] == {"start": "2026-10-24", "end": "2026-10-30"}
    assert data["items_total"] == 2
    assert set(data["totals"]) == {"est_cost", "est_main_cost", "est_subagent_cost"}
    assert data["est_unaccounted_tokens"] == 1_995  # context 12_000 less 10_000 and the 5 tokens of "WebFetch"
    item = data["items"][0]
    assert item["kind"] == "system" and item["name"] == "system prompt" and "tools" not in item
    assert item["est_tokens"] == 10_000 and item["est_tokens_min"] == item["est_tokens_max"] == 10_000
    assert item["est_cost"] == pytest.approx(0.052) and item["last_loaded"] == "2026-10-29"


def test_kind_narrows_and_a_cut_list_says_so_on_stderr(root, configure):
    names = tuple(f"Tool{i:02}" for i in range(35))
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)],
                          extra_lines=[deferred_tools_line(T.format(0), names)])
    env = configure(root)
    code, out, err = run(["startup", "--kind", "tool"], env)
    assert code == 0 and len(out.splitlines()) == 31  # header and 30 rows
    assert "30 of 35" in err and "--top" in err and "--all" in err
    code, out, err = run(["startup", "list", "--all", "--json"], env)
    assert json.loads(out)["items_total"] == 35 and len(json.loads(out)["items"]) == 35 and "30 of 35" not in err \
        and LAST_INGEST in err.splitlines()
    code, out, _ = run(["startup", "--top", "2", "--json"], env)
    assert len(json.loads(out)["items"]) == 2 and json.loads(out)["items_total"] == 35


def test_top_with_all_is_a_usage_error(started, capsys):
    with pytest.raises(SystemExit) as e:
        ingested_main(["startup", "--top", "3", "--all"], env=started, now=NOW)
    assert e.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_a_wrong_kind_exits_2_lists_the_kinds_and_shows_an_example(started, capsys):
    with pytest.raises(SystemExit) as e:
        ingested_main(["startup", "--kind", "nope"], env=started, now=NOW)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "system, tool, mcp, skill, agent, instructions, reminders" in err
    assert "claude-cost startup --kind" in err


def test_an_empty_period_exits_0_with_a_note_on_stderr_only(root, configure):
    code, out, err = run(["startup"], configure(root))
    assert (code, out) == (0, "")
    assert "no startup items" in err
    code, out, err = run(["startup", "--json"], configure(root))
    assert code == 0 and json.loads(out)["items"] == [] and "no startup items" in err


def test_an_mcp_server_lists_its_tools_and_the_figures_add_up(root, configure):
    root.write_transcript(
        "p", "s1", [req("m1", T.format(1), write_5m=12_000)],
        extra_lines=[prompt_snapshot_line(T.format(1), tools=[{"name": "mcp__gh__a", "description": "d" * 300,
                                                                "server": "gh"}], uuid="full"),
                     mcp_listing_line(T.format(0), {"gh": "i" * 100})])
    code, out, _ = run(["startup", "--json", "--kind", "mcp"], configure(root))
    item = json.loads(out)["items"][0]
    assert code == 0 and (item["kind"], item["name"]) == ("mcp", "gh")
    assert [t["name"] for t in item["tools"]] == ["a"]
    assert item["est_tokens"] == item["instructions"]["est_tokens"] + sum(t["est_tokens"] for t in item["tools"])
    assert item["est_cost"] == pytest.approx(item["instructions"]["est_cost"] + sum(t["est_cost"] for t in item["tools"]))


def test_the_columns_line_up_for_the_longest_kind(root, configure):
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)], extra_lines=[
        prompt_snapshot_line(T.format(0), system=("x" * 280,)),
        instructions_line(T.format(0), {"/repo/CLAUDE.md": "x" * 280})])
    header, *rows = run(["startup"], configure(root))[1].splitlines()
    at = header.index("name")
    assert sorted(r[at:].split("  ")[0] for r in rows) == ["/repo/CLAUDE.md", "system prompt"]


# --- `startup list` on the noun runner (#218) ---

def test_list_prints_the_same_table_as_bare_startup(started):
    assert run(["startup", "list"], started)[1] == run(["startup"], started)[1]


def test_list_sorts_by_any_column_and_before_top(root, configure):
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)], extra_lines=[
        prompt_snapshot_line(T.format(0), system=("x" * 28_000,)),
        deferred_tools_line(T.format(0), ("WebFetch",))])
    env = configure(root)
    names = lambda argv: [line.split()[1] for line in run(argv, env)[1].splitlines()[1:]]
    assert names(["startup", "list", "--sort", "tokens"]) == ["system", "WebFetch"]
    assert names(["startup", "list", "--sort", "tokens", "--order", "asc"]) == ["WebFetch", "system"]
    assert names(["startup", "list", "--sort", "name"]) == ["WebFetch", "system"]
    assert names(["startup", "list", "--sort", "tokens", "--order", "asc", "--top", "1"]) == ["WebFetch"]
    assert names(["startup", "list", "--sort", "uses", "--all"])  # a dash (None) sorts last, no crash


def test_list_unknown_sort_key_exits_2_and_lists_the_valid_ones(started):
    code, out, err = run(["startup", "list", "--sort", "bogus"], started)
    assert (code, out) == (2, "")
    assert err == ("claude-cost: unknown sort key 'bogus'; choose from kind, name, tokens, cost, main, "
                   "subagent, loaded, used, uses, last_loaded\n")


def test_list_echoes_its_filters_on_stderr(started):
    _, out, err = run(["startup", "list", "--kind", "tool", "--sort", "uses"], started)
    lines = err.splitlines()
    lines = lines[lines.index("Period: 2026-10-24 to 2026-10-30 (last7)"):]
    assert lines[:7] == ["Period: 2026-10-24 to 2026-10-30 (last7)", "Session: all", "Project: all",
                         "Started since: any", "Kinds: tool", "Sort: uses desc", "Data roots: claude"]
    assert "Period:" not in out


def test_list_json_adds_its_filters_next_to_period(started):
    code, out, err = run(["startup", "list", "--json", "--kind", "tool,system", "--sort", "tokens"], started)
    data = json.loads(out)
    assert code == 0
    assert list(data)[:6] == ["period", "period_label", "kinds", "sort", "order", "data_roots"]
    assert (data["kinds"], data["sort"], data["order"]) == (["tool", "system"], "tokens", "desc")
    assert data["period_label"] == "last7" and data["data_roots"] == ["claude"]
    _, custom, _ = run(["startup", "list", "--json", "--since", "7d"], started)
    assert json.loads(custom)["period_label"] == "custom"
    assert [i["name"] for i in data["items"]] == ["system prompt", "WebFetch"]
    assert "unaccounted" not in err  # a JSON run has no table note


def test_list_keeps_the_cut_list_empty_period_and_unaccounted_notes_on_stderr(root, configure):
    code, out, err = run(["startup", "list"], configure(root))
    assert (code, out) == (0, "") and "no startup items" in err
    names = tuple(f"Tool{i:02}" for i in range(35))
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)],
                          extra_lines=[deferred_tools_line(T.format(0), names)])
    env = configure(root)
    assert run(["ingest"], env)[0] == 0  # reads don't ingest
    code, out, err = run(["startup", "list", "--kind", "tool"], env)
    assert len(out.splitlines()) == 31 and "30 of 35" in err and "unaccounted tokens" in err
    code, out, err = run(["startup", "list", "--all", "--json"], env)
    assert len(json.loads(out)["items"]) == 35 and "30 of 35" not in err


def test_bare_startup_prints_one_deprecation_note_and_the_filters(started):
    code, out, err = run(["startup"], started)
    assert code == 0 and out
    assert err.count("deprecated") == 1 and "`claude-cost startup list`" in err
    assert {"Period: 2026-10-24 to 2026-10-30 (last7)", "Kinds: all", "Data roots: claude"} <= set(err.splitlines())
    assert "Sort:" not in err
    assert "deprecated" not in run(["startup", "list"], started)[2]


def test_flags_work_before_or_after_list(started):
    assert run(["startup", "--kind", "tool", "list"], started)[1] == run(["startup", "list", "--kind", "tool"], started)[1]


# --- the parts of the reminders (#268) ---

# 280 characters are 100 tokens: the deny rules are 280 of the record's 840
DENY_HEAD = "Denied tool calls, as tool or tool(pattern):\n- "
DENIED = DENY_HEAD + "a" * (280 - len(DENY_HEAD))
RULES = "i" * 278 + "\n\n" + DENIED + "\n\n" + "b" * 278


def _reminded(root, *reminders):
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)],
                          extra_lines=[reminder_line(T.format(0), kind, text, uuid=f"r{n}")
                                       for n, (kind, text) in enumerate(reminders)])


def test_show_reminders_lists_each_type_and_the_deny_rules_apart(root, configure):
    _reminded(root, ("auto_mode_rules", RULES), ("session_context", "s" * 560))
    env = configure(root)
    code, out, _ = run(["startup", "show", "reminders", "--json"], env)
    item = json.loads(out)
    assert code == 0 and item["est_tokens"] == 500
    parts = {p["name"]: p["est_tokens"] for p in item["parts"]}
    assert parts == {"auto_mode_rules": 200, "deny_rules": 100, "session_context": 200}
    assert sum(p["est_cost"] for p in item["parts"]) == pytest.approx(item["est_cost"])
    out = run(["startup", "show", "reminders"], env)[1]
    table = [line.split() for line in out.split("\n\n")[1].splitlines()]
    assert table[0] == ["part", "tokens", "cost"]
    assert [row[:2] for row in table[1:]] == [["auto_mode_rules", "~200"], ["deny_rules", "~100"],
                                              ["session_context", "~200"]]


def test_the_parts_add_up_to_the_item_whose_tokens_are_rounded_once(root, configure):
    # 4 characters are 1.43 tokens: three of them round to 1 each, and together to 4
    _reminded(root, ("date", "d" * 4), ("model", "m" * 4), ("environment", "e" * 4))
    item = json.loads(run(["startup", "show", "reminders", "--json"], configure(root))[1])
    assert item["est_tokens"] == 4 and sum(p["est_tokens"] for p in item["parts"]) == 4


def test_show_reminders_says_when_the_parts_tokens_do_not_add_up(root, configure):
    for sid, kind in (("s1", "session_context"), ("s2", "environment")):
        root.write_transcript("p", sid, [req(f"m-{sid}", T.format(1), write_5m=12_000)],
                              extra_lines=[reminder_line(T.format(0), kind, "s" * 560)])
    env = configure(root)
    assert "their tokens do not" in run(["startup", "show", "reminders"], env)[2]
    one = ["startup", "show", "reminders", "--session", "s1"]
    assert "their tokens do not" not in run(one, env)[2]
