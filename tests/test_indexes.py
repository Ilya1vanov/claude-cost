"""#293: transcripts are found by id, and copied Requests, through indexes; the figures stay."""
import sqlite3

import pytest

from claude_cost import ingest, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import QueryService
from claude_cost.session_filters import SessionFilters

from helpers import DataRoot, req

M = 1_000_000  # output tokens of every Request: $20

INDEXES = ("ingest_files_stem", "request_copies_copied")


def ts(hour):
    return f"2026-10-29T{hour:02d}:00:00Z"


def own(mid, hour, **kw):
    return req(mid, ts(hour), output=M, **kw)


@pytest.fixture
def two(tmp_path):
    """Each root holds a Session and a Fork of it that copied its first Requests: one in `a`, two
    in `b`, so the Fork point is its last copied Request."""
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "s1", [own("m1", 1), own("m2", 7)])
    a.write_transcript("p", "s9", [own("m1", 1, forked_from="s1"), own("m9", 8)])
    b.write_transcript("q", "t1", [own("n1", 2), own("n2", 3), own("n3", 9)])
    b.write_transcript("q", "t9", [own("n1", 2, forked_from="t1"), own("n2", 3, forked_from="t1"),
                                   own("n9", 10)])
    return a, b


def seen(tmp_path, two, timelines=True, **kw):
    """Per Session: (id, Parent session, link, Requests, cost), then the Fork points its Timeline
    shows, as hours: (the row's kind, the other Session, hour)."""
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [r.path for r in two])
    svc = QueryService(conn, "UTC", **kw)
    out = []
    for s in svc.session_summaries():
        marks = [(r.kind, getattr(r, "session_id", None) or r.parent_session_id, int(r.ts % 86400 // 3600))
                 for r in svc.session_timeline(s.session_id, with_rows=True).rows
                 if r.kind in ("forked_from", "child_session")] if timelines else []
        out.append(((s.session_id, s.parent_session_id, s.link_kind, s.requests, s.cost), marks))
    svc.close()
    return out


def session(sid, parent, requests, marks):
    return ((sid, parent, "fork" if parent else None, requests, pytest.approx(requests * 20.0, abs=1e-6)), marks)


A = [session("s1", None, 2, [("child_session", "s9", 1)]),
     session("s9", "s1", 1, [("forked_from", "s1", 1)])]
B = [session("t1", None, 3, [("child_session", "t9", 3)]),
     session("t9", "t1", 1, [("forked_from", "t1", 3)])]


def test_forks_and_fork_points_without_a_filter(tmp_path, two):
    assert seen(tmp_path, two) == [A[0], B[0], A[1], B[1]]  # by first own Request


@pytest.mark.parametrize("root, expected", [(0, A), (1, B)])
def test_forks_and_fork_points_in_a_data_root_selection(tmp_path, two, root, expected):
    assert seen(tmp_path, two, roots=[two[root].path]) == expected


def test_forks_and_fork_points_under_a_session_filter(tmp_path, two):
    """The Timeline takes no Session filters, so only the Session list is read."""
    got = seen(tmp_path, two, timelines=False, filters=SessionFilters(sessions=("t1", "t9")))
    assert got == [(row, []) for row, _ in B]


@pytest.mark.parametrize("selection, sonnet, opus", [
    ((None, None), 2, 1), ((0, None), 1, 0), ((1, None), 1, 1), ((None, ("s2",)), 1, 1)])
def test_an_invocation_counts_under_the_request_of_its_own_transcript(tmp_path, selection, sonnet, opus):
    """A Skill call belongs to the latest Request at or before it in its transcript, which the model
    filter shows."""
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "s1", [own("m1", 1), own("m2", 2, model="claude-sonnet-5", skills=("x",))])
    b.write_transcript("p", "s2", [own("n1", 1, model="claude-sonnet-5", skills=("x",)),
                                   own("n2", 2, skills=("x",))])
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [a.path, b.path])
    root, sessions = selection
    svc = QueryService(conn, "UTC", roots=None if root is None else [(a, b)[root].path],
                       filters=SessionFilters(sessions=sessions))

    def invocations(model):
        spec = ExploreSpec("extension", {"model": (model,)}, kinds=("skill",))
        return sum(r.invocations or 0 for r in svc.explore(spec).rows)

    assert (invocations("claude-sonnet-5"), invocations("claude-opus-5-5")) == (sonnet, opus)
    svc.close()


def index_sql(path):
    conn = sqlite3.connect(path)
    try:
        return dict(conn.execute(f"SELECT name, sql FROM sqlite_master WHERE name IN "
                                 f"({','.join('?' * len(INDEXES))})", INDEXES))
    finally:
        conn.close()


def make_v18_store(path):
    """The store as the previous release leaves it, with the rows it kept in `meta` (#286)."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN")
    for step in store.MIGRATIONS[:18]:
        step(conn)
    for key in ("compact_key", "compact_analysis", "bare_subagent_context", "scoped:x:y",
                "median_first_context"):
        conn.execute("INSERT INTO meta VALUES (?, '1')", (key,))
    conn.execute("PRAGMA user_version = 18")
    conn.execute("COMMIT")
    conn.close()
    return path


def meta_keys(path):
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT key FROM meta")}
    finally:
        conn.close()


def test_an_existing_store_gets_the_indexes_and_loses_the_unused_meta_rows(tmp_path):
    path = make_v18_store(tmp_path / "old.sqlite")
    store.connect(path).close()
    store.connect(tmp_path / "new.sqlite").close()
    assert set(index_sql(path)) == set(INDEXES)
    assert index_sql(path) == index_sql(tmp_path / "new.sqlite")
    assert meta_keys(path) == {"median_first_context", "startup_token_rates"}  # the latter from `_to_v17`


def test_a_failed_index_migration_leaves_the_store_unchanged(tmp_path, monkeypatch):
    path = make_v18_store(tmp_path / "old.sqlite")
    before = path.read_bytes()
    real = store.MIGRATIONS[18]

    def failing(conn):
        real(conn)  # applies its changes, then dies before the end
        raise RuntimeError("boom")
    monkeypatch.setattr(store, "MIGRATIONS", [*store.MIGRATIONS[:18], failing])
    monkeypatch.setattr(store, "LATEST_VERSION", 19)
    with pytest.raises(store.MigrationError, match="boom"):
        store.connect(path)
    assert path.read_bytes() == before
