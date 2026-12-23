"""Seam 1: the number of queries behind a Timeline does not depend on its Subagents (#252)."""
import re

from helpers import prompt_line, req


def _session(root, subagents: int):
    root.write_transcript("p", "s1", [
        req("m1", "2026-10-30T01:00:10Z", output=100, text="launching"),
        req("m2", "2026-10-30T02:00:00Z", output=100, text="after"),
    ], extra_lines=[prompt_line("u1", "2026-10-30T01:00:00Z", "go")])
    for i in range(subagents):
        meta = {"agentType": "Explore", "description": f"agent {i}"}
        if i % 2:  # every other Subagent is nested under the one before it
            meta["parentAgentId"] = f"a{i - 1}"
        root.write_subagent_transcript("p", "s1", f"a{i}", [
            req(f"s{i}a", f"2026-10-30T01:{i % 50 + 1:02d}:00Z", output=100, text=f"one {i}"),
            req(f"s{i}b", f"2026-10-30T01:{i % 50 + 1:02d}:30Z", output=100, text=f"two {i}")],
            meta=meta)


def _queries(service, *args, **kw) -> list[str]:
    seen: list[str] = []
    service._conn.set_trace_callback(seen.append)
    try:
        service.session_timeline(*args, **kw)
    finally:
        service._conn.set_trace_callback(None)
    return seen


def test_the_queries_behind_a_timeline_do_not_grow_with_its_subagents(root, service_for):
    _session(root, 2)
    few = len(_queries(service_for(root), "s1", with_rows=True))
    _session(root, 12)  # the same Session, with ten more Subagents
    many = len(_queries(service_for(root), "s1", with_rows=True))
    assert many == few


def test_no_query_behind_a_timeline_scans_the_requests(root, service_for):
    _session(root, 6)
    service = service_for(root)
    service.graph  # loaded on first use, not part of the Timeline
    service.compact_thresholds()  # learned on the first read after a change, over every Request
    scans = []
    for sql in _queries(service, "s1", with_rows=True):
        if sql.lstrip().upper().startswith("SELECT"):
            plan = [r[3] for r in service._conn.execute("EXPLAIN QUERY PLAN " + sql)]
            scans += [step for step in plan if re.match(r"SCAN (requests|r)\b", step)]
    assert scans == []


def test_an_unknown_session_or_subagent_costs_one_query(root, service_for):
    _session(root, 2)
    service = service_for(root)
    service.graph
    assert len(_queries(service, "nope")) == 1
    assert len(_queries(service, "s1", "nope")) == 1
