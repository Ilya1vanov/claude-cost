"""Unused startup item Drain (id `unused-startup-item`, #207) through the query service (seam 1) and the
drains command (seam 2). The amount is one `~` figure: the items' Startup context cost plus the
Prompt tier surcharge their removal would have saved."""
import datetime
import io
import json

import pytest

from claude_cost import cli

from conftest import NOW
from helpers import (compact_line, ingested_main, agent_listing_line, instructions_line, mcp_listing_line, page_rows, prompt_snapshot_line, req,
                     skill_listing_line, tool_use_line)

# claude-opus-5-5 per token: input 4e-6, 1h write 8e-6, read 2e-7. A skill listing line is
# "- name: desc", sized at 2.8 characters per token.
HAIKU = "claude-haiku-5-5"


def _skill(name: str, tokens: int) -> dict[str, str]:
    n = round(tokens * 2.8) - len(f"- {name}: ")
    return {name: "d" * n}


def _by_id(findings):
    return {f.id: f for f in findings}


def _drain(svc, *args):
    return _by_id(svc.findings(*args))["unused-startup-item"]


def _session(root, project, sid, extra, reads=1_000_000):
    """A session with a first (writing) request and two later requests reading `reads` tokens."""
    root.write_transcript(project, sid, [
        req(f"{sid}-1", "2026-10-30T10:00:00Z", write_1h=100_000),
        req(f"{sid}-2", "2026-10-30T10:05:00Z", cache_read=reads),
        req(f"{sid}-3", "2026-10-30T10:10:00Z", cache_read=reads),
    ], extra_lines=extra)


def _use(ts="2026-10-30T10:06:00Z", id="t1", name="tdd"):
    return tool_use_line(ts, id, "Skill", {"skill": name})


def _amount(text: str) -> float:
    assert text.startswith("~$")
    return float(text[2:])


def test_an_unused_skill_costs_its_write_and_its_reads(root, service_for):
    _session(root, "p", "s1", [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    f = _drain(service_for(root))
    assert f.kind == "drain" and f.title == "Unused startup item"
    # written by the first request, read by the two after it: 10K x $8/M + 2 x 10K x $0.20/M
    assert f.avoidable == pytest.approx(0.08 + 0.004)
    assert f.avoidable_high is None  # one figure
    assert f.table.rows[0][0] == "big" and f.table.rows[0][4] == "~$0.08"
    assert sum(r.avoidable for r in f.requests) == pytest.approx(f.avoidable)


def test_the_amount_equals_the_startup_report_cost_of_the_item(root, service_for):
    _session(root, "p", "s1", [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    svc = service_for(root)
    period = svc.startup  # the report for the same Period
    from claude_cost.query import Period
    row = next(r for r in period(Period(datetime.date(2026, 10, 1), datetime.date(2026, 10, 30))).rows
               if r.name == "big")
    assert _drain(svc).avoidable == pytest.approx(row.cost)


def test_used_here_unused_there(root, service_for):
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000))]
    _session(root, "proj-a", "a1", listing + [_use()])
    _session(root, "proj-b", "b1", listing)
    f = _drain(service_for(root))
    assert [s.session_id for s in f.sessions] == ["b1"]
    (row,) = f.table.rows
    assert row[0] == "tdd" and row[2].items == ("proj-b: ~$0.08, 1 session",) and row[3] == "1"


def test_used_in_another_session_of_the_project_is_not_unused(root, service_for):
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000))]
    _session(root, "p", "s1", listing)
    _session(root, "p", "s2", listing + [_use()])
    assert _drain(service_for(root)).requests == ()


def test_the_system_prompt_reminders_and_instruction_files_are_never_in_it(root, service_for):
    _session(root, "p", "s1", [prompt_snapshot_line("2026-10-30T09:59:00Z", system=("x" * 28_000,)),
                               instructions_line("2026-10-30T09:59:00Z", {"/p/CLAUDE.md": "y" * 28_000})])
    assert _drain(service_for(root)).requests == ()


def test_it_covers_built_in_tools_agents_and_mcp_servers(root, service_for):
    _session(root, "p", "s1", [
        prompt_snapshot_line("2026-10-30T09:59:00Z", tools=[{"name": "Bash", "description": "d" * 2_800},
                                                            {"name": "Read", "description": "d" * 2_800}]),
        agent_listing_line("2026-10-30T09:59:00Z", {"Explore": "e" * 1_000}),
        mcp_listing_line("2026-10-30T09:59:00Z", {"srv": "i" * 3_600}),
        tool_use_line("2026-10-30T10:06:00Z", "t1", "Read", {}),
    ])
    rows = {(r[1], r[0]) for r in _drain(service_for(root)).table.rows}
    assert rows == {("tool", "Bash"), ("agent", "Explore"), ("mcp", "srv")}  # Read was called


def test_an_mcp_server_is_used_by_a_call_to_any_of_its_tools(root, service_for):
    _session(root, "p", "s1", [mcp_listing_line("2026-10-30T09:59:00Z", {"claude.ai Figma": "i" * 3_600, "mdn": "i" * 3_600}),
                               tool_use_line("2026-10-30T10:06:00Z", "t1", "mcp__claude_ai_Figma__get_design")])
    assert [r[0] for r in _drain(service_for(root)).table.rows] == ["mdn"]


def test_a_skill_used_via_attribution_or_its_unprefixed_name_is_not_unused(root, service_for):
    from helpers import assistant_lines
    rec = assistant_lines(req("slash", "2026-10-30T10:06:00Z", output=10), "s1")[0]
    rec["attributionSkill"] = "tdd"
    _session(root, "p", "s1", [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000)), json.dumps(rec)])
    _session(root, "p", "s2", [skill_listing_line("2026-10-30T09:59:00Z", _skill("plug:rev", 10_000)),
                               _use(name="rev")])
    assert _drain(service_for(root)).requests == ()


def test_uses_outside_the_period_do_not_count(root, service_for):
    listing = [skill_listing_line("2026-10-20T09:59:00Z", _skill("tdd", 10_000))]
    root.write_transcript("p", "old", [req("o1", "2026-10-20T10:00:00Z", write_1h=1000)],
                          extra_lines=listing + [_use("2026-10-20T10:06:00Z")])
    _session(root, "p", "s1", listing)
    svc = service_for(root)
    day = datetime.date(2026, 10, 30)
    f = _drain(svc, day)
    assert f.requests and f.table.rows[0][3] == "0"
    # a use after the Period does not count either
    assert _drain(svc, datetime.date(2026, 10, 20), datetime.date(2026, 10, 20)).requests == ()


def test_used_elsewhere_counts_uses_in_every_project_under_the_unprefixed_name(root, service_for):
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("plug:tdd", 10_000))]
    _session(root, "proj-a", "a1", listing)
    _session(root, "proj-b", "b1", listing + [_use(), _use(id="t2")])
    (row,) = _drain(service_for(root)).table.rows
    assert row[0] == "plug:tdd" and row[3] == "2"


def test_an_item_unused_in_two_projects_is_one_row(root, service_for):
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000))]
    _session(root, "proj-a", "a1", listing)
    _session(root, "proj-b", "b1", listing)
    _session(root, "proj-c", "c1", listing + [_use()])
    f = _drain(service_for(root))
    (row,) = f.table.rows
    assert row[2].summary == "2 projects"
    assert row[2].items == ("proj-a: ~$0.08, 1 session", "proj-b: ~$0.08, 1 session")
    assert f.detail == "1 unused startup item in 2 projects"


def test_the_table_shows_top_25_then_one_row_for_the_rest(root, service_for):
    skills = {}
    for n in range(1, 28):
        skills |= _skill(f"s{n}", n * 25_000)
    _session(root, "p", "s1", [skill_listing_line("2026-10-30T09:59:00Z", skills)], reads=10_000_000)
    f = _drain(service_for(root))
    assert f.detail == "27 unused startup items in 1 project"
    assert len(f.table.rows) == 26
    assert f.table.rows[0][0] == "s27" and f.table.rows[24][0] == "s3"
    assert f.table.rows[25][0] == "2 more startup items"


def test_a_removed_server_stops_counting_at_the_compaction_after_its_removal(root, service_for):
    root.write_transcript("p", "s1", [
        req("s1-1", "2026-10-30T10:00:00Z", write_1h=1000),
        req("s1-2", "2026-10-30T10:05:00Z", cache_read=1_000_000),
        req("s1-3", "2026-10-30T10:10:00Z", cache_read=1_000_000),
    ], extra_lines=[mcp_listing_line("2026-10-30T09:59:00Z", {"srv": "x" * 28_000}),
                    mcp_listing_line("2026-10-30T10:07:00Z", {}, uuid="rm", removed=("srv",)),
                    compact_line("c1", "2026-10-30T10:08:00Z", 50_000, 10_000)])
    f = _drain(service_for(root))
    assert {r.message_id for r in f.requests} == {"s1-1", "s1-2"}


def test_a_subagent_item_is_charged_to_the_subagents_requests(root, service_for):
    root.write_transcript("p", "s1", [req("m1", "2026-10-30T10:00:00Z", write_1h=1000),
                                      req("m2", "2026-10-30T10:05:00Z", cache_read=1000)])
    sub = root.write_subagent_transcript("p", "s1", "a1", [
        req("x1", "2026-10-30T10:01:00Z", write_1h=100_000),
        req("x2", "2026-10-30T10:02:00Z", cache_read=100_000),
    ], meta={"agentType": "Explore"})
    with sub.open("a") as fh:
        fh.write(skill_listing_line("2026-10-30T10:00:30Z", _skill("tdd", 10_000)) + "\n")
    f = _drain(service_for(root))
    assert {r.message_id for r in f.requests} == {"x1", "x2"}


def _tier_session(root, extra, **tokens):
    root.write_transcript("p", "s1", [req("r", "2026-10-30T10:00:00Z", model=HAIKU, **tokens)], extra_lines=extra)


def test_the_prompt_tier_surcharge_their_removal_would_save_is_added(root, service_for):
    """A 110K prompt on Haiku 5.5 (x5 above 100K) is 90K without the 20K item: the rest of the
    request, which would then be billed at 1/5 of its price, is saved too."""
    _tier_session(root, [skill_listing_line("2026-10-29T09:59:00Z", _skill("a", 20_000))], input=110_000)
    svc = service_for(root)
    f = _drain(svc)
    from claude_cost.query import Period
    item = next(r for r in svc.startup(Period(datetime.date(2026, 10, 1), datetime.date(2026, 10, 30))).rows
                if r.name == "a").cost
    total = f.requests[0].cost
    assert f.avoidable == pytest.approx(item + (total - item) * 4 / 5)


@pytest.mark.parametrize("model, input_", [(HAIKU, 125_000), ("claude-opus-5-5", 110_000)])
def test_no_surcharge_when_the_request_stays_above_the_tier_or_is_untiered(root, service_for, model, input_):
    root.write_transcript("p", "s1", [req("r", "2026-10-30T10:00:00Z", model=model, input=input_)],
                          extra_lines=[skill_listing_line("2026-10-29T09:59:00Z", _skill("a", 20_000))])
    svc = service_for(root)
    from claude_cost.query import Period
    item = next(r for r in svc.startup(Period(datetime.date(2026, 10, 1), datetime.date(2026, 10, 30))).rows
                if r.name == "a").cost
    assert _drain(svc).avoidable == pytest.approx(item)


def test_items_sharing_a_surcharge_split_it_once_per_request_by_token_share(root, service_for):
    """125K prompt, 85K without the 10K + 30K items; a large output makes the surcharge visible."""
    _tier_session(root, [skill_listing_line("2026-10-29T09:59:00Z", {**_skill("a", 10_000), **_skill("b", 30_000)})],
                  input=125_000, output=10_000_000)
    svc = service_for(root)
    f = _drain(svc)
    from claude_cost.query import Period
    cost = {r.name: r.cost for r in svc.startup(Period(datetime.date(2026, 10, 1), datetime.date(2026, 10, 30))).rows}
    drop = (f.requests[0].cost - cost["a"] - cost["b"]) * 4 / 5
    rows = {r[0]: _amount(r[4]) for r in f.table.rows}
    assert rows["a"] == pytest.approx(cost["a"] + drop / 4, abs=0.006)
    assert rows["b"] == pytest.approx(cost["b"] + drop * 3 / 4, abs=0.006)
    assert f.avoidable == pytest.approx(cost["a"] + cost["b"] + drop)  # counted once


def test_an_item_in_a_resumed_sessions_second_transcript_is_attributed_to_that_session(root, desktop, service_for):
    root.write_transcript("p", "a-old", [req("o1", "2026-10-30T09:00:00Z", write_1h=1000)])
    root.write_transcript("p", "b-new", [
        req("n1", "2026-10-30T10:00:00Z", write_1h=10_000),
        req("n2", "2026-10-30T10:05:00Z", cache_read=1_000_000),
    ], extra_lines=[skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    desktop.write_session("a", "b-new", priorCliSessionIds=["a-old"])
    f = _drain(service_for(root, desktop=desktop))
    assert [s.session_id for s in f.sessions] == ["a-old"]


def test_drains_command_says_unused_startup_item_with_one_estimated_figure(root, configure):
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))]
    _session(root, "proj-a", "a1", listing)
    _session(root, "proj-b", "b1", listing)
    out = io.StringIO()
    assert ingested_main(["drains", "list"], env=configure(root), now=NOW, out=out) == 0
    text = out.getvalue()
    assert "Unused startup item" in text and "Unused listing" not in text
    assert "~$0.17 " in next(l for l in text.splitlines() if "Unused startup item" in l)
    out = io.StringIO()
    assert ingested_main(["drains", "show", "unused-startup-item"], env=configure(root), now=NOW, out=out) == 0
    line = next(l for l in out.getvalue().splitlines() if "big" in l)
    assert "skill" in line and "2 projects" in line and "~$0.17" in line


def test_drains_json_keeps_its_fields_with_equal_low_and_high(root, configure):
    _session(root, "p", "s1", [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    out = io.StringIO()
    ingested_main(["drains", "show", "unused-startup-item", "--json"], env=configure(root), now=NOW, out=out)
    item = json.loads(out.getvalue())
    assert set(item) == {"id", "kind", "title", "attributed", "avoidable_low", "avoidable_high",
                         "estimated", "requests", "sessions", "formula", "detail"}
    assert item["avoidable_low"] == item["avoidable_high"] > 0
    assert item["estimated"] is True
    assert item["title"] == "Unused startup item"


def test_the_detail_page_shows_the_table(root, configure):
    from claude_cost import ingest, store
    from claude_cost.query import QueryService
    from claude_cost.web import create_app
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000))]
    _session(root, "proj-a", "a1", listing)
    _session(root, "proj-b", "b1", listing)
    cfg = cli.load_config(configure(root))

    def factory():
        conn = store.connect(cfg.store_path)
        ingest.ingest(conn, cfg.data_roots)
        return QueryService(conn, cfg.timezone)
    client = create_app(factory, lambda: NOW).test_client()
    page = client.get("/findings/unused-startup-item").get_data(as_text=True)
    assert 'id="detail"' in page and "2 projects" in page and "<details>" in page and "~$" in page
    gone = lambda html: "listing" not in html.lower()
    assert gone(page) and gone(client.get("/findings").get_data(as_text=True))


def test_the_subagents_table_marks_its_avoidable_figure_as_an_estimate(root, service_for):
    from claude_cost.web import create_app
    _session(root, "p", "s1", [])
    root.write_subagent_transcript("p", "s1", "a1", [req("sub", "2026-10-30T10:01:00Z", write_1h=100_000)],
                                   extra_lines=[skill_listing_line("2026-10-30T10:00:30Z", _skill("big", 10_000))])
    page = create_app(lambda: service_for(root), lambda: NOW).test_client().get("/findings/unused-startup-item")
    assert [r[-1] for r in page_rows(page.get_data(as_text=True))["subagents"]] == ["~$0.08"]


def test_a_store_with_the_old_listing_tables_migrates_and_drops_them(tmp_path):
    import sqlite3
    from claude_cost import store
    db = tmp_path / "old.sqlite"
    store.connect(db).close()
    raw = sqlite3.connect(db)  # the version-11 shape still had the listing tables
    raw.executescript("CREATE TABLE listings (stem TEXT); CREATE TABLE listing_removals (stem TEXT);"
                      "PRAGMA user_version = 11;")
    raw.close()
    conn = store.connect(db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not tables & {"listings", "listing_removals"}
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION


def _startup_costs(svc):
    from claude_cost.query import Period
    return {(r.kind, r.name): r.cost
            for r in svc.startup(Period(datetime.date(2026, 10, 1), datetime.date(2026, 10, 30))).rows}


def test_the_figure_equals_the_startup_report_cost_of_every_unused_item_when_no_tier_applies(root, service_for):
    _session(root, "p", "s1", [
        prompt_snapshot_line("2026-10-30T09:59:00Z", system=("x" * 28_000,),
                             tools=[{"name": "Bash", "description": "d" * 2_800}]),
        agent_listing_line("2026-10-30T09:59:00Z", {"Explore": "e" * 10_000}),
        mcp_listing_line("2026-10-30T09:59:00Z", {"srv": "i" * 36_000}),
        skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000)),
    ])
    svc = service_for(root)
    f = _drain(svc)
    cost = _startup_costs(svc)
    unused = [("tool", "Bash"), ("agent", "Explore"), ("mcp", "srv"), ("skill", "big")]
    assert f.avoidable == pytest.approx(sum(cost[k] for k in unused))
    assert {(r[1], r[0]): _amount(r[4]) for r in f.table.rows} == {
        k: pytest.approx(cost[k], abs=0.006) for k in unused}


def test_the_surcharge_uses_the_estimates_scaled_down_to_the_requests_context(root, service_for):
    """A 200K-token system prompt and a 12K-token skill do not fit a 110K prompt: both shrink to 55%,
    so the skill is 6.6K and removing it leaves the request above the 100K tier threshold. Unscaled,
    12K would have taken it to 98K and wrongly added the surcharge."""
    _tier_session(root, [prompt_snapshot_line("2026-10-29T09:59:00Z", system=("x" * 560_000,)),
                         skill_listing_line("2026-10-29T09:59:00Z", _skill("a", 12_000))], input=110_000)
    svc = service_for(root)
    assert _drain(svc).avoidable == pytest.approx(_startup_costs(svc)[("skill", "a")])


def test_the_surcharge_is_the_whole_saving_of_dropping_below_the_tier_when_the_estimates_were_scaled(root, service_for):
    """The same fixture with a 60K-token skill: scaled to 33K it takes the request from 110K to 77K,
    so the request would cost 1/5 of the rest: avoidable = request - (request - item) / 5."""
    _tier_session(root, [prompt_snapshot_line("2026-10-29T09:59:00Z", system=("x" * 560_000,)),
                         skill_listing_line("2026-10-29T09:59:00Z", _skill("a", 60_000))],
                  input=110_000, output=1_000_000)
    svc = service_for(root)
    f = _drain(svc)
    item = _startup_costs(svc)[("skill", "a")]
    request = f.requests[0].cost
    assert item < request
    assert f.avoidable == pytest.approx(request - (request - item) / 5)


# --- the old id (#273): treated as a removed command ---

OLD_ID = "unused-listing"
NEW_ID = "unused-startup-item"


@pytest.mark.parametrize("flags, kept", [
    ([], ""), (["--json", "--session", "x"], " --json --session x"),
    (["--since", "soon", "--by", "model"], " --since soon --by model"),
    (["--root", "nowhere"], " --root nowhere"), (["--include-none"], "")])
def test_drains_show_of_the_old_id_names_the_new_one_before_the_store_is_opened(root, configure, flags, kept):
    env = configure(root)
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["drains", "show", OLD_ID, *flags], env=env, now=NOW, out=out, err=err) == 2
    assert out.getvalue() == ""
    assert err.getvalue() == (f"claude-cost: the finding id {OLD_ID} is now {NEW_ID}; "
                              f"run: claude-cost drains show {NEW_ID}{kept}\n")
    assert not cli.load_config(env).store_path.exists()


def test_help_beside_the_old_id_still_exits_0(root, configure, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["drains", "show", OLD_ID, "--help"], env=configure(root), now=NOW)
    assert stop.value.code == 0 and OLD_ID not in capsys.readouterr().out


def test_the_new_id_is_shown_and_in_json(root, configure):
    _session(root, "p", "s1", [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    env = configure(root)
    out = io.StringIO()
    assert ingested_main(["drains", "show", NEW_ID, "--json"], env=env, now=NOW, out=out, err=io.StringIO()) == 0
    assert json.loads(out.getvalue())["id"] == NEW_ID


def _client(root, service_for):
    from claude_cost.web import create_app
    _session(root, "p", "s1", [skill_listing_line("2026-10-30T09:59:00Z", _skill("big", 10_000))])
    return create_app(lambda: service_for(root), lambda: NOW).test_client()


@pytest.mark.parametrize("query", ["", "?since=7d", "?since=soon"])
def test_the_old_page_fails_naming_the_new_id_without_a_redirect(root, service_for, query):
    page = _client(root, service_for).get(f"/findings/{OLD_ID}{query}")
    assert page.status_code == 404 and "Location" not in page.headers
    assert f"/findings/{NEW_ID}" in page.get_data(as_text=True)


def test_links_to_the_finding_use_the_new_id(root, service_for):
    client = _client(root, service_for)
    for url in ("/findings", "/"):
        page = client.get(url).get_data(as_text=True)
        assert f"/findings/{NEW_ID}" in page and OLD_ID not in page


@pytest.mark.parametrize("url, table", [("/explore?group=project&", "breakdowns-table"),
                                        ("/sessions?", "sessions-table")])
def test_the_drain_filter_on_explore_and_sessions_still_selects_the_findings_requests(root, service_for, url, table):
    _session(root, "q", "plain", [])  # loads nothing unused, so the filter leaves it out
    client = _client(root, service_for)
    all_time = "date=2026-10-01..2026-10-30"
    rows = lambda extra: page_rows(client.get(f"{url}{all_time}{extra}").get_data(as_text=True))[table]
    assert len([r for r in rows("") if r]) > len([r for r in rows("&drain=Unused+startup+item") if r]) > 0


def test_used_elsewhere_counts_the_days_unused_is_judged_by(root, service_for):
    """A one-day Period looks back 30 days: another project's use 10 days ago shows, one 40 days ago
    does not."""
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000))]
    _session(root, "proj-a", "a1", listing)
    root.write_transcript("proj-b", "b1", [req("b1-1", "2026-10-20T10:00:00Z")],
                          extra_lines=[_use("2026-10-20T10:00:00Z"), _use("2026-09-20T10:00:00Z", "t2")])
    day = datetime.date(2026, 10, 30)
    (row,) = _drain(service_for(root), day, day).table.rows
    assert row[3] == "1"
