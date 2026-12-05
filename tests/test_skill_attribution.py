"""Seam 1: a request's Skill is the `attributionSkill` Claude Code recorded (ADR-0010), through the
query service; and the store migration that re-ingests so past Periods get it."""
import sqlite3

import pytest

from claude_cost import ingest, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import QueryService

from helpers import req

M = 1_000_000  # claude-opus-5-5 output: $20 per M


def _rows(svc):
    """Explore by Extension, Skills only: rows by skill name, the `skill:` prefix dropped."""
    spec = ExploreSpec("extension", {}, kinds=("skill",))
    return {r.value.removeprefix("skill:"): r for r in svc.explore(spec).rows}


def test_a_request_groups_under_its_recorded_skill_only_even_when_it_calls_another(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", "2026-10-29T10:00:00Z", output=M, attribution_skill="x", skills=("y",))])
    rows = _rows(service_for(root))
    assert {k for k, r in rows.items() if r.requests} == {"x"}  # y is only invoked: no cost on it
    assert rows["x"].requests == 1


def test_the_calling_request_counts_toward_the_earlier_skill_and_later_ones_toward_the_new(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", "2026-10-29T10:00:00Z", output=M, attribution_skill="a", skills=("b",)),
        req("m2", "2026-10-29T10:01:00Z", output=M, attribution_skill="b"),
        req("m3", "2026-10-29T10:02:00Z", output=M, attribution_skill="b")])
    rows = _rows(service_for(root))
    assert (rows["a"].requests, rows["b"].requests) == (1, 2)


def test_a_request_without_attribution_is_no_skill_with_no_fallback_from_skill_calls(root, service_for):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:00:00Z", output=M, skills=("tdd",))])
    rows = _rows(service_for(root))
    assert {k for k, r in rows.items() if r.requests} == {"(none)"}


def test_subagent_requests_group_under_their_recorded_skill(root, service_for):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:00:00Z", output=M, attribution_skill="a")])
    root.write_subagent_transcript("p", "s1", "ag1", [
        req("m2", "2026-10-29T10:01:00Z", output=M, attribution_skill="a")], meta={"agentType": "Explore"})
    assert _rows(service_for(root))["a"].requests == 2


def test_skill_rows_add_up_to_total_and_filtering_counts_each_request_once(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", "2026-10-29T10:00:00Z", output=M, attribution_skill="a", skills=("b", "c")),
        req("m2", "2026-10-29T10:01:00Z", output=M, attribution_skill="b"),
        req("m3", "2026-10-29T10:02:00Z", output=M)])
    svc = service_for(root)
    res = svc.explore(ExploreSpec("extension", {}, kinds=("skill",)))
    assert not res.overlapping
    assert sum(r.cost for r in res.rows) == pytest.approx(res.total_cost)
    assert sum(r.requests for r in res.rows) == res.total_requests == 3
    skills = ("skill",)
    assert svc.explore(ExploreSpec("model", {"extension": ("skill:a",)}, kinds=skills)).total_requests == 1
    assert svc.explore(ExploreSpec("model", {"extension": ("(none)",)}, kinds=skills)).total_requests == 1


def test_a_store_from_before_skill_attribution_gets_it_at_the_next_ingest(root, tmp_path):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:00:00Z", output=M, attribution_skill="a")])
    db = tmp_path / "old.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    conn.close()
    raw = sqlite3.connect(db)  # the previous shape: no attribution table, schema version 3
    raw.executescript("DROP TABLE request_attribution; DELETE FROM meta WHERE key = 'skill_attribution';"
                      "PRAGMA user_version = 3;")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # migrates
    ingest.ingest(conn, [root.path])
    assert _rows(QueryService(conn, "UTC"))["a"].requests == 1
