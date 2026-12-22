"""Seam: the query service and `claude-cost startup`: a removed MCP server's text stays in the
prompt, and is charged, until the Stream's next compaction (#263, ADR-0015)."""
import io
import json
import sqlite3
from datetime import date

import pytest

from claude_cost import ingest, startup, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import Period, QueryService
from conftest import NOW
from helpers import compact_line, deferred_tools_line, ingested_main, mcp_listing_line, req

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
WRITE, READ = 5e-6, 2e-7  # opus-5-5 per token: 5m write, cache read
BODY = {"Gone": "i" * 2_792}  # with its "## Gone\n" head 2_800 characters: 1_000 tokens


def _added(minute, uuid="ml"):
    return mcp_listing_line(T.format(minute), BODY, uuid=uuid)


def _removed(minute, uuid="rm"):
    return mcp_listing_line(T.format(minute), {}, removed=("Gone",), uuid=uuid)


def _compacted(minute, uuid="c1"):
    return compact_line(uuid, T.format(minute), 20_000, 5_000)


def _reqs(*minutes, prefix="m"):
    """A first Request that writes the prompt, then Requests that read all of it."""
    first, *rest = minutes
    return [req(f"{prefix}{first}", T.format(first), write_5m=12_000),
            *(req(f"{prefix}{m}", T.format(m), cache_read=12_000) for m in rest)]


def _gone(root, service_for):
    return service_for(root).startup(WEEK)


def _cost(reads):
    """One write of the server's 1_000 tokens, then `reads` reads of them."""
    return pytest.approx(1_000 * WRITE + reads * 1_000 * READ)


def test_startup_list_counts_a_removed_server_until_the_next_compaction(root, configure):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7),
                          extra_lines=[_added(0), _removed(4), _compacted(6)])
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(["startup", "list", "--json"], env=configure(root), now=NOW, out=out, err=err)
    (item,) = json.loads(out.getvalue())["items"]
    assert code == 0
    assert (item["name"], item["est_tokens"], item["est_cost"]) == ("gone", 1_000, _cost(reads=2))


def test_a_removed_server_counts_to_the_end_of_a_stream_without_a_compaction(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5), extra_lines=[_added(0), _removed(4)])
    (row,) = _gone(root, service_for).rows
    assert row.cost == _cost(reads=2)  # 10:05 came after the removal, the text is still sent


def test_a_removed_server_counts_until_the_next_compaction(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5, 7),
                          extra_lines=[_added(0), _removed(4), _compacted(6)])
    (row,) = _gone(root, service_for).rows
    assert row.cost == _cost(reads=2)  # 10:07 was rebuilt without it


def test_a_compaction_before_the_removal_does_not_end_the_server(root, service_for):
    root.write_transcript("p", "s1", _reqs(1, 3, 5),
                          extra_lines=[_added(0), _compacted(2), _added(2, "again"), _removed(4)])
    (row,) = _gone(root, service_for).rows
    assert row.cost == _cost(reads=2)


def test_a_compaction_read_by_a_later_ingest_ends_the_removed_server(root, service_for):
    path = root.write_transcript("p", "s1", _reqs(1, 3, 5, 7), extra_lines=[_added(0), _removed(4)])
    assert _gone(root, service_for).rows[0].cost == _cost(reads=3)
    with path.open("a") as fh:
        fh.write(_compacted(6) + "\n")  # nothing else is new: no Request, no item
    assert _gone(root, service_for).rows[0].cost == _cost(reads=2)


@pytest.mark.parametrize("where, reads", [("sub", 2), ("main", 3)])
def test_a_subagents_server_ends_at_the_subagents_own_compaction(root, service_for, where, reads):
    lines = [_added(0), _removed(4)]
    root.write_transcript("p", "s1", [req("main", T.format(1), input=10)],
                          extra_lines=[_compacted(6, "cm")] if where == "main" else [])
    root.write_subagent_transcript(
        "p", "s1", "a1", _reqs(1, 3, 5, 7), meta={"agentType": "Explore"},
        extra_lines=lines + ([_compacted(6, "cs")] if where == "sub" else []))
    (row,) = _gone(root, service_for).rows
    assert row.cost == _cost(reads)


TOOL = "mcp__Gone__" + "a_tool_name" * 3


def _returning(root, *, back, compact, listed=()):
    """The server is loaded at 10:00, removed at 10:04, listed again at `back`; `listed` are the
    Requests after the first one. The compaction at `compact` announces the server again, so
    the boundary comes first in the file when `back` is that announcement."""
    def announced(ts, uuid):
        return [mcp_listing_line(ts, BODY, uuid=uuid), deferred_tools_line(ts, (TOOL,), uuid=f"d-{uuid}")]
    boundary = [compact_line("c1", compact, 20_000, 5_000)]
    early = back < compact and back != "2026-10-29T10:05:59.800Z"  # stamped before it, written after
    lines = [_added(0), deferred_tools_line(T.format(0), (TOOL,), uuid="d1"), _removed(4)]
    lines += announced(back, "back") + boundary + announced(compact, "again") if early \
        else boundary + announced(back, "back")
    root.write_transcript("p", "s1", _reqs(1, *listed), extra_lines=lines)


def _one_copy(report):
    """(item tokens, instructions tokens, tool tokens, tokens per start) are those of one copy."""
    (row,) = report.rows
    name = len(TOOL) / 1.7  # deferred names have their own rate
    assert (row.instructions.tokens, row.tools[0].tokens) == (1_000, round(name))
    assert row.tokens == report.main_tokens_median == round(1_000 + name)
    return row, (1_000 + name)


def test_a_server_that_returns_before_the_compaction_is_charged_for_both_copies(root, service_for):
    _returning(root, back=T.format(6), compact=T.format(8), listed=(3, 5, 7, 9))
    row, tokens = _one_copy(service_for(root).startup(WEEK))
    # read once each at 10:03, 10:05 and 10:09, twice at 10:07, when both copies were in the prompt
    assert row.cost == pytest.approx(tokens * WRITE + 5 * tokens * READ)


@pytest.mark.parametrize("back", ["2026-10-29T10:07:00Z",  # connected again later
                                  "2026-10-29T10:05:59.800Z"])  # re-announced by the compaction,
def test_a_server_that_returns_after_the_compaction_is_charged_once(root, service_for, back):
    _returning(root, back=back, compact="2026-10-29T10:06:00Z", listed=(5, 8, 9))  # stamped before it
    row, tokens = _one_copy(service_for(root).startup(WEEK))
    assert row.cost == pytest.approx(tokens * WRITE + 3 * tokens * READ)  # read at 10:05, 10:08, 10:09


def test_report_drain_and_explore_agree_on_a_server_charged_twice(root, service_for):
    _returning(root, back=T.format(6), compact=T.format(8), listed=(3, 5, 7, 9))
    svc = service_for(root)
    cost = svc.startup(WEEK).rows[0].cost
    drain = next(f for f in svc.findings() if f.id == "unused-startup-item")
    assert drain.avoidable == pytest.approx(cost)
    explored = {r.value: r for r in svc.explore(ExploreSpec("startup_item", {})).rows}["mcp:gone"]
    assert (explored.cost, explored.requests) == (pytest.approx(cost), 5)


def _ends_at_removal(loaded, removals, compactions):
    return min((t for t in removals if t > loaded), default=float("inf"))


def test_an_update_from_version_16_applies_the_rule_with_no_transcript(root, tmp_path, monkeypatch):
    path = root.write_transcript("p", "s1", _reqs(1, 3, 5, 7),
                                 extra_lines=[_added(0), _removed(4), _compacted(6)])
    db = tmp_path / "old.sqlite"
    with monkeypatch.context() as m:  # a store as the earlier build left it: the part ends at its removal
        m.setattr(startup, "_end", _ends_at_removal)
        conn = store.connect(db)
        ingest.ingest(conn, [root.path])
        assert QueryService(conn, "UTC").startup(WEEK).rows[0].cost == _cost(reads=1)  # also kept as a computed result
        conn.close()
    path.unlink()
    raw = sqlite3.connect(db)
    raw.execute("PRAGMA user_version = 16")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # no ingest: reads never ingest
    assert QueryService(conn, "UTC").startup(WEEK).rows[0].cost == _cost(reads=2)
    assert not ingest.pending_reread(conn)
