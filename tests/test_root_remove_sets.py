"""Seams: `plan_removal`, `root remove` and the query service after it: the removal works on sets
(#292)."""
import pytest

from claude_cost import cli, computed_results, ingest, pricing, store
from claude_cost.config import load_config
from claude_cost.query import QueryService
from claude_cost.root_ops import delete_root_data, plan_removal
from claude_cost.session_filters import SessionFilters

from conftest import NOW
from helpers import Advisor, DataRoot, instructions_line, req

TABLE = pricing.build_table(None)
OUT = 20e-6  # dollars per output token
K = 1_000  # output tokens of every Request and Advisor call here: $0.02


def ts(minute):
    return f"2026-10-29T01:{minute:02d}:00Z"


def plain(mid, minute, **kw):
    return req(mid, ts(minute), output=K, **kw)


def advised(mid, minute, **kw):
    return plain(mid, minute, advisor=Advisor(output=K), **kw)


@pytest.fixture
def two(tmp_path):
    """`a` alone holds `mine` (with a Subagent) and the fork's own Request; `b` alone holds `theirs`.
    Both hold the transcript `both` (owned by `a`, which alone also has `s3` in it), and `a`'s fork
    copies `o1` of `b`'s Session `bown` (owned by `b`). Every id with `adv` in the test has an
    Advisor call: own, Subagent's, shared owned by `a`, shared owned by `b`."""
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "mine", [plain("m1", 0), advised("adv-own", 1)])
    a.write_subagent_transcript("p", "mine", "x1", [advised("adv-sub", 2)], meta={"agentType": "Explore"})
    shared = [plain("s1", 10), advised("adv-s2", 11)]
    a.write_transcript("p", "both", [*shared, plain("s3", 12)])
    b.write_transcript("p", "both", shared)
    b.write_transcript("p", "bown", [advised("adv-o1", 20)])
    a.write_transcript("p", "fork", [advised("adv-o1", 20, session_id="bown"), plain("f1", 21)])
    b.write_transcript("p", "theirs", [plain("t1", 30)])
    return a, b


@pytest.fixture
def db(tmp_path, two):
    path = tmp_path / "store.sqlite"
    conn = store.connect(path)
    ingest.ingest(conn, [r.path for r in two], price_table=TABLE)
    conn.close()
    return path


def request_ids(db):
    conn = store.connect(db)
    out = {r[0] for r in conn.execute("SELECT message_id FROM requests")}
    conn.close()
    return out


def remove(db, root):
    conn = store.connect(db)
    delete_root_data(conn, root.path, TABLE)
    assert not conn.in_transaction
    conn.close()


def sessions(db, *selected, **kw):
    svc = QueryService(store.connect(db), "UTC", price_table=TABLE,
                       roots=[r.path for r in selected] or None, **kw)
    got = [(s.session_id, s.requests, s.subagent_requests, s.cost) for s in svc.session_summaries()]
    svc.close()
    return got


def want(*rows):
    """(Session, Requests with Advisor calls, of which the Subagent's): each costs K output tokens."""
    return [(sid, n, sub, pytest.approx(n * K * OUT, abs=1e-6)) for sid, n, sub in rows]


# removed root (index) -> what `sessions` gives for the other one
LEFT = {
    0: want(("both", 3, 0), ("bown", 2, 0), ("theirs", 1, 0)),
    1: want(("mine", 5, 2), ("both", 4, 0), ("fork", 3, 0)),  # `o1` moves to the fork that copied it
}


@pytest.mark.parametrize("gone", [0, 1])
def test_what_is_left_after_a_removal(db, two, gone):
    remove(db, two[gone])
    kept = two[1 - gone]
    assert sessions(db) == LEFT[gone]
    assert sessions(db, kept) == LEFT[gone]
    assert sessions(db, filters=SessionFilters(sessions=("both",))) == [r for r in LEFT[gone] if r[0] == "both"]


@pytest.mark.parametrize("gone, count", [(0, 7), (1, 1)])
def test_the_preview_counts_what_the_removal_deletes_and_writes_nothing(configure, db, two, gone, count):
    config = load_config(configure(*two))
    config.store_path.parent.mkdir(parents=True, exist_ok=True)
    config.store_path.write_bytes(db.read_bytes())
    stored = config.store_path.read_bytes()
    before = request_ids(config.store_path)
    assert plan_removal(config, config.store_path.parent, str(two[gone].path))[1] == count
    assert config.store_path.read_bytes() == stored
    remove(config.store_path, two[gone])
    assert len(before - request_ids(config.store_path)) == count


def test_a_removal_that_fails_part_way_changes_nothing(configure, two, monkeypatch):
    import io
    import sqlite3
    env = configure(*two)
    cli._ingest(load_config(env), NOW)
    config = load_config(env)

    def dump():
        conn = sqlite3.connect(config.store_path)
        out = list(conn.iterdump())
        conn.close()
        return out

    before = dump(), config.config_path.read_text()

    def boom(conn):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(computed_results, "clear", boom)  # the last step of the removal
    err = io.StringIO()
    assert cli.main(["root", "remove", "a", "--yes"], env=env, now=NOW, out=io.StringIO(), err=err) == 1
    assert "disk I/O error" in err.getvalue()
    assert (dump(), config.config_path.read_text()) == before


def queries_to_remove(tmp_path, transcripts):
    """Statements run (each row of an `executemany` counts) to remove a root of `transcripts`
    Sessions of 30 Requests with a Subagent and Startup items, beside one that stays."""
    a, b = DataRoot(tmp_path / f"a{transcripts}"), DataRoot(tmp_path / f"b{transcripts}")
    for i in range(transcripts):
        a.write_transcript("p", f"s{i}", [plain(f"r{i}-{n}", n) for n in range(30)],
                           extra_lines=[instructions_line(ts(0), {"/x/CLAUDE.md": "y" * 100})])
        a.write_subagent_transcript("p", f"s{i}", f"x{i}", [advised(f"sub{i}", 40)])
    b.write_transcript("p", "other", [plain("o1", 0)])
    conn = store.connect(tmp_path / f"{transcripts}.sqlite")
    ingest.ingest(conn, [a.path, b.path], price_table=TABLE)
    seen = []
    conn.set_trace_callback(seen.append)
    delete_root_data(conn, a.path, TABLE)
    conn.close()
    return len(seen)


def test_the_queries_do_not_grow_with_what_is_removed(tmp_path):
    assert queries_to_remove(tmp_path, 30) == queries_to_remove(tmp_path, 3)


def test_an_advisor_call_the_surviving_copy_lacks_goes_and_is_counted(tmp_path, configure):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "both", [advised("adv-s1", 0)])
    b.write_transcript("p", "both", [plain("adv-s1", 0)])
    env = configure(a, b)
    cli._ingest(load_config(env), NOW)
    config = load_config(env)
    before = request_ids(config.store_path)
    assert plan_removal(config, config.store_path.parent, str(a.path))[1] == 1
    remove(config.store_path, a)
    assert before - request_ids(config.store_path) == {"adv-s1#advisor-1"}


@pytest.mark.parametrize("copies", [
    pytest.param((("b", "p", plain), ("c", "p", advised)), id="two roots"),
    pytest.param((("b", "p", plain), ("b", "q", advised)), id="two transcripts of one root"),
])
def test_an_advisor_call_the_new_owner_lacks_is_counted_though_another_copy_has_it(tmp_path, configure, copies):
    roots = {name: DataRoot(tmp_path / name) for name in "abc"}
    roots["a"].write_transcript("p", "both", [advised("adv-s1", 0)])
    for name, project, line in copies:  # the first of them owns the Request once `a` is gone
        roots[name].write_transcript(project, "both", [line("adv-s1", 0)])
    env = configure(*(roots[n] for n in sorted({"a", *(c[0] for c in copies)})))
    cli._ingest(load_config(env), NOW)
    config = load_config(env)
    before = request_ids(config.store_path)
    assert plan_removal(config, config.store_path.parent, str(roots["a"].path))[1] == 1
    remove(config.store_path, roots["a"])
    assert before - request_ids(config.store_path) == {"adv-s1#advisor-1"}
