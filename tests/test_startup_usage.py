"""Seam: the query service's Startup report and `claude-cost startup`, usage columns (#201, #206):
sessions that loaded an item, sessions that used it, and its uses in the Period."""
import io
import json
import sqlite3
from datetime import date

import pytest

from claude_cost import cli, ingest, store
from claude_cost.query import Period, QueryService
from conftest import NOW
from helpers import (ingested_main, agent_listing_line, instructions_line, mcp_listing_line, prompt_snapshot_line,
                     reminder_line, skill_body_line, skill_listing_line, slash_command_line, req)

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
BASH = {"name": "Bash", "description": "run"}
def _snap(tools=(BASH,)):
    return [prompt_snapshot_line(T.format(0), system=("x" * 280,)),
            prompt_snapshot_line(T.format(1), system=("x" * 280,), tools=list(tools), uuid="full")]


SNAP = _snap()


def _rows(svc, period=WEEK):
    return {(r.kind, r.name): r for r in svc.startup(period).rows}


def _use(row):
    return row.loaded, row.used, row.uses


def _session(root, sid, reqs=None, extra=(), tools=(BASH,)):
    reqs = reqs or [req("m1-" + sid, T.format(1), write_5m=12_000)]
    root.write_transcript("p", sid, reqs, extra_lines=[*_snap(tools), *extra])


def test_every_call_of_a_built_in_tool_counts_even_several_in_one_request(root, service_for):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, tool_calls=(("Bash", {}), ("Bash", {}))),
                          req("m2", T.format(2), cache_read=12_000, tool_calls=(("Bash", {}),))])
    assert _use(_rows(service_for(root))[("tool", "Bash")]) == (1, 1, 3)


def test_a_call_repeated_across_streamed_lines_or_copied_transcripts_counts_once(root, service_for):
    calls = (("Bash", {}),)
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, lines=3, tool_calls=calls)])
    # a Fork copies the parent's Request, tool call included
    root.write_transcript("p", "s2", [req("m1", T.format(1), write_5m=12_000, lines=3, tool_calls=calls,
                                          session_id="s1", forked_from="s1")], extra_lines=SNAP)
    assert _use(_rows(service_for(root))[("tool", "Bash")])[2] == 1


def test_sessions_that_loaded_an_item_are_counted_beside_those_that_used_it(root, service_for):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, tool_calls=(("Bash", {}),))])
    _session(root, "s2")
    _session(root, "s3")
    assert _use(_rows(service_for(root))[("tool", "Bash")]) == (3, 1, 1)


def test_an_unused_item_has_zero_uses_not_none(root, service_for):
    _session(root, "s1")
    assert _use(_rows(service_for(root))[("tool", "Bash")]) == (1, 0, 0)


def test_uses_in_a_subagent_count_toward_its_session(root, service_for):
    _session(root, "s1")
    root.write_subagent_transcript(
        "p", "s1", "a1", [req("sm1", T.format(2), write_5m=12_000, tool_calls=(("Bash", {}),))],
        meta={"agentType": "Explore"}, extra_lines=SNAP)
    row = _rows(service_for(root))[("tool", "Bash")]
    assert (row.used, row.uses) == (1, 1)
    assert row.loaded == 1  # the main Stream and its Subagent are one session


def test_a_skill_counts_a_skill_tool_call_and_a_typed_command_and_matches_without_its_prefix(root, service_for):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, skills=("ship",)),
                          req("m2", T.format(4), cache_read=12_000)],
             extra=[skill_listing_line(T.format(0), {"plugin:ship": "s", "review": "r"}),
                    slash_command_line("c1", T.format(2), "/review"), skill_body_line("b1", T.format(3), "c1"),
                    slash_command_line("c2", T.format(2), "/ship"), skill_body_line("b2", T.format(3), "c2")])
    rows = _rows(service_for(root))
    assert _use(rows[("skill", "plugin:ship")]) == (1, 1, 2)  # the tool call and the typed command
    assert _use(rows[("skill", "review")]) == (1, 1, 1)


def test_a_request_that_only_ran_under_a_skill_marks_it_used_but_adds_no_use(root, service_for):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, attribution_skill="plugin:ship")],
             extra=[skill_listing_line(T.format(0), {"plugin:ship": "s"})])
    assert _use(_rows(service_for(root))[("skill", "plugin:ship")]) == (1, 1, 0)


def test_the_skill_tool_itself_counts_skill_tool_calls(root, service_for):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, skills=("ship",))],
             tools=({"name": "Skill", "description": "d"},))
    assert _rows(service_for(root))[("tool", "Skill")].uses == 1


def test_an_agent_is_used_by_each_subagent_of_its_type_started_in_the_period(root, service_for):
    _session(root, "s1", extra=[agent_listing_line(T.format(0), {"Explore": "e", "Plan": "p"})])
    for n in (1, 2):
        root.write_subagent_transcript("p", "s1", f"a{n}", [req(f"sm{n}", T.format(2), write_5m=500)],
                                       meta={"agentType": "Explore"})
    rows = _rows(service_for(root))
    assert _use(rows[("agent", "Explore")]) == (1, 1, 2)
    assert _use(rows[("agent", "Plan")]) == (1, 0, 0)


def test_an_mcp_server_is_used_by_a_call_to_any_of_its_tools(root, service_for):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000,
                              tool_calls=(("mcp__gh__issues", {}), ("mcp__gh__prs", {}), ("mcp__other__x", {})))],
             extra=[mcp_listing_line(T.format(0), {"gh": "i"}, uuid="a"), mcp_listing_line(T.format(0), {"other": "i"})])
    rows = _rows(service_for(root))
    assert _use(rows[("mcp", "gh")]) == (1, 1, 2)
    assert _use(rows[("mcp", "other")]) == (1, 1, 1)


def test_what_cannot_be_seen_has_no_usage_not_zero(root, service_for):
    _session(root, "s1", extra=[instructions_line(T.format(0), {"/a/CLAUDE.md": "c" * 100}),
                                reminder_line(T.format(0), "date", "today")])
    rows = _rows(service_for(root))
    for key in (("system", "system prompt"), ("reminders", "reminders"), ("instructions", "/a/CLAUDE.md")):
        assert rows[key].loaded == 1
        assert (rows[key].used, rows[key].uses) == (None, None)


def test_uses_are_bounded_by_the_periods_own_start_and_end(root, service_for):
    old = "2026-10-20T10:00:00Z"
    _session(root, "s1", [req("m0", old, write_5m=12_000, tool_calls=(("Bash", {}),)),
                          req("m1", T.format(1), write_5m=12_000, tool_calls=(("Bash", {}),))])
    svc = service_for(root)
    assert _rows(svc)[("tool", "Bash")].uses == 1
    assert _rows(svc, Period(date(2026, 10, 19), date(2026, 10, 21)))[("tool", "Bash")].uses == 1
    assert _rows(svc, Period(date(2026, 10, 22), date(2026, 10, 28))) == {}


# ---- the CLI ----
def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    return ingested_main(argv, env=env, now=NOW, out=out, err=err), out.getvalue(), err.getvalue()


@pytest.fixture
def env(root, configure):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, tool_calls=(("Bash", {}), ("Bash", {})))])
    _session(root, "s2")
    return configure(root)


def test_text_shows_loaded_used_and_uses_with_a_dash_where_usage_is_unseen(env):
    code, out, _ = run(["startup", "list"], env)
    lines = out.splitlines()
    assert code == 0
    assert lines[0].split() == ["kind", "name", "tokens", "cost", "main", "cost", "subagent", "cost", "sessions", "loaded", "sessions", "used",
                                "uses", "last", "loaded"]
    figures = {l.split()[1]: l.split()[-4:-1] for l in lines[1:]}  # loaded, used, uses
    assert figures["Bash"] == ["2", "1", "2"]
    assert figures["system"] == ["2", "—", "—"]


def test_json_has_plain_numbers_and_null_for_unseen_usage(env):
    code, out, _ = run(["startup", "list", "--json"], env)
    items = {i["name"]: i for i in json.loads(out)["items"]}
    assert (items["Bash"]["loaded"], items["Bash"]["used"], items["Bash"]["uses"]) == (2, 1, 2)
    assert items["system prompt"]["loaded"] == 2
    assert items["system prompt"]["used"] is None and items["system prompt"]["uses"] is None


def test_an_existing_store_migrates_and_rebuilds_once_by_itself(root, tmp_path):
    _session(root, "s1", [req("m1", T.format(1), write_5m=12_000, tool_calls=(("Bash", {}),))])
    db = tmp_path / "old.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)  # the version-10 shape: built-in calls were not stored
    raw.executescript("DELETE FROM tool_uses WHERE kind = 'tool'; DELETE FROM meta WHERE key = 'tool_calls';"
                      "PRAGMA user_version = 10;")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # migrates
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION == 19
    ingest.ingest(conn, [root.path])  # re-reads every transcript, by itself
    assert _rows(QueryService(conn, "UTC"))[("tool", "Bash")].uses == 1
