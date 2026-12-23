"""Seam: the query service's Startup ledger and `claude-cost startup` (#201, #203): the system
prompt and built-in tools, with tokens per start and Startup context cost for a Period."""
from datetime import date

import pytest

from claude_cost.query import Period
from helpers import compact_line, deferred_tools_line, mcp_listing_line, prompt_snapshot_line, req

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
# opus-5-5 prices per token: input 4e-6, 5m write 5e-6, read 2e-7. 28_000 characters are
# 10_000 tokens at the newer startup rate (2.8 per token).
SYSTEM = ("x" * 28_000,)
WRITE, READ = 5e-6, 2e-7


def _compacted(uuid, minute):
    """A compaction half a minute after `minute`."""
    return compact_line(uuid, T.format(minute).replace(":00Z", ":30Z"), 20_000, 5_000)


def _rows(svc, kinds=None, period=WEEK):
    return {(r.kind, r.name): r for r in svc.startup(period, kinds).rows}


def _start(root, session="s1", reqs=None, system=SYSTEM, tools=None, extra=(), agent=None):
    reqs = reqs or [req("m1", T.format(1), write_5m=12_000), req("m2", T.format(2), cache_read=12_000, input=50)]
    lines = [prompt_snapshot_line(T.format(0), system=system)]
    if tools is not None:
        lines.append(prompt_snapshot_line(T.format(1), system=system, tools=tools, uuid="full"))
    lines += extra
    if agent:
        root.write_subagent_transcript("p", session, agent, reqs, meta={"agentType": "Explore"}, extra_lines=lines)
    else:
        root.write_transcript("p", session, reqs, extra_lines=lines)


def test_the_system_prompt_is_one_row_written_once_then_read(root, service_for):
    _start(root)
    row = _rows(service_for(root))[("system", "system prompt")]
    assert row.tokens == 10_000
    assert row.cost == pytest.approx(10_000 * WRITE + 10_000 * READ)
    assert (row.main_cost, row.subagent_cost) == (pytest.approx(row.cost), 0)


def test_a_built_in_tool_is_measured_by_its_whole_definition_once(root, service_for):
    tool = {"name": "Bash", "description": "d" * 5_000}
    _start(root, tools=[tool])
    row = _rows(service_for(root))[("tool", "Bash")]
    # {"name":"Bash","description":"d...","input_schema":{"type":"object"}}
    chars = len('{"name":"Bash","description":"","input_schema":{"type":"object"}}') + 5_000
    assert row.tokens == round(chars / 2.8)


def test_a_deferred_tool_counts_its_name_only_even_when_tool_search_later_surfaced_it(root, service_for):
    _start(root, extra=[deferred_tools_line(T.format(0), ("WebFetch", "Loaded"), surfaced=("Loaded",))])
    rows = _rows(service_for(root))
    assert rows[("tool", "WebFetch")].tokens == round(len("WebFetch") / 1.7)
    assert rows[("tool", "Loaded")].tokens == round(len("Loaded") / 1.7)


def test_the_tool_snapshot_written_after_the_first_reply_applies_from_the_start(root, service_for):
    _start(root, tools=[{"name": "Bash", "description": "d"}])
    row = _rows(service_for(root))[("tool", "Bash")]
    # carried by m1 (written) as well as m2 (read), though the snapshot is stamped after m1
    assert row.cost > 0
    first = 12_000 * WRITE  # m1's whole write pays for the front of the prompt
    assert row.cost >= row.tokens * READ and row.cost < first


def test_a_cold_write_charges_the_write_again(root, service_for):
    reqs = [req("m1", T.format(1), write_5m=12_000), req("m2", "2026-10-29T12:00:00Z", write_5m=12_000)]
    _start(root, reqs=reqs)
    assert _rows(service_for(root))[("system", "system prompt")].cost == pytest.approx(2 * 10_000 * WRITE)


def test_text_sent_uncached_is_charged_the_input_price(root, service_for):
    _start(root, reqs=[req("m1", T.format(1), input=12_000)])
    assert _rows(service_for(root))[("system", "system prompt")].cost == pytest.approx(10_000 * 4e-6)


def test_a_compaction_reads_the_front_and_writes_the_rest(root, service_for):
    tools = [{"name": "Bash", "description": "d" * 2_800}]
    reqs = [req("m1", T.format(1), write_5m=30_000), req("m2", T.format(2), cache_read=30_000),
            req("m3", T.format(3), cache_read=11_000, write_5m=5_000)]  # after a compaction
    _start(root, reqs=reqs, tools=tools, extra=[deferred_tools_line(T.format(0), ("WebFetch",))])
    rows = _rows(service_for(root))
    system, fetch = rows[("system", "system prompt")], rows[("tool", "WebFetch")]
    # the system prompt is in the front part, read on m3; the reminder-zone name is written on m3
    assert system.cost == pytest.approx(10_000 * WRITE + 2 * 10_000 * READ, rel=0.05)
    assert fetch.cost > 3 * fetch.tokens * READ


def test_prices_follow_what_each_request_paid_fast_mode_included(root, service_for):
    _start(root, reqs=[req("m1", T.format(1), write_5m=12_000, speed="fast")])
    assert _rows(service_for(root))[("system", "system prompt")].cost == pytest.approx(2 * 10_000 * WRITE)


def test_a_stream_is_charged_only_for_its_requests_in_the_period(root, service_for):
    reqs = [req("m1", "2026-10-01T10:00:00Z", write_5m=12_000), req("m2", T.format(2), cache_read=12_000)]
    _start(root, reqs=reqs)
    assert _rows(service_for(root))[("system", "system prompt")].cost == pytest.approx(10_000 * READ)


def test_estimates_above_the_context_are_scaled_down_to_fit(root, service_for):
    _start(root, reqs=[req("m1", T.format(1), write_5m=5_000)])  # 10_000 estimated, 5_000 in context
    assert _rows(service_for(root))[("system", "system prompt")].cost == pytest.approx(5_000 * WRITE)


def test_main_and_subagent_costs_are_split_and_tokens_are_a_median_per_start(root, service_for):
    for i, chars in enumerate((28_000, 56_000, 84_000)):
        _start(root, session=f"s{i}", system=("x" * chars,),
               reqs=[req(f"m{i}", T.format(1), write_5m=100_000)])
    _start(root, session="s0", agent="a1", reqs=[req("sub", T.format(2), write_5m=100_000)])
    row = _rows(service_for(root))[("system", "system prompt")]
    assert (row.tokens, row.tokens_min, row.tokens_max) == (15_000, 10_000, 30_000)  # four starts: 10k, 20k, 30k and the Subagent's 10k
    assert row.main_cost > 0 and row.subagent_cost > 0
    assert row.cost == pytest.approx(row.main_cost + row.subagent_cost)


def test_a_fork_is_charged_only_for_its_own_requests(root, service_for):
    root.write_transcript("p", "parent", [req("m1", T.format(1), write_5m=12_000)],
                          extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM)])
    root.write_transcript("p", "fork", [req("m1", T.format(1), write_5m=12_000, forked_from="parent"),
                                        req("f1", T.format(3), cache_read=12_000)],
                          extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM)])
    assert _rows(service_for(root))[("system", "system prompt")].cost == pytest.approx(
        10_000 * WRITE + 10_000 * READ)


def test_an_advisor_call_carries_no_items(root, service_for):
    from helpers import Advisor
    _start(root, reqs=[req("m1", T.format(1), write_5m=12_000, advisor=Advisor(input=50_000))])
    assert _rows(service_for(root))[("system", "system prompt")].cost == pytest.approx(10_000 * WRITE)


def test_a_second_full_snapshot_later_in_the_stream_is_ignored(root, service_for):
    tools = [{"name": "Bash", "description": "d"}]
    later = prompt_snapshot_line(T.format(5), system=SYSTEM, tools=[{"name": "Other", "description": "d"}], uuid="late")
    _start(root, tools=tools, extra=[later])
    rows = _rows(service_for(root))
    assert ("tool", "Bash") in rows and ("tool", "Other") not in rows


def test_kinds_narrow_the_rows_and_the_costliest_come_first(root, service_for):
    _start(root, tools=[{"name": "Bash", "description": "d"}])
    svc = service_for(root)
    assert [r.kind for r in svc.startup(WEEK, ("tool",)).rows] == ["tool"]
    rows = svc.startup(WEEK).rows
    assert [r.name for r in rows] == ["system prompt", "Bash"]


def test_a_stream_without_a_record_has_no_rows(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)])
    assert service_for(root).startup(WEEK).rows == []


def test_a_selection_and_a_removed_root_leave_out_the_other_roots_items(tmp_path, service_for):
    from claude_cost import store
    from claude_cost.root_ops import delete_root_data
    from helpers import DataRoot
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    _start(a)
    _start(b, session="s2", system=("y" * 28_000,), reqs=[req("n1", T.format(1), write_5m=12_000)])
    assert _rows(service_for(a, b))[("system", "system prompt")].cost == pytest.approx(
        10_000 * WRITE * 2 + 10_000 * READ)
    assert _rows(service_for(a, b, selection=[a.path]))[("system", "system prompt")].cost == pytest.approx(
        10_000 * WRITE + 10_000 * READ)
    conn = store.connect(tmp_path / "store.sqlite")
    delete_root_data(conn, b.path)
    assert conn.execute("SELECT DISTINCT stem FROM startup_items").fetchall()[0][0] == "s1"
    assert conn.execute("SELECT COUNT(DISTINCT stem) FROM startup_items").fetchone()[0] == 1


def test_a_tool_snapshot_read_in_a_later_batch_still_rules_the_stream(root, tmp_path):
    from claude_cost import ingest, store
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)],
                          extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM)])
    conn = store.connect(tmp_path / "inc.sqlite")
    ingest.ingest(conn, [root.path])
    snap = lambda n, name: prompt_snapshot_line(T.format(n), system=SYSTEM, tools=[{"name": name, "description": "d"}], uuid=name)
    root.append_to_transcript("p", "s1", [], raw=snap(1, "Bash") + "\n")
    ingest.ingest(conn, [root.path])
    root.append_to_transcript("p", "s1", [], raw=snap(5, "Other") + "\n")
    ingest.ingest(conn, [root.path])
    names = {r[0] for r in conn.execute("SELECT name FROM startup_items WHERE kind = 'tool'")}
    assert names == {"Bash"}


def test_a_store_in_the_previous_shape_migrates_and_reingests_startup_items(root, tmp_path):
    import sqlite3
    from claude_cost import ingest, store
    from claude_cost.query import QueryService
    _start(root)
    db = tmp_path / "old.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)  # the version-9 shape: no startup items
    raw.executescript("DROP TABLE startup_items; DELETE FROM meta WHERE key = 'startup_items';"
                      "PRAGMA user_version = 9;")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # migrates
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION == 19
    ingest.ingest(conn, [root.path])  # rebuilds by itself, once
    assert _rows(QueryService(conn, "UTC"))[("system", "system prompt")].tokens == 10_000


# ---- skills, agents, instruction files and reminders (#204) ----
from helpers import agent_listing_line, instructions_line, reminder_line, skill_listing_line


def test_each_skill_in_the_listing_is_a_row_sized_by_its_line(root, service_for):
    _start(root, extra=[skill_listing_line(T.format(0), {"review": "r" * 2_790, "plugin:ship": "s" * 100})])
    rows = _rows(service_for(root))
    assert rows[("skill", "review")].tokens == round(len("- review: " + "r" * 2_790) / 2.8)
    assert ("skill", "plugin:ship") in rows
    assert ("skill", "model") not in rows  # a built-in command is not in the listing


def test_each_agent_in_the_listing_is_a_row(root, service_for):
    _start(root, extra=[agent_listing_line(T.format(0), {"Explore": "e" * 100, "Plan": "p" * 200})])
    rows = _rows(service_for(root))
    assert rows[("agent", "Explore")].tokens == round(len("- Explore: " + "e" * 100) / 2.8)
    assert ("agent", "Plan") in rows


def test_instruction_files_with_the_same_name_stay_apart(root, service_for):
    _start(root, extra=[instructions_line(T.format(0), {"/a/CLAUDE.md": "x" * 280, "/b/CLAUDE.md": "y" * 560})])
    rows = _rows(service_for(root))
    assert rows[("instructions", "/a/CLAUDE.md")].tokens == 100
    assert rows[("instructions", "/b/CLAUDE.md")].tokens == 200


def test_other_attachments_are_one_reminders_row(root, service_for):
    _start(root, extra=[reminder_line(T.format(0), "session_context", "a" * 280),
                        reminder_line(T.format(0), "date", "b" * 280, uuid="d")])
    rows = _rows(service_for(root))
    assert rows[("reminders", "reminders")].tokens == 200
    assert ("reminders", "session_context") not in rows


def test_the_users_prompt_and_unrelated_records_are_not_reminders(root, service_for):
    from helpers import prompt_line
    _start(root, extra=[prompt_line("u1", T.format(0), "p" * 5_000),
                        reminder_line(T.format(0), "hook_success", "h" * 5_000)])
    assert ("reminders", "reminders") not in _rows(service_for(root))


def test_an_item_loaded_again_after_a_compaction_is_the_same_row_and_is_written_again(root, service_for):
    reqs = [req("m1", T.format(1), write_5m=30_000), req("m2", T.format(2), cache_read=30_000),
            req("m3", T.format(3), cache_read=11_000, write_5m=5_000)]
    once = [skill_listing_line(T.format(0), {"review": "r" * 2_790})]
    again = once + [skill_listing_line(T.format(3), {"review": "r" * 2_790}, uuid="again")]
    _start(root, session="a", reqs=reqs, extra=once)
    _start(root, session="b", reqs=reqs, extra=again)
    rows = _rows(service_for(root))
    assert rows[("skill", "review")].tokens == round(len("- review: " + "r" * 2_790) / 2.8)
    # the reload sits after the front and is written on m3 in both sessions: the same cost
    single = _rows(service_for(root))[("skill", "review")].cost
    assert single > 3 * rows[("skill", "review")].tokens * READ


def test_a_subagent_is_charged_only_for_what_it_loaded(root, service_for):
    _start(root, session="s", extra=[agent_listing_line(T.format(0), {"Explore": "e" * 280})])
    _start(root, session="s", agent="a1", reqs=[req("sub", T.format(2), write_5m=100_000)])
    row = _rows(service_for(root))[("agent", "Explore")]
    assert row.subagent_cost == 0 and row.main_cost > 0


def test_a_start_without_the_record_is_left_out_of_the_median(root, service_for):
    _start(root, session="a", extra=[instructions_line(T.format(0), {"/a/CLAUDE.md": "x" * 280})])
    _start(root, session="b")  # an old transcript with no instructions record
    row = _rows(service_for(root))[("instructions", "/a/CLAUDE.md")]
    assert (row.tokens, row.tokens_min, row.tokens_max) == (100, 100, 100)


def test_kind_narrows_to_the_new_kinds(root, service_for):
    _start(root, extra=[agent_listing_line(T.format(0), {"Explore": "e"}),
                        skill_listing_line(T.format(0), {"review": "r"})])
    assert {k for k, _ in _rows(service_for(root), ("agent", "skill"))} == {"agent", "skill"}


# ---- MCP servers and Unaccounted tokens (#205) ----
from helpers import Advisor, mcp_listing_line  # noqa: E402


def _tool(server, name, description="d", display=None):
    return {"name": f"mcp__{server}__{name}", "description": description, "server": display or server}


def test_an_mcp_server_is_one_row_of_its_instructions_definitions_and_deferred_names(root, service_for):
    _start(root, tools=[_tool("github_tools", "list", "x" * 500), {"name": "Bash", "description": "d"}],
           extra=[mcp_listing_line(T.format(0), {"GitHub Tools": "i" * 2_790}),
                  deferred_tools_line(T.format(0), ("mcp__github_tools__search",))])
    rows = _rows(service_for(root))
    row = rows[("mcp", "github_tools")]
    assert not [k for k in rows if k[1].startswith("mcp__")]  # no tool is a row of its own
    assert [t.name for t in row.tools] == ["list", "search"]
    assert row.instructions.tokens == round(len("## GitHub Tools\n" + "i" * 2_790) / 2.8)
    assert row.tools[1].tokens == round(len("mcp__github_tools__search") / 1.7)
    assert row.tokens == row.instructions.tokens + sum(t.tokens for t in row.tools)
    assert row.cost == pytest.approx(row.instructions.cost + sum(t.cost for t in row.tools))
    assert row.cost > 0 and row.tools[0].cost > row.tools[1].cost


def test_a_server_is_one_item_however_its_name_is_written(root, service_for):
    _start(root, tools=[_tool("claude_ai_Gmail", "send", display="claude.ai Gmail")],
           extra=[mcp_listing_line(T.format(0), {"claude.ai Gmail": "i" * 100})])
    mcp = [k for k in _rows(service_for(root)) if k[0] == "mcp"]
    assert mcp == [("mcp", "claude_ai_gmail")]


def test_a_tool_surfaced_through_tool_search_still_counts_its_name(root, service_for):
    _start(root, extra=[deferred_tools_line(T.format(0), ("mcp__gh__a", "mcp__gh__b"), surfaced=("mcp__gh__b",))])
    row = _rows(service_for(root))[("mcp", "gh")]
    assert [t.name for t in row.tools] == ["a", "b"]


def test_a_tool_both_defined_and_listed_as_deferred_counts_once(root, service_for):
    tools = [_tool("gh", "a"), {"name": "Bash", "description": "d"}]
    _start(root, tools=tools, extra=[deferred_tools_line(T.format(0), ("mcp__gh__a", "Bash"))])
    rows = _rows(service_for(root))
    assert [t.name for t in rows[("mcp", "gh")].tools] == ["a"]
    assert rows[("mcp", "gh")].tools[0].tokens == round(
        len('{"name":"mcp__gh__a","description":"d","input_schema":{"type":"object"}}') / 2.8)
    assert rows[("tool", "Bash")].tokens == round(
        len('{"name":"Bash","description":"d","input_schema":{"type":"object"}}') / 2.8)


def test_a_server_that_connects_late_counts_from_the_request_that_first_carries_it(root, service_for):
    reqs = [req("m1", T.format(1), write_5m=12_000), req("m2", T.format(3), cache_read=10_000, write_5m=3_000),
            req("m3", T.format(4), cache_read=13_000)]
    _start(root, reqs=reqs, extra=[mcp_listing_line(T.format(2), {"Late": "i" * 2_792})])
    row = _rows(service_for(root))[("mcp", "late")]
    tokens = row.tokens
    assert row.cost == pytest.approx(tokens * WRITE + tokens * READ)  # written on m2, read on m3; m1 never carried it


def test_a_removed_server_stops_counting_at_the_compaction_after_its_removal(root, service_for):
    reqs = [req("m1", T.format(1), write_5m=12_000), req("m2", T.format(3), cache_read=12_000),
            req("m3", T.format(5), cache_read=12_000)]
    _start(root, reqs=reqs, extra=[mcp_listing_line(T.format(0), {"Gone": "i" * 2_792}),
                                   mcp_listing_line(T.format(4), {}, removed=("Gone",), uuid="rm"),
                                   _compacted("c1", 4)])
    row = _rows(service_for(root))[("mcp", "gone")]
    assert row.cost == pytest.approx(row.tokens * WRITE + row.tokens * READ)  # m3 came after the compaction


def test_kind_mcp_narrows_to_servers(root, service_for):
    _start(root, tools=[_tool("gh", "a")])
    assert {k[0] for k in _rows(service_for(root), kinds=("mcp",))} == {"mcp"}


def test_unaccounted_tokens_are_the_first_requests_context_minus_items_and_the_prompt(root, service_for):
    # context 12_000: system 10_000 tokens, prompt 280 chars = 100 tokens
    _start(root, extra=[])
    root.write_transcript("p", "s2", [req("n1", T.format(1), write_5m=12_000)], prompt="p" * 280,
                          extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM)])
    report = service_for(root).startup(WEEK)
    assert sorted(report.unaccounted) == [1_900, 2_000]  # one value per start, never spread over items
    assert report.unaccounted_median == 1_950


def test_unaccounted_tokens_are_never_below_zero(root, service_for):
    _start(root, reqs=[req("m1", T.format(1), write_5m=5_000)])
    assert service_for(root).startup(WEEK).unaccounted_median == 0


def test_a_first_request_that_calls_the_advisor_does_not_inflate_unaccounted_tokens(root, service_for):
    # its stored context is the sum of two executor passes (#127): not the real first context
    _start(root, reqs=[req("m1", T.format(1), write_5m=24_000, advisor=Advisor(input=50_000)),
                       req("m2", T.format(2), cache_read=12_000)])
    assert service_for(root).startup(WEEK).unaccounted == ()


def _copied_history_start(root, session, **copied):
    """A transcript that opens with a request copied from another session, then its own first one."""
    root.write_transcript("p", session, [req("c1", T.format(0), write_5m=40_000, **copied),
                                         req("n1", T.format(1), cache_read=40_000, write_5m=12_000)],
                          extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM)])


def test_a_fork_does_not_inflate_unaccounted_tokens_with_its_copied_history(root, service_for):
    _start(root)
    _copied_history_start(root, "fork1", forked_from="s1")
    assert len(service_for(root).startup(WEEK).unaccounted) == 1  # only s1's own start


def test_a_resumed_session_does_not_inflate_unaccounted_tokens_with_its_copied_history(root, service_for):
    _start(root)
    _copied_history_start(root, "resumed", session_id="older")
    assert len(service_for(root).startup(WEEK).unaccounted) == 1


def test_a_fork_subagent_does_not_inflate_unaccounted_tokens(root, service_for):
    _start(root, session="s9", agent="a1")
    root.write_subagent_transcript("p", "s10", "a2", [req("f1", T.format(1), write_5m=40_000)],
                                   meta={"agentType": "fork", "isFork": True},
                                   extra_lines=[prompt_snapshot_line(T.format(0), system=SYSTEM)])
    assert len(service_for(root).startup(WEEK).unaccounted) == 1


def test_a_removed_server_that_is_added_again_counts_again_from_its_return(root, service_for):
    reqs = [req("m1", T.format(1), write_5m=12_000), req("m2", T.format(3), cache_read=12_000),
            req("m3", T.format(5), cache_read=10_000), req("m4", T.format(7), cache_read=10_000, write_5m=1_000),
            req("m5", T.format(8), cache_read=11_000)]
    _start(root, reqs=reqs, extra=[mcp_listing_line(T.format(0), {"Gone": "i" * 2_792}),
                                   mcp_listing_line(T.format(4), {}, removed=("Gone",), uuid="rm"),
                                   _compacted("c1", 4),
                                   mcp_listing_line(T.format(6), {"Gone": "i" * 2_792}, uuid="back")])
    row = _rows(service_for(root))[("mcp", "gone")]
    assert row.cost == pytest.approx(2 * (row.tokens * WRITE + row.tokens * READ))  # m3 fell in between


def test_a_server_removed_twice_stops_counting_both_times(root, service_for):
    reqs = [req("m1", T.format(1), write_5m=12_000), req("m3", T.format(5), cache_read=10_000),
            req("m4", T.format(7), cache_read=10_000, write_5m=1_000), req("m5", T.format(9), cache_read=10_000)]
    _start(root, reqs=reqs, extra=[mcp_listing_line(T.format(0), {"Gone": "i" * 2_792}),
                                   mcp_listing_line(T.format(4), {}, removed=("Gone",), uuid="rm"),
                                   _compacted("c1", 4),
                                   mcp_listing_line(T.format(6), {"Gone": "i" * 2_792}, uuid="back"),
                                   mcp_listing_line(T.format(8), {}, removed=("Gone",), uuid="rm2"),
                                   _compacted("c2", 8)])
    row = _rows(service_for(root))[("mcp", "gone")]
    assert row.cost == pytest.approx(row.tokens * WRITE + row.tokens * WRITE)  # m1 and m4 wrote it; m5 is after


@pytest.mark.parametrize("kind", ["total_tokens_reminder", "plan_mode", "session_cron_carry"])
def test_start_time_reminders_claude_code_adds_in_modes_count_as_reminders(root, service_for, kind):
    _start(root, extra=[reminder_line(T.format(0), kind, "a" * 280)])
    assert _rows(service_for(root))[("reminders", "reminders")].tokens == 100


def test_a_server_removed_and_added_in_one_record_keeps_counting(root, service_for):
    reqs = [req("m1", T.format(1), write_5m=50_000), req("m2", T.format(3), cache_read=50_000)]
    _start(root, reqs=reqs, extra=[
        mcp_listing_line(T.format(0), {"x": "i" * 2_800}),
        mcp_listing_line(T.format(2), {"x": "j" * 5_600}, uuid="again", removed=("x",)), _compacted("c1", 2),
        mcp_listing_line(T.format(2), {"x": "j" * 5_600}, uuid="after")])
    row = _rows(service_for(root))[("mcp", "x")]
    chars = len("## x\n")
    assert row.cost == pytest.approx((2_800 + chars) / 2.8 * WRITE + (5_600 + chars) / 2.8 * READ)
