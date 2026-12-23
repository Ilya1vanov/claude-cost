"""Seam: the query service after an ingest of written transcripts. An ingest with nothing or little
new does little work (#291): it does not open a transcript of unchanged size and writes Subagent
metadata only when it differs, with the same figures and Computed results as before.

Opus 5.5 output costs $20 per million tokens."""
import json
import re
from pathlib import Path

import pytest

from claude_cost import ingest, store
from claude_cost.query import QueryService
from claude_cost.session_filters import SessionFilters

from helpers import DataRoot, req
from test_detector_results import ran  # noqa: F401 (fixture: which detectors ran)


def money(x):
    return pytest.approx(x, abs=1e-6)


def out(message_id, tokens, hour=1):
    return req(message_id, f"2026-10-30T{hour:02d}:00:00Z", output=tokens)


@pytest.fixture
def roots(root, tmp_path):
    two = DataRoot(tmp_path / "two")
    root.write_transcript("p", "grows", [out("g1", 1_000_000)])
    root.write_transcript("p", "shrinks", [out("s1", 1_000_000), out("s2", 1_000_000)])
    root.write_transcript("p", "partial", [out("p1", 250_000)])
    two.write_transcript("p", "same", [out("u1", 100_000)])
    return root, two


@pytest.fixture
def conn(tmp_path):
    return store.connect(tmp_path / "store.sqlite")


def reader(conn):
    """A connection of its own, as a selection or filters narrow the one they are given."""
    return store.connect(Path(conn.execute("PRAGMA database_list").fetchone()[2]))


def run(conn, *roots):
    ingest.ingest(conn, [r.path for r in roots])


# (selected root, Sessions kept) of each way to read
READS = {"all": (None, None), "one": (0, None), "two": (1, None), "session": (None, ("grows", "same"))}


def sessions(conn, roots, read):
    selected, kept = READS[read]
    svc = QueryService(reader(conn), "UTC", roots=None if selected is None else [roots[selected].path],
                       filters=SessionFilters(sessions=kept))
    return [(s.session_id, s.cost, s.requests) for s in svc.session_summaries()]


def expected(roots, read, figures):
    selected, kept = READS[read]
    of_two = {"same"}
    return [(sid, money(cost), n) for sid, cost, n in figures
            if (selected is None or (sid in of_two) == (selected == 1)) and (kept is None or sid in kept)]


@pytest.mark.parametrize("read", READS)
def test_grown_shrunk_partial_and_unchanged_transcripts_give_these_figures(conn, roots, read):
    one, _ = roots
    run(conn, *roots)
    one.append_to_transcript("p", "grows", [out("g2", 500_000, 2)])
    one.write_transcript("p", "shrinks", [out("s3", 100_000, 3)])  # smaller: read afresh, rows stay
    line = json.dumps({"type": "assistant", "timestamp": "2026-10-30T02:00:00Z", "sessionId": "partial",
                       "message": {"id": "p2", "model": "claude-opus-5-5",
                                   "usage": {"input_tokens": 0, "output_tokens": 100_000}}})
    one.append_to_transcript("p", "partial", [], raw=line[:20])
    run(conn, *roots)
    # oldest first, then by id: all start at 01:00
    after = [("grows", 30.0, 2), ("partial", 5.0, 1), ("same", 2.0, 1), ("shrinks", 42.0, 3)]
    assert sessions(conn, roots, read) == expected(roots, read, after)
    one.append_to_transcript("p", "partial", [], raw=line[20:] + "\n")
    run(conn, *roots)
    run(conn, *roots)
    after[1] = ("partial", 7.0, 2)
    assert sessions(conn, roots, read) == expected(roots, read, after)


def test_a_transcript_emptied_and_then_rewritten_longer_is_read_from_its_start(conn, roots):
    one, _ = roots
    run(conn, *roots)
    [transcript] = one.path.glob("projects/p/shrinks.jsonl")
    transcript.write_text("")
    run(conn, *roots)
    one.write_transcript("p", "shrinks", [out(f"n{i}", 100_000, 3) for i in range(3)])  # longer than before
    run(conn, *roots)
    assert [s[1:] for s in sessions(conn, roots, "all") if s[0] == "shrinks"] == [(money(46.0), 5)]


def test_a_new_empty_transcript_is_recorded_and_read_once_it_grows(conn, roots):
    one, _ = roots
    run(conn, *roots)
    empty = one.write_transcript("p", "empty", [])
    empty.write_bytes(b"")
    run(conn, *roots)
    assert [tuple(r) for r in conn.execute("SELECT offset FROM ingest_files WHERE file_stem = 'empty'")] == [(0,)]
    one.append_to_transcript("p", "empty", [out("e1", 500_000)])
    run(conn, *roots)
    assert [s[1:] for s in sessions(conn, roots, "all") if s[0] == "empty"] == [(money(10.0), 1)]


# --- Subagent metadata ---

@pytest.fixture
def subagent(root, tmp_path):
    """A Subagent of `s1` whose metadata file is not written yet; `s2` under another root."""
    two = DataRoot(tmp_path / "two")
    root.write_transcript("p", "s1", [out("m1", 1_000_000)])
    root.write_subagent_transcript("p", "s1", "a1", [out("a1-1", 500_000, 2)])
    two.write_transcript("p", "s2", [out("n1", 100_000)])
    [transcript] = root.path.glob("projects/p/s1/subagents/agent-a1.jsonl")
    return (root, two), transcript.with_name("agent-a1.meta.json")


@pytest.mark.parametrize("read", ["all", "one", "session"])
def test_metadata_that_arrives_or_changes_later_is_picked_up(conn, subagent, read):
    roots, meta = subagent
    selected = [roots[0].path] if read == "one" else None

    def figures():
        svc = QueryService(reader(conn), "UTC", roots=selected)
        within = (QueryService(reader(conn), "UTC", filters=SessionFilters(sessions=("s1",)))
                  if read == "session" else None)
        [kind] = [s.agent_type for s in (within or svc).subagent_summaries()]
        [fork] = svc.findings(only=("fork-subagent",), within=within)
        return kind, fork.attributed, len(fork.requests)

    run(conn, *roots)
    assert figures() == (None, 0, 0)
    for metadata, want in (({"agentType": "fork", "isFork": True}, ("fork", money(10.0), 1)),
                           ({"agentType": "Explore"}, ("Explore", 0, 0))):
        meta.write_text(json.dumps(metadata))
        run(conn, *roots)
        assert figures() == want


def test_unchanged_metadata_writes_nothing(conn, subagent):
    roots, meta = subagent
    meta.write_text(json.dumps({"agentType": "Explore", "description": "look"}))
    run(conn, *roots)
    statements = []
    conn.set_trace_callback(statements.append)
    run(conn, *roots)
    assert [s for s in statements if re.match(r"\s*(INSERT|REPLACE|UPDATE|DELETE)\b.*subagent_files", s)] == []


# --- what an ingest reads and drops ---

@pytest.fixture
def opened(monkeypatch):
    """The names of the transcripts opened."""
    log = []
    real = Path.open

    def counted(self, *args, **kw):
        if self.suffix == ".jsonl":
            log.append(self.stem)
        return real(self, *args, **kw)

    monkeypatch.setattr(Path, "open", counted)
    return log


def test_only_a_transcript_of_another_size_is_opened(conn, roots, opened):
    one, _ = roots
    one.write_subagent_transcript("p", "grows", "a1", [out("a1-1", 1)])
    one.write_transcript("p", "empty", []).write_bytes(b"")
    run(conn, *roots)
    opened.clear()
    run(conn, *roots)
    assert opened == []
    one.append_to_transcript("p", "grows", [out("g2", 500_000, 2)])
    opened.clear()
    run(conn, *roots)
    assert opened == ["grows"]


@pytest.mark.parametrize("shrunk", [None, "", '{"type": "assist'])
def test_an_ingest_that_changes_nothing_keeps_the_computed_results(conn, roots, ran, shrunk):  # noqa: F811
    """Also after a transcript shrank to nothing, or to a partial line."""
    one, _ = roots
    run(conn, *roots)
    if shrunk is not None:
        [transcript] = one.path.glob("projects/p/shrinks.jsonl")
        transcript.write_text(shrunk)
        run(conn, *roots)
    QueryService(conn, "UTC").findings()
    ran.clear()
    run(conn, *roots)
    QueryService(conn, "UTC").findings()
    assert ran == []
