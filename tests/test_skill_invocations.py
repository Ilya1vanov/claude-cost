"""Seams: Skill invocations counted and top-skills spend through the query service (#162), the
`claude-cost skills` command, and the store migration that re-ingests to count them."""
import io
import json
import sqlite3
from datetime import date

import pytest

from claude_cost import cli, ingest, store
from claude_cost.query import Period, QueryService
from conftest import NOW
from helpers import ingested_main, caveat_line, meta_line, req, skill_body_line, slash_command_line

M = 1_000_000  # claude-opus-5-5 output: $20 per M
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
T = "2026-10-29T10:0{}:00Z"


def _top(svc, period=WEEK, limit=None):
    return {r.skill: r for r in svc.top_skills(period, limit)}


def test_a_skill_invoked_only_by_a_subagent_still_has_a_zero_cost_row(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(0), output=M, attribution_skill="big")])
    root.write_subagent_transcript("p", "s1", "ag1", [req("m2", T.format(1), output=M, skills=("quiet",))])
    rows = service_for(root).top_skills(WEEK)
    assert [r.skill for r in rows] == ["big", "quiet"]
    quiet = rows[1]
    assert (quiet.cost, quiet.requests, quiet.share, quiet.invocations, quiet.avg_per_invocation) == (
        0, 0, 0, 1, 0.0)


def test_a_skill_attributed_in_two_copies_of_a_request_keeps_the_first_copys(root, service_for):
    root.write_transcript("p", "a-first", [req("m1", T.format(0), output=M, attribution_skill="one")])
    root.write_transcript("p", "b-second", [req("m1", T.format(0), output=M, attribution_skill="two")])
    assert set(_top(service_for(root))) == {"one"}


def test_a_skill_call_in_the_main_stream_and_one_in_a_subagent_each_count_once(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(0), output=M, skills=("a",), attribution_skill="a")])
    root.write_subagent_transcript("p", "s1", "ag1", [
        req("m2", T.format(1), output=M, skills=("a",), attribution_skill="a")])
    assert _top(service_for(root))["a"].invocations == 2


def test_the_same_skill_called_twice_in_one_turn_counts_two(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", T.format(0), output=M, skills=("a",), attribution_skill="a"),
        req("m2", T.format(1), output=M, skills=("a",), attribution_skill="a")])
    assert _top(service_for(root))["a"].invocations == 2


def test_a_typed_skill_command_counts_and_a_builtin_command_does_not(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(2), output=M, attribution_skill="review")],
                          extra_lines=[
        slash_command_line("c1", T.format(0), "/review"), skill_body_line("b1", T.format(1), "c1"),
        caveat_line("k2", T.format(3)), slash_command_line("c2", T.format(3), "/model", "k2")])
    rows = _top(service_for(root))
    assert rows["review"].invocations == 1
    assert "model" not in rows and "/model" not in rows


def test_a_builtin_command_with_a_caveat_record_is_not_an_invocation(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(3), output=M, attribution_skill="a")], extra_lines=[
        caveat_line("k1", T.format(0)), slash_command_line("c1", T.format(0), "/model", "k1"),
        caveat_line("k2", T.format(1)), slash_command_line("c2", T.format(1), "/status", "k2"),
        meta_line("x3", T.format(2), "Another Claude session sent a message")])
    assert "model" not in _top(service_for(root)) and _top(service_for(root))["a"].invocations == 0
    assert set(service_for(root).skill_invocations(WEEK)) == set()


def test_a_bundled_skill_with_another_body_still_counts(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(2), output=M)], extra_lines=[
        slash_command_line("c1", T.format(0), "/init"),
        skill_body_line("b1", T.format(1), "c1", "Please analyze this codebase and create a CLAUDE.md")])
    assert service_for(root).skill_invocations(WEEK) == {"init": 1}


def test_later_records_sharing_a_compacts_promptid_do_not_confirm_it(root, service_for):
    def share(line):  # every later record carries the /compact's promptId, as in real transcripts
        rec = json.loads(line)
        rec["promptId"] = "p-c1"
        return json.dumps(rec)
    root.write_transcript("p", "s1", [req("m1", T.format(5), output=M, attribution_skill="impl")], extra_lines=[
        caveat_line("k1", T.format(0)), slash_command_line("c1", T.format(0), "/compact", "k1"),
        share(slash_command_line("c2", T.format(2), "/impl")),
        share(skill_body_line("b2", T.format(3), "c2")),
        share(meta_line("r1", T.format(4), "<system-reminder>note</system-reminder>", "b2"))])
    assert service_for(root).skill_invocations(WEEK) == {"impl": 1}


def test_a_typed_name_matching_two_plugins_keeps_the_bare_name(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", T.format(2), output=M, attribution_skill="one:review"),
        req("m2", T.format(3), output=M, attribution_skill="two:review")],
        extra_lines=[slash_command_line("c1", T.format(0), "/review"),
                     skill_body_line("b1", T.format(1), "c1")])
    assert service_for(root).skill_invocations(WEEK) == {"review": 1}


def test_a_typed_name_without_prefix_lands_on_the_plugin_qualified_row(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(2), output=M, attribution_skill="plug:review")],
                          extra_lines=[slash_command_line("c1", T.format(0), "/review"),
                                       skill_body_line("b1", T.format(1), "c1")])
    rows = _top(service_for(root))
    assert set(rows) == {"plug:review"}
    assert (rows["plug:review"].requests, rows["plug:review"].invocations) == (1, 1)


def test_a_typed_command_and_its_body_in_separate_ingests_still_count(root, tmp_path):
    f = root.write_transcript("p", "s1", [req("m1", T.format(2), output=M, attribution_skill="a")],
                              extra_lines=[slash_command_line("c1", T.format(0), "/a")])
    conn = store.connect(tmp_path / "s.sqlite")
    ingest.ingest(conn, [root.path])
    with f.open("a") as fh:
        fh.write(skill_body_line("b1", T.format(1), "c1") + "\n")
    ingest.ingest(conn, [root.path])
    assert _top(QueryService(conn, "UTC"))["a"].invocations == 1


def test_a_skill_with_cost_but_no_invocation_has_zero_and_no_average(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(0), output=M, attribution_skill="a")])
    row = _top(service_for(root))["a"]
    assert (row.invocations, row.avg_per_invocation) == (0, None)


def test_rows_carry_cost_requests_share_and_average_with_total_including_no_skill(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", T.format(0), output=M, skills=("a",), attribution_skill="b"),
        req("m2", T.format(1), output=M, attribution_skill="a"),
        req("m3", T.format(2), output=2 * M, attribution_skill="a"),
        req("m4", T.format(3), output=M)])  # no skill: $20 of $100 total
    row = _top(service_for(root))["a"]
    assert row.cost == pytest.approx(60)
    assert (row.requests, row.invocations) == (2, 1)
    assert row.share == pytest.approx(0.6)
    assert row.avg_per_invocation == pytest.approx(60)


def test_no_skill_is_left_out_rows_sort_by_cost_and_limit_applies(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", T.format(0), output=M, attribution_skill="small"),
        req("m2", T.format(1), output=3 * M, attribution_skill="big"),
        req("m3", T.format(2), output=2 * M, attribution_skill="mid"),
        req("m4", T.format(3), output=9 * M)])
    svc = service_for(root)
    assert [r.skill for r in svc.top_skills(WEEK)] == ["big", "mid", "small"]
    assert [r.skill for r in svc.top_skills(WEEK, 2)] == ["big", "mid"]


def test_only_the_periods_requests_and_invocations_count(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", "2026-10-20T10:00:00Z", output=M, skills=("a",), attribution_skill="a"),
        req("m2", T.format(0), output=M, attribution_skill="a")])
    row = _top(service_for(root))["a"]
    assert (row.requests, row.invocations) == (1, 0)


# --- CLI ---

def _run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(["extensions", "list", "--kind", "skill", *argv], env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def cenv(root, configure):
    root.write_transcript("p", "s1", [
        req("m1", T.format(0), output=M, skills=("big",), attribution_skill="big"),
        req("m2", T.format(1), output=3 * M, attribution_skill="big"),
        req("m3", T.format(2), output=M, attribution_skill="idle"),
        req("m4", T.format(3), output=M)])
    return configure(root)


def test_the_skill_list_prints_a_table_sorted_by_cost_with_a_dash_for_no_average(cenv):
    code, out, _ = _run(["--period", "week"], cenv)
    lines = out.splitlines()
    assert code == 0
    assert lines[0].split() == ["kind", "name", "cost", "requests", "share", "invocations", "avg/invocation"]
    assert lines[1].split() == ["skill", "big", "$80.00", "2", "66.7%", "1", "$80.00"]
    assert lines[2].split() == ["skill", "idle", "$20.00", "1", "16.7%", "0", "—"]
    assert len(lines) == 3  # "(no skill)" left out


def test_the_skill_list_top_limits_rows(cenv):
    _, out, _ = _run(["--period", "week", "--top", "1"], cenv)
    assert len(out.splitlines()) == 2


def test_the_skill_list_top_must_be_at_least_one(cenv):
    for bad in ("0", "-1"):
        with pytest.raises(SystemExit):
            _run(["--period", "week", "--top", bad], cenv)


def test_the_skill_list_json_has_every_field(cenv):
    code, out, _ = _run(["--period", "week", "--json"], cenv)
    assert code == 0
    rows = json.loads(out)
    assert rows[0] == {"kind": "skill", "name": "big", "cost": pytest.approx(80), "requests": 2,
                       "share": pytest.approx(2 / 3), "invocations": 1,
                       "avg_per_invocation": pytest.approx(80)}
    assert rows[1]["avg_per_invocation"] is None


# --- migration ---

def test_a_store_from_before_invocations_counts_them_at_the_next_ingest(root, tmp_path):
    root.write_transcript("p", "s1", [req("m1", T.format(2), output=M, attribution_skill="a")],
                          extra_lines=[slash_command_line("c1", T.format(0), "/a"),
                                       skill_body_line("b1", T.format(1), "c1")])
    db = tmp_path / "old.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)  # the previous shape: no commands table, schema version 4
    raw.executescript("DROP TABLE skill_commands; DELETE FROM meta WHERE key = 'skill_invocations';"
                      "PRAGMA user_version = 4;")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # migrates
    ingest.ingest(conn, [root.path])
    assert _top(QueryService(conn, "UTC"))["a"].invocations == 1


def test_a_store_with_wrongly_confirmed_builtins_is_corrected_at_the_next_ingest(root, tmp_path):
    root.write_transcript("p", "s1", [req("m1", T.format(2), output=M)], extra_lines=[
        caveat_line("k1", T.format(0)), slash_command_line("c1", T.format(0), "/model", "k1")])
    db = tmp_path / "old.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)  # the previous shape: version 5, the built-in wrongly confirmed
    raw.executescript("UPDATE skill_commands SET confirmed = 1; PRAGMA user_version = 5;"
                      "DELETE FROM meta WHERE key = 'skill_confirmation';")
    raw.commit()
    raw.close()
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    assert QueryService(conn, "UTC").skill_invocations(WEEK) == {}


def test_a_typed_name_that_is_itself_attributed_stays_bare(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", T.format(2), output=M, attribution_skill="review"),
        req("m2", T.format(3), output=M, attribution_skill="plug:review")],
        extra_lines=[slash_command_line("c1", T.format(0), "/review"),
                     skill_body_line("b1", T.format(1), "c1")])
    assert service_for(root).skill_invocations(WEEK) == {"review": 1}


def test_a_v6_store_keyed_by_promptid_is_rebuilt_and_counts_by_parent_link(root, tmp_path):
    root.write_transcript("p", "s1", [req("m1", T.format(5), output=M, attribution_skill="impl")], extra_lines=[
        caveat_line("k1", T.format(0)), slash_command_line("c1", T.format(0), "/compact", "k1"),
        slash_command_line("c2", T.format(2), "/impl"), skill_body_line("b2", T.format(3), "c2")])
    db = tmp_path / "old.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)  # the version-6 shape: keyed by promptId, /compact wrongly confirmed
    raw.executescript("DROP TABLE skill_commands; CREATE TABLE skill_commands (prompt_id TEXT PRIMARY KEY, "
                      "stem TEXT NOT NULL, ts_epoch REAL NOT NULL, name TEXT NOT NULL, "
                      "confirmed INTEGER NOT NULL DEFAULT 0);"
                      "INSERT INTO skill_commands VALUES ('p-c1', 's1', 0, 'compact', 1);"
                      "DELETE FROM meta WHERE key = 'skill_body_link'; PRAGMA user_version = 6;")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # migrates to the latest
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION == 19
    ingest.ingest(conn, [root.path])
    assert QueryService(conn, "UTC").skill_invocations(WEEK) == {"impl": 1}
