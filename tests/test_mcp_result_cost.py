"""Seams: MCP result cost (ADR-0012, #177) through the query service and the `extensions`
command, plus the store migration that re-ingests for it."""
import io
import json
import sqlite3
from datetime import date

import pytest

from claude_cost import cli, ingest, store
from claude_cost.query import Period, QueryService
from conftest import NOW
from helpers import ingested_main, compact_line, mcp_result_line, req, tool_use_line

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
CTX = 100_000  # input tokens of a request: $0.40 on the test model
TEXT = "x" * 25_000  # 10_000 tokens at 2.5 characters per token (newer model): a tenth of CTX
TENTH = 0.04


def _call(i, minute, server="figma", text=TEXT):
    """A tool call and its result, as lines for `extra_lines`."""
    return [tool_use_line(T.format(minute), f"tu{i}", f"mcp__{server}__tool"),
            mcp_result_line(T.format(minute), f"tu{i}", text)]


def _mcp(svc, kinds=("mcp",)):
    return {r.name: r for r in svc.top_extensions(WEEK, kinds)}


def _reqs(*minutes, **kw):
    return [req(f"m{m}", T.format(m), input=CTX, **kw) for m in minutes]


def test_a_server_is_charged_its_results_share_of_each_later_request(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 4), extra_lines=_call(1, 2))
    row = _mcp(service_for(root))["figma"]
    assert (row.kind, row.requests, row.invocations) == ("mcp", 2, 1)  # not m1, which made the call
    assert row.cost == pytest.approx(2 * TENTH)
    assert row.avg_per_invocation == pytest.approx(2 * TENTH)


def test_a_compact_ends_the_carry(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5),
                          extra_lines=_call(1, 2) + [compact_line("c1", T.format(4), 90, 10)])
    row = _mcp(service_for(root))["figma"]
    assert (row.requests, row.cost) == (1, pytest.approx(TENTH))


def test_a_new_transcript_after_a_clear_does_not_carry_the_result(root, service_for):
    root.write_transcript("p", "s1", _reqs(1), extra_lines=_call(1, 2))
    root.write_transcript("p", "s2", _reqs(3))
    assert _mcp(service_for(root))["figma"].requests == 0


def test_a_subagents_result_counts_only_in_its_own_stream(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 6))
    root.write_subagent_transcript("p", "s1", "a1", _reqs(3, 4), meta={"agentType": "Explore"},
                                   extra_lines=_call(1, 2))
    row = _mcp(service_for(root))["figma"]
    assert (row.requests, row.cost) == (2, pytest.approx(2 * TENTH))


def test_only_input_side_cost_is_shared_never_output(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(1), input=CTX),
                                      req("m3", T.format(3), input=CTX, output=1_000_000)],
                          extra_lines=_call(1, 2))
    assert _mcp(service_for(root))["figma"].cost == pytest.approx(TENTH)  # $20 of output left out


def test_cache_reads_and_writes_are_shared_too(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(1), input=10),
                                      req("m3", T.format(3), input=0, cache_read=90_000, write_5m=10_000)],
                          extra_lines=_call(1, 2))
    svc = service_for(root)
    input_side = svc._conn.execute(
        "SELECT cost_input + cost_cache_write_5m + cost_cache_write_1h + cost_cache_read "
        "FROM requests WHERE message_id = 'm3'").fetchone()[0]
    assert _mcp(svc)["figma"].cost == pytest.approx(input_side * 0.1)


def test_servers_sharing_a_request_never_exceed_its_input_cost(root, service_for):
    big = "x" * 250_000  # 100_000 tokens: the whole context, estimated
    root.write_transcript("p", "s1", _reqs(1, 4),
                          extra_lines=_call(1, 2, "figma", big) + _call(2, 3, "My-Srv", big))
    rows = _mcp(service_for(root))
    assert set(rows) == {"figma", "my_srv"}
    assert sum(r.cost for r in rows.values()) == pytest.approx(0.40)  # capped at the input cost of m4
    assert rows["figma"].cost == pytest.approx(rows["my_srv"].cost)


def test_two_servers_share_one_request_by_their_tokens(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 4),
                          extra_lines=_call(1, 2, "figma") + _call(2, 3, "other", TEXT[:12_500]))
    rows = _mcp(service_for(root))
    assert rows["figma"].cost == pytest.approx(0.04)
    assert rows["other"].cost == pytest.approx(0.02)


def test_invocations_are_tool_calls_in_the_period_even_without_cost(root, service_for):
    root.write_transcript("p", "s1", _reqs(1), extra_lines=_call(1, 2) + _call(2, 3))
    row = _mcp(service_for(root))["figma"]
    assert (row.invocations, row.cost, row.avg_per_invocation) == (2, 0, 0)


def test_mcp_mixes_with_other_kinds_in_one_ranking(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(1), input=CTX, attribution_skill="sk"),
                                      req("m3", T.format(3), input=CTX, attribution_skill="sk")],
                          extra_lines=_call(1, 2))
    kinds = {(r.kind, r.name) for r in service_for(root).top_extensions(WEEK, ("skill", "mcp"))}
    assert kinds == {("skill", "sk"), ("mcp", "figma")}


def test_the_extensions_command_lists_mcp_servers_by_default_and_by_kind(root, configure):
    root.write_transcript("p", "s1", _reqs(1, 3), extra_lines=_call(1, 2))
    env = configure(root)
    for argv in (["extensions", "list", "--json"], ["extensions", "list", "--kind", "mcp", "--json"],
                 ["extensions", "list", "--kind", "skill,mcp", "--json"]):
        out = io.StringIO()
        assert ingested_main(argv, env=env, now=NOW, out=out, err=io.StringIO()) == 0
        rows = json.loads(out.getvalue())
        assert [(r["kind"], r["name"]) for r in rows] == [("mcp", "figma")]
        assert rows[0]["cost"] == pytest.approx(TENTH)


def test_a_store_in_the_previous_shape_migrates_and_reingests_mcp_figures(root, tmp_path):
    root.write_transcript("p", "s1", _reqs(1, 3), extra_lines=_call(1, 2))
    db = tmp_path / "old.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)  # the version-7 shape: no MCP storage
    raw.executescript("DROP TABLE mcp_results; DROP TABLE request_mcp;"
                      "DELETE FROM meta WHERE key = 'mcp_results'; PRAGMA user_version = 7;")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # migrates
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION == 18
    ingest.ingest(conn, [root.path])
    assert _mcp(QueryService(conn, "UTC"))["figma"].cost == pytest.approx(TENTH)


def test_older_models_use_the_older_rate(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, model="claude-opus-4-6"),
                          extra_lines=_call(1, 2, text="x" * 36_000))  # 10_000 tokens at 3.6
    svc = service_for(root)
    m3 = svc._conn.execute("SELECT cost_input FROM requests WHERE message_id = 'm3'").fetchone()[0]
    assert _mcp(svc)["figma"].cost == pytest.approx(0.1 * m3)


def test_a_stream_that_changes_model_sizes_each_share_with_its_requests_own_rate(root, service_for):
    reqs = [req("m1", T.format(1), input=CTX), req("m3", T.format(3), input=CTX),
            req("m4", T.format(4), input=CTX, model="claude-opus-4-6")]
    root.write_transcript("p", "s1", reqs, extra_lines=_call(1, 2, text="x" * 36_000))
    svc = service_for(root)
    costs = dict(svc._conn.execute("SELECT message_id, cost_input FROM requests"))
    expected = 0.144 * costs["m3"] + (36_000 / 3.6 / CTX) * costs["m4"]
    assert _mcp(svc)["figma"].cost == pytest.approx(expected)


def test_only_results_of_mcp_calls_are_sized(root, service_for, monkeypatch):
    sized = []
    real = ingest._result_text
    monkeypatch.setattr(ingest, "_result_text", lambda c: sized.append(real(c)) or real(c))
    other = [tool_use_line(T.format(2), "bash1", "Bash"), mcp_result_line(T.format(2), "bash1", "y" * 100)]
    root.write_transcript("p", "s1", _reqs(1, 3), extra_lines=_call(1, 2) + other)
    assert _mcp(service_for(root))["figma"].requests == 1
    assert sized == [TEXT]


def test_streams_of_resolves_many_requests_in_one_query(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3))
    root.write_subagent_transcript("p", "s1", "a1", _reqs(5, 6), meta={"agentType": "Explore"})
    conn = service_for(root)._conn
    statements = []
    conn.set_trace_callback(statements.append)
    streams = ingest._streams_of(conn, {"m1", "m3", "m5", "m6", "nope"})
    conn.set_trace_callback(None)
    assert streams == {("s1", ""), ("s1", "a1")}
    assert len(statements) == 1


def test_streams_follow_the_transcript_not_the_records_session_id(root, service_for):
    """A resumed transcript's records carry the old sessionId; MCP cost still lands, and a clear
    (a new transcript) still starts a new Stream."""
    root.write_transcript("p", "s1", _reqs(1, 3, session_id="old"), extra_lines=_call(1, 2))
    root.write_transcript("p", "s2", _reqs(5, session_id="old"))
    row = _mcp(service_for(root))["figma"]
    assert (row.requests, row.cost) == (1, pytest.approx(TENTH))  # m3 only, not s2's m5


def test_mcp_amounts_are_estimates_marked_with_a_tilde_in_text_and_on_the_dashboard(root, configure):
    from claude_cost.query import QueryService
    from claude_cost.web import create_app
    root.write_transcript("p", "s1", _reqs(1, 3, 4), extra_lines=_call(1, 2))
    env = configure(root)
    out = io.StringIO()
    assert ingested_main(["extensions", "list", "--kind", "mcp"], env=env, now=NOW, out=out, err=io.StringIO()) == 0
    assert out.getvalue().splitlines()[1].split() == ["mcp", "figma", "~$0.08", "2", "6.7%", "1", "~$0.08"]
    out = io.StringIO()
    ingested_main(["extensions", "list", "--kind", "mcp", "--json"], env=env, now=NOW, out=out, err=io.StringIO())
    assert json.loads(out.getvalue())[0]["cost"] == pytest.approx(0.08)  # JSON stays a plain number
    cfg = cli.load_config(env)

    def factory():
        conn = store.connect(cfg.store_path)
        ingest.ingest(conn, cfg.data_roots)
        return QueryService(conn, cfg.timezone)
    client = create_app(factory, lambda: NOW).test_client()
    assert "~$0.08" in client.get("/?period=week").get_data(as_text=True)
    assert "~$0.08" in client.get("/explore?group=extension&date=2026-10-26..2026-10-30"
                                  ).get_data(as_text=True)
