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
                     reminder_line, req, tool_use_line)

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
    drain = next(f for f in svc.findings() if f.id == "unused-startup-item")
    assert {k: explored[k] for k in rows} == pytest.approx(rows)
    assert drain.avoidable == pytest.approx(sum(rows.values()))


# --- the numbered marker ---

def _cli(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("stored, pending", [(None, True), ("0", True), ("1", True), ("2", False), ("10", False)])
def test_the_marker_is_a_number_compared_by_value(root, configure, stored, pending):
    _path(root, _story())
    env = configure(root)
    assert _cli(["ingest"], env)[0] == 0
    conn = store.connect(cli.load_config(env).store_path)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = 'transcripts_read'")
        if stored is not None:
            conn.execute("INSERT INTO meta VALUES ('transcripts_read', ?)", (stored,))
    code, out, err = _cli(["startup", "list"], env)
    if pending:
        assert (code, out) == (1, "") and "needs one re-read" in err
        assert _cli(["ingest"], env)[0] == 0 and _cli(["startup", "list"], env)[0] == 0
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


# --- a store the build before removals and boundaries were read left (f39240f) ---

def _old_build(db, root, monkeypatch, lines):
    """Read `lines` as that build did: no deferred removals or lines, no compact boundary for Startup
    items, so its rows are named after server removals alone and a first snapshot counts from the start."""
    deferred = startup_records._deferred
    _path(root, [line for line in lines if '"compact_boundary"' not in line])
    with monkeypatch.context() as m:
        m.setattr(startup_records, "_deferred", lambda att: deferred({**att, "removedNames": [], "addedLines": []}))
        conn = _read(db, root)
    with conn:
        conn.execute("DELETE FROM startup_items WHERE kind IN ('boundary', 'snapshot')")
        conn.execute("DELETE FROM meta WHERE key = 'transcripts_read'")
    return conn


def _updated(tmp_path, root, monkeypatch, lines, cut):
    """The figures after that build read the first `cut` lines and this one read the rest in two parts."""
    _old_build(tmp_path / "old.sqlite", root, monkeypatch, lines[:cut]).close()
    _path(root, lines[:cut])
    _read(tmp_path / "old.sqlite", root).close()  # the update reads again
    _path(root, lines)
    conn = _read(tmp_path / "old.sqlite", root)
    first = _figures(conn)[0]
    ingest.ingest(conn, [root.path], rebuild=True)
    assert _figures(conn)[0] == first
    return first


def _two_removals(first):
    """A server's instructions and deferred name removed 50 ms apart, `first` of the two before the
    other, then both announced again."""
    stamps = dict.fromkeys(("instructions", "name"), "2026-10-29T10:02:00.050Z")
    stamps[first] = "2026-10-29T10:02:00.000Z"
    removals = {"instructions": _instructed(2, "rm", removed=("Gone",), bodies={}, stamp=stamps["instructions"]),
                "name": _listed(2, removed=(MCP,), uuid="rm", stamp=stamps["name"])}
    return [_instructed(0), _listed(0, MCP), *_request(1, write_5m=30_000),
            removals[first], removals["name" if first == "instructions" else "instructions"], *_request(3, cache_read=30_000),
            _instructed(4, "back"), _listed(4, MCP, uuid="back"), *_request(5, write_5m=30_000),
            # then the tool alone is removed and announced again
            _listed(6, removed=(MCP,), uuid="alone"), _listed(7, MCP, uuid="third"), *_request(8, cache_read=30_000)]


@pytest.mark.parametrize("cut", range(1, len(_two_removals("name")) + 1))
@pytest.mark.parametrize("first", ["instructions", "name"])
def test_an_update_charges_a_return_after_two_removals_as_a_fresh_read_does(root, tmp_path, monkeypatch, first, cut):
    lines = _two_removals(first)
    _path(root, lines)
    whole = _figures(_read(tmp_path / "whole.sqlite", root))[0]
    assert _updated(tmp_path, root, monkeypatch, lines, cut) == whole


def _late_snapshot(compactions, first_tools=("mcp__Gone__up_front", "Read")):
    """A Stream whose first tools snapshot follows its compaction (or compactions)."""
    lines = [_instructed(0), _listed(0, MCP), *_request(1, write_5m=30_000)]
    for minute in compactions:
        lines += [_compacted(minute), _instructed(minute, "again"), _listed(minute, MCP, uuid="again"),
                  *_request(minute + 1, write_5m=30_000)]
    return lines + [_snapshot(8, *map(_tool, first_tools)), *_request(9, cache_read=30_000)]


@pytest.mark.parametrize("compactions", [(2,), (2, 4)], ids=["one", "two"])
def test_the_first_tools_snapshot_counts_from_the_streams_start_after_compactions_too(root, tmp_path, compactions):
    lines = _late_snapshot(compactions)
    snapshot = next(line for line in lines if '"prompt_snapshot"' in line)
    with_snapshot_first = [snapshot, *(line for line in lines if line != snapshot)]
    _path(root, lines)
    late = _figures(_read(tmp_path / "late.sqlite", root))[0]
    _path(root, with_snapshot_first)
    assert late == _figures(_read(tmp_path / "first.sqlite", root))[0]


@pytest.mark.parametrize("cut", range(1, len(_late_snapshot((2, 4))) + 1))
def test_an_update_agrees_with_a_fresh_read_on_a_late_first_snapshot(root, tmp_path, monkeypatch, cut):
    lines = _late_snapshot((2, 4))
    _path(root, lines)
    whole = _figures(_read(tmp_path / "whole.sqlite", root))[0]
    assert _updated(tmp_path, root, monkeypatch, lines, cut) == whole


def _returns_beside_its_definition():
    """A removed server whose text is still in the prompt returns as deferred names; then a compaction."""
    return [_instructed(0), _listed(0, MCP), *_request(1, write_5m=30_000), _snapshot(1, _tool(MCP)),
            _instructed(2, "rm", removed=("Gone",), bodies={}), _listed(2, removed=(MCP,), uuid="rm"),
            *_request(3, cache_read=30_000), _listed(4, MCP, uuid="back"), *_request(5, cache_read=30_000),
            _compacted(6), _listed(6, MCP, uuid="again"), *_request(7, write_5m=30_000)]


@pytest.mark.parametrize("cut", range(1, len(_returns_beside_its_definition()) + 1))
def test_an_update_agrees_with_a_fresh_read_on_a_return_beside_a_definition(root, tmp_path, monkeypatch, cut):
    lines = _returns_beside_its_definition()
    _path(root, lines)
    whole = _figures(_read(tmp_path / "whole.sqlite", root))[0]
    assert _updated(tmp_path, root, monkeypatch, lines, cut) == whole


def test_an_update_ends_a_removed_definition_at_a_replayed_boundary(root, tmp_path, monkeypatch):
    root.write_transcript("p", "a-first", [req("other", T.format(1), input=10)], extra_lines=[_compacted(4)])
    lines = [*_request(1, write_5m=30_000), _snapshot(1, _tool("mcp__Gone__tool")),
             _instructed(2, "rm", removed=("Gone",), bodies={}), _compacted(4), *_request(5, cache_read=30_000)]
    _path(root, lines)
    whole = _figures(_read(tmp_path / "whole.sqlite", root))[0]
    assert _updated(tmp_path, root, monkeypatch, lines, len(lines)) == whole


def _listed_again_after_a_removed_name():
    """A tool defined in full is removed, returns by name, and is announced again after a compaction."""
    return [*_request(1, write_5m=30_000), _snapshot(1, _tool(MCP)), _listed(2, removed=(MCP,)),
            _listed(4, MCP, uuid="back"), *_request(5, cache_read=30_000), _compacted(6),
            _listed(6, MCP, uuid="again"), *_request(7, write_5m=30_000)]


@pytest.mark.parametrize("cut", range(1, len(_listed_again_after_a_removed_name()) + 1))
def test_an_update_agrees_with_a_fresh_read_on_a_name_listed_again_after_its_removal(root, tmp_path, monkeypatch, cut):
    lines = _listed_again_after_a_removed_name()
    _path(root, lines)
    whole = _figures(_read(tmp_path / "whole.sqlite", root))[0]
    assert _updated(tmp_path, root, monkeypatch, lines, cut) == whole


# --- the deny rules, stored apart from the rest of the auto mode reminder (#268) ---

DENY = "Denied tool calls, as tool or tool(pattern):\n- AskUserQuestion\n- Bash(rm*)"
RULES = "i" * 2_800 + "\n\n" + DENY + "\n\n" + "b" * 2_800


def _rules(minute, text=RULES):
    return reminder_line(T.format(minute), "auto_mode_rules", text, uuid=f"am{minute}")


def _session():
    return [_rules(0), reminder_line(T.format(0), "session_context", "s" * 280), *_request(1, write_5m=30_000)]


def _parts(conn):
    row, = [r for r in QueryService(conn, "UTC").startup(WEEK).rows if r.kind == "reminders"]
    return {p.name: (p.tokens, round(p.cost, 12)) for p in row.parts}


def _whole_rules(db, root, monkeypatch):
    """A store as the build before this left it: the auto mode reminder in one row, no types in the
    segments, and an older marker."""
    with monkeypatch.context() as m:
        m.setattr(startup_records, "_reminder", lambda att: [startup_records.Item(
            "reminders", "reminders", att["type"], "rest", len(att["text"]), False)])
        conn = _read(db, root)
    with conn:
        conn.execute("UPDATE startup_segment_items SET sub = NULL")
        conn.execute("UPDATE meta SET value = '1' WHERE key = 'transcripts_read'")
    return conn


def test_an_update_replaces_the_whole_auto_mode_row(root, tmp_path, monkeypatch):
    _path(root, _session())
    fresh = _read(tmp_path / "fresh.sqlite", root)
    conn = _whole_rules(tmp_path / "old.sqlite", root, monkeypatch)
    total = _figures(conn)[0]
    assert ingest.pending_reread(conn)
    ingest.ingest(conn, [root.path])
    assert _figures(conn) == _figures(fresh) and _figures(conn)[0] == total
    assert _parts(conn) == _parts(fresh) and set(_parts(conn)) == {"auto_mode_rules", "deny_rules", "session_context"}
    ingest.ingest(conn, [root.path], rebuild=True)
    assert _figures(conn) == _figures(fresh)


def test_a_transcript_that_is_gone_keeps_its_whole_auto_mode_row(root, tmp_path, monkeypatch):
    path = _path(root, _session())
    conn = _whole_rules(tmp_path / "old.sqlite", root, monkeypatch)
    total = _figures(conn)[0]
    path.unlink()
    ingest.ingest(conn, [root.path])
    assert _figures(conn)[0] == total
    assert set(_parts(conn)) == {"auto_mode_rules", "session_context"}


@pytest.mark.parametrize("appended", [False, True], ids=["one batch", "appended"])
@pytest.mark.parametrize("first, later", [("i" * 500, RULES), (RULES, "i" * 500),
                                          (RULES, RULES.replace("rm*", "rm -rf*"))],
                         ids=["rules gain a deny list", "rules lose it", "rules change it"])
def test_only_a_streams_first_auto_mode_record_counts(root, tmp_path, first, later, appended):
    path = _path(root, [_rules(0, first), *_request(1, write_5m=30_000)])
    alone = _figures(_read(tmp_path / "alone.sqlite", root))[1]
    if appended:
        conn = _read(tmp_path / "s.sqlite", root)
    with path.open("a") as fh:
        fh.write(_rules(2, later) + "\n")
    if not appended:
        conn = store.connect(tmp_path / "s.sqlite")
    ingest.ingest(conn, [root.path])
    assert _figures(conn)[1] == alone
    ingest.ingest(conn, [root.path], rebuild=True)
    assert _figures(conn)[1] == alone


# --- a transcript that grew between the old build's last ingest and the update's first one ---

def _call(minute, tool):
    return tool_use_line(T.format(minute), f"call-{tool}", f"mcp__Gone__{tool}")


CALLED = tuple(f"mcp__Gone__{t}" for t in ("first", "second", "third"))


def _growing():
    """Calls of two tools and auto mode reminders, on both sides of a compaction."""
    return [_rules(0), reminder_line(T.format(0), "session_context", "s" * 280), _instructed(0),
            _listed(0, *CALLED), *_request(1, write_5m=30_000), _call(1, "first"), *_request(2, cache_read=30_000),
            _call(3, "second"), _compacted(4), _rules(4), _instructed(4, "again"), _listed(4, *CALLED, uuid="again"),
            *_request(5, write_5m=30_000), _call(6, "third"), _call(1, "first"), *_request(7, cache_read=30_000)]


def _updated_figures(conn):
    """The figures, the reminders' parts, each tool's figures and uses, and the stored calls."""
    rows = QueryService(conn, "UTC").startup(WEEK).rows
    tools = {t.name: (t.tokens, round(t.cost, 12), t.uses, t.last_used) for r in rows for t in r.tools}
    calls = sorted(tuple(r) for r in conn.execute("SELECT * FROM tool_uses"))
    requests = sorted(tuple(r) for r in conn.execute("SELECT message_id, cost_input FROM requests"))
    return _figures(conn), _parts(conn), tools, calls, requests


@pytest.mark.parametrize("cut", range(1, len(_growing())))
def test_an_update_of_a_grown_transcript_names_calls_and_splits_rules_once(root, tmp_path, monkeypatch, cut):
    lines = _growing()
    path = _path(root, lines)
    whole = _updated_figures(_read(tmp_path / "whole.sqlite", root))
    _path(root, lines[:cut])
    conn = _whole_rules(tmp_path / "old.sqlite", root, monkeypatch)
    with conn:  # and no tool names: the schema that build had
        conn.execute("ALTER TABLE tool_uses DROP COLUMN tool")
        conn.execute("PRAGMA user_version = 17")
    conn.close()
    with path.open("a") as fh:
        fh.write("".join(f"{line}\n" for line in lines[cut:]))
    conn = _read(tmp_path / "old.sqlite", root)
    assert _updated_figures(conn) == whole
    assert {"first", "second", "third"} <= set(whole[2]) and "deny_rules" in whole[1]
    ingest.ingest(conn, [root.path])
    ingest.ingest(conn, [root.path], rebuild=True)
    assert _updated_figures(conn) == whole
