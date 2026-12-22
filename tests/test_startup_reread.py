"""Seam: ingest and the query service: transcripts read again, in batches or after an update, give
the figures of one full read, and the numbered marker says when to read them again (#264)."""
import io
import json
from datetime import date

import pytest

from claude_cost import cli, ingest, startup, startup_records, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import Period, QueryService
from conftest import NOW
from helpers import (assistant_lines, compact_line, deferred_tools_line, mcp_listing_line, prompt_snapshot_line,
                     req)

T = "2026-10-29T10:{:02}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
BODY = {"Gone": "i" * 2_792}
MCP, BUILTIN, LATE = "mcp__Gone__" + "x" * 1_689, "B" * 1_700, "L" * 1_700


def _tool(name):
    return {"name": name, "description": "d" * 2_000}


def _request(minute, **usage):
    return [json.dumps(rec) for rec in assistant_lines(req(f"m{minute}", T.format(minute), **usage), "s1")]


def _listed(minute, *names, removed=(), uuid="d", stamp=None):
    return deferred_tools_line(stamp or T.format(minute), names, removed=removed, uuid=f"{uuid}{minute}")


def _instructed(minute, uuid="ml", removed=(), bodies=BODY, stamp=None):
    return mcp_listing_line(stamp or T.format(minute), bodies, uuid=f"{uuid}{minute}", removed=removed)


def _snapshot(minute, *tools):
    return prompt_snapshot_line(T.format(minute), tools=list(tools), uuid=f"ps{minute}")


def _compacted(minute):
    return compact_line(f"c{minute}", T.format(minute), 20_000, 5_000)


def _story():
    """One Stream, in file order, with removals, returns and two compactions."""
    return [
        _instructed(0), _listed(0, MCP, BUILTIN), *_request(1, write_5m=30_000),
        _snapshot(1, _tool("mcp__Gone__up_front"), _tool("Read")),
        _listed(2, removed=(BUILTIN,)), *_request(3, cache_read=30_000),
        _compacted(4),
        # stamped before the boundary it follows
        _instructed(4, "again", stamp="2026-10-29T10:03:59.800Z"),
        _listed(4, MCP, uuid="again", stamp="2026-10-29T10:03:59.800Z"),
        *_request(5, write_5m=30_000), _snapshot(5, _tool("mcp__Gone__up_front"), _tool("Read"), _tool("New")),
        _listed(6, LATE), _listed(7, removed=(MCP,)), _listed(8, MCP, uuid="back"), *_request(9, cache_read=30_000),
        _compacted(10), _listed(10, LATE, uuid="again"), *_request(11, write_5m=30_000), _snapshot(11),
        _snapshot(12, _tool("mcp__Gone__second")),
        *_request(12, cache_read=30_000),
    ]


def _path(root, lines):
    path = root.path / "projects" / "p" / "s1.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in lines))
    return path


def _figures(conn):
    """What `startup` shows, and the stored rows behind it."""
    report = QueryService(conn, "UTC").startup(WEEK)
    rows = sorted(tuple(r) for r in conn.execute("SELECT * FROM startup_items"))
    return {(r.kind, r.name): (r.tokens, round(r.cost, 12)) for r in report.rows}, rows


def _read(db, root, **kw):
    conn = store.connect(db)
    ingest.ingest(conn, [root.path], **kw)
    return conn


@pytest.mark.parametrize("cut", range(1, len(_story())))
def test_batches_split_anywhere_give_the_figures_of_one_full_read(root, tmp_path, cut):
    lines = _story()
    path = _path(root, lines)
    whole = _figures(_read(tmp_path / "whole.sqlite", root))
    _path(root, lines[:cut])
    _read(tmp_path / "split.sqlite", root).close()
    with path.open("a") as fh:
        fh.write("".join(f"{line}\n" for line in lines[cut:]))
    conn = _read(tmp_path / "split.sqlite", root)
    assert _figures(conn) == whole
    ingest.ingest(conn, [root.path], rebuild=True)  # everything read again
    assert _figures(conn) == whole


def _legacy(db, root, monkeypatch):
    """A store as the build before this left it: no boundary or snapshot notes, no marker of the
    reading, and parts announced after a boundary stored like the first ones."""
    with monkeypatch.context() as m:
        m.setattr(startup_records, "restarts", lambda kind, part: False)
        conn = _read(db, root)
    with conn:
        conn.execute("DELETE FROM startup_items WHERE kind IN ('boundary', 'snapshot') OR part LIKE 'removed%'")
        conn.execute("DELETE FROM meta WHERE key = 'transcripts_read'")
    return conn


def test_an_update_reads_again_and_charges_nothing_twice(root, tmp_path, monkeypatch):
    # an item first announced after a compaction, and one that returns after a server's removal,
    # are both already stored without their boundary
    _path(root, [
        _instructed(0), *_request(1, write_5m=30_000), _compacted(4),
        _instructed(4, "again"), _listed(6, LATE),
        _instructed(7, "rm", removed=("Gone",), bodies={}), _instructed(8, "back"), *_request(9, cache_read=30_000),
    ])
    whole = _figures(_read(tmp_path / "whole.sqlite", root))[0]
    conn = _legacy(tmp_path / "old.sqlite", root, monkeypatch)
    assert ingest.pending_reread(conn)
    ingest.ingest(conn, [root.path])
    assert _figures(conn)[0] == whole and not ingest.pending_reread(conn)


def test_an_update_adds_the_removals_once(root, tmp_path, monkeypatch):
    _path(root, _story())
    whole = _figures(_read(tmp_path / "whole.sqlite", root))[0]
    conn = _legacy(tmp_path / "old.sqlite", root, monkeypatch)
    ingest.ingest(conn, [root.path])
    first = _figures(conn)
    ingest.ingest(conn, [root.path])
    ingest.ingest(conn, [root.path], rebuild=True)
    assert first[0] == whole and _figures(conn) == first


def test_a_transcript_that_is_gone_keeps_its_figures_compactions_included(root, tmp_path, monkeypatch):
    root.write_transcript("q", "kept", [req("k", T.format(1), write_5m=30_000)], extra_lines=[_listed(0, LATE)])
    gone = root.write_transcript("p", "gone", [req("g1", T.format(1), write_5m=30_000),
                                               req("g2", T.format(5), cache_read=30_000)],
                                 extra_lines=[_instructed(0), _listed(0, BUILTIN), _compacted(4)])
    conn = _legacy(tmp_path / "old.sqlite", root, monkeypatch)
    with conn:
        startup.refresh(conn)
    before = _figures(conn)[0]
    gone.unlink()
    ingest.ingest(conn, [root.path])
    assert _figures(conn)[0] == before


def test_report_drain_and_explore_agree_over_compactions(root, service_for):
    _path(root, _story())
    svc = service_for(root)
    rows = {f"{r.kind}:{r.name}": r.cost for r in svc.startup(WEEK).rows}
    explored = {r.value: r.cost for r in svc.explore(ExploreSpec("startup_item", {})).rows}
    drain = next(f for f in svc.findings() if f.id == "unused-listing")
    assert {k: explored[k] for k in rows} == pytest.approx(rows)
    assert drain.avoidable == pytest.approx(sum(rows.values()))


# --- the numbered marker ---

def _cli(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("stored, pending", [(None, True), ("0", True), ("1", False), ("2", False), ("10", False)])
def test_the_marker_is_a_number_compared_by_value(root, configure, stored, pending):
    _path(root, _story())
    env = configure(root)
    assert _cli(["ingest"], env)[0] == 0
    conn = store.connect(cli.load_config(env).store_path)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = 'transcripts_read'")
        if stored is not None:
            conn.execute("INSERT INTO meta VALUES ('transcripts_read', ?)", (stored,))
    code, out, err = _cli(["startup"], env)
    if pending:
        assert (code, out) == (1, "") and "needs one re-read" in err
        assert _cli(["ingest"], env)[0] == 0 and _cli(["startup"], env)[0] == 0
    else:
        assert code == 0 and "re-read" not in err


def test_raising_the_marker_reads_again_once_whatever_was_read_before(root, tmp_path, monkeypatch):
    _path(root, _story())
    conn = _read(tmp_path / "s.sqlite", root)
    monkeypatch.setattr(ingest, "REREAD", ingest.REREAD + 1)
    assert ingest.pending_reread(conn)
    ingest.ingest(conn, [root.path])
    assert not ingest.pending_reread(conn)


def test_a_higher_marker_is_not_lowered(root, tmp_path):
    _path(root, _story())
    conn = _read(tmp_path / "s.sqlite", root)
    with conn:
        conn.execute("UPDATE meta SET value = '7' WHERE key = 'transcripts_read'")
    ingest.ingest(conn, [root.path])
    assert conn.execute("SELECT value FROM meta WHERE key = 'transcripts_read'").fetchone()[0] == "7"


def test_the_presence_markers_still_ask_for_a_reread(root, tmp_path):
    _path(root, _story())
    conn = _read(tmp_path / "s.sqlite", root)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = 'tool_calls'")
    assert ingest.pending_reread(conn)
