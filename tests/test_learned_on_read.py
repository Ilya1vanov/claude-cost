"""Seams: the query service after an ingest and after `root remove`: the Compact analysis and the
Bare subagent context are learned by the first read that needs them and kept as Computed results
(#286)."""
import json
import sqlite3
import time

import pytest

from claude_cost import cache, compact, ingest, pricing, store
from claude_cost.query import QueryService
from claude_cost.root_ops import delete_root_data
from claude_cost.session_filters import SessionFilters

from helpers import DataRoot, req
from test_compact import _ramp_sessions
from test_root_findings import _runs
from test_subagent_opportunities import _wide

TABLE = pricing.build_table(None)


@pytest.fixture
def roots(root, tmp_path):
    """`one`: 20 compactions to 10K, web-fetch runs starting at 3.8K, a Wide subagent in `s1`, a
    900K Request in `big` and a Cold resume. `two`: compactions to 60K and runs starting at 8K."""
    one, two = root, DataRoot(tmp_path / "two")
    _ramp_sessions(one, 20, post=10_000, prefix="a")
    _ramp_sessions(two, 20, post=60_000, prefix="b")
    _runs(one, 20, 3_800, "a")
    _runs(two, 20, 8_000, "b")
    _wide(one)
    one.write_transcript("p", "cold", [req("first", "2026-10-30T10:00:00Z", write_1h=20_000),
                                       req("resume", "2026-10-30T13:00:00Z", write_1h=150_000)])
    one.write_transcript("p", "big", [req("big-1", "2026-10-30T10:00:00Z", cache_read=900_000)])
    return one, two


def ingested(path, *roots, **kw):
    conn = store.connect(path)
    ingest.ingest(conn, [r.path for r in roots], price_table=TABLE, **kw)
    conn.close()


@pytest.fixture
def db(tmp_path, roots):
    path = tmp_path / "store.sqlite"
    ingested(path, *roots)
    return path


def service(db, *selected, **kw):
    kw.setdefault("price_table", TABLE)
    return QueryService(store.connect(db), "UTC", roots=[r.path for r in selected] or None, **kw)


def money(x):
    return pytest.approx(x, abs=1e-6)


def threshold(svc):
    g = svc.compact_thresholds().global_
    return g.threshold, g.sample_size, g.post_tokens_p75


def found(svc, finding, within):
    [f] = svc.findings(only=(finding,), within=within)
    return f


def bare(svc, within=None):
    f = found(svc, "wide-subagent", within)
    return f.formula.split("bare context ")[1].split(")")[0] + ")", f.avoidable_high


def avoidable(svc, finding, message_id, within=None):
    f = found(svc, finding, within)
    return {r.message_id: r.avoidable for r in f.requests}[message_id]


# (selected root) -> the global Compact threshold, its sample and postTokens; the Bare subagent context;
# the 900K Request's reads above the threshold less one compaction ($28/M per post token)
CASES = {
    "all": (None, (280_000, 40, 60_000), (5_900, "web-fetch median, 40 runs"), 620_000 * 0.2e-6 - 1.68),
    "one": (0, (130_000, 20, 10_000), (3_800, "web-fetch median, 20 runs"), 770_000 * 0.2e-6 - 0.28),
    "two": (1, (280_000, 20, 60_000), (8_000, "web-fetch median, 20 runs"), None),
}


def wide(bare_context):
    """What `bare` gives for the Wide subagent: its 60K context over the bare one, written once at
    $4/M and read twice at $0.2/M."""
    tokens, source = bare_context
    return f"{tokens / 1000:.1f}K ({source})", money((60_000 - tokens) * 4.4e-6)


@pytest.mark.parametrize("case", CASES)
def test_the_learned_figures(db, roots, case):
    selected, want_threshold, want_bare, want_big = CASES[case]
    svc = service(db, *([] if selected is None else [roots[selected]]))
    assert threshold(svc) == want_threshold
    if case == "two":
        assert svc.finding("wide-subagent").requests == ()  # no Wide subagent there, so no context shown
        assert cache.bare_subagent_context(svc._conn, (str(roots[1].path),)).tokens == 8_000
        return
    assert bare(svc) == wide(want_bare)
    assert avoidable(svc, "oversized-context", "big-1") == money(want_big)


@pytest.mark.parametrize("case", ["all", "one"])
def test_under_a_session_filter_they_are_learned_from_the_whole_history(db, roots, case):
    """`s1` and `big` alone hold no compaction and no web-fetch run."""
    selected, _, want_bare, want_big = CASES[case]
    mine = [] if selected is None else [roots[selected]]
    within = service(db, *mine, filters=SessionFilters(sessions=("s1", "big")))
    svc = service(db, *mine)
    assert bare(svc, within) == wide(want_bare)
    assert avoidable(svc, "oversized-context", "big-1", within) == money(want_big)


def change(roots):
    """More compactions, deeper ones, and leaner web-fetch runs in `one`: 20 at 3.8K, 20 at 2K."""
    _ramp_sessions(roots[0], 40, post=40_000, prefix="c")
    _runs(roots[0], 20, 2_000, "z")


@pytest.mark.parametrize("selected", [False, True])
def test_the_first_read_after_a_change_learns_from_the_new_data(db, roots, selected):
    mine = [roots[0]] if selected else []
    read = lambda: (threshold(service(db, *mine)), bare(service(db, *mine))[0])
    before = read()
    change(roots)
    ingested(db, *roots)
    after = read()
    assert (before[0][1], after[0][1]) == ((20, 60) if selected else (40, 80))
    assert (before[1], after[1]) == (
        ("3.8K (web-fetch median, 20 runs)", "2.9K (web-fetch median, 40 runs)") if selected else
        ("5.9K (web-fetch median, 40 runs)", "3.8K (web-fetch median, 60 runs)"))


def test_removing_a_root_leaves_the_figures_of_what_is_left(db, roots):
    assert threshold(service(db)) == (280_000, 40, 60_000)
    conn = store.connect(db)
    delete_root_data(conn, roots[1].path, TABLE)
    conn.close()
    assert threshold(service(db)) == (130_000, 20, 10_000)
    assert bare(service(db))[0] == "3.8K (web-fetch median, 20 runs)"


def test_subagent_metadata_that_arrives_later_gives_a_newly_learned_context(db, roots):
    assert bare(service(db))[0] == "5.9K (web-fetch median, 40 runs)"
    for meta in roots[0].path.glob("projects/p/a-s*/subagents/*.meta.json"):
        meta.write_text(json.dumps({"agentType": "Explore"}))
    ingested(db, *roots)
    assert bare(service(db))[0] == "3.8K (Explore median, 20 runs)"


def test_figures_an_older_version_stored_are_never_read(db, roots):
    none = json.dumps({"models": [], "global": None, "own_costs": {}})
    key = json.dumps([pricing.fingerprint(TABLE), compact.MIN_SAMPLE, compact.STEP, compact.FORMAT])
    selection = json.dumps([str(roots[0].path)])
    conn = store.connect(db)
    with conn:
        conn.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [
            ("compact_key", key), ("compact_analysis", none),
            ("bare_subagent_context", '[1.0, "planted", 99]'),
            (f"scoped:compact:{key}:{selection}", none),
            (f"scoped:bare_subagent_context:{selection}", '[1.0, "planted", 99]')])
    conn.close()
    for mine in ([], [roots[0]]):
        assert threshold(service(db, *mine))[0] == (130_000 if mine else 280_000)
        assert bare(service(db, *mine))[0] == ("3.8K (web-fetch median, 20 runs)" if mine
                                               else "5.9K (web-fetch median, 40 runs)")


# --- when they are learned ---

@pytest.fixture
def learned(monkeypatch):
    """How often each figure was learned."""
    calls = {"compact": 0, "bare": 0, "median": 0}
    for name, owner, attr in (("compact", compact, "analyze"), ("bare", cache, "_learn_bare_subagent"),
                              ("median", cache, "_learn_median_first")):
        def counted(*a, _real=getattr(owner, attr), _name=name):
            calls[_name] += 1
            return _real(*a)
        monkeypatch.setattr(owner, attr, counted)
    return calls


def test_ingest_and_root_remove_learn_neither(tmp_path, roots, learned):
    db = tmp_path / "store.sqlite"
    ingested(db, *roots)
    change(roots)
    ingested(db, *roots)
    conn = store.connect(db)
    delete_root_data(conn, roots[1].path, TABLE)
    conn.close()
    assert (learned["compact"], learned["bare"]) == (0, 0)


@pytest.mark.parametrize("selected", [False, True])
def test_the_first_read_learns_and_later_reads_do_not(db, roots, learned, selected):
    mine = [roots[0]] if selected else []
    learned.update(dict.fromkeys(learned, 0))
    service(db, *mine).findings()
    once = dict(learned)
    assert (once["compact"], once["bare"]) == (1, 1) and once["median"] == (1 if selected else 0)
    svc = service(db, *mine)
    svc.findings(until=svc.first_request_day().replace(day=31))  # other results, the same figures
    svc.compact_thresholds()
    assert learned == once


def test_a_changed_price_or_compact_setting_learns_the_analysis_again(db, learned):
    service(db).compact_thresholds()
    service(db, thresholds={"cold_resume_idle_minutes": 90}).compact_thresholds()
    assert learned["compact"] == 1
    finer = service(db, thresholds={"compact_step": 5_000}).compact_thresholds()
    assert {c.threshold % 10_000 for c in finer.global_.curve} == {0, 5_000}
    service(db, thresholds={"compact_min_sample": 50}).compact_thresholds()
    service(db, price_table=pricing.build_table(
        {"claude-opus-5-5": {"input": 9.0, "output": 40.0}})).compact_thresholds()
    assert learned["compact"] == 4


@pytest.mark.parametrize("selected", [False, True])
def test_a_read_while_an_ingest_holds_the_lock_neither_fails_nor_waits(db, roots, selected):
    mine = [roots[0]] if selected else []
    svc = service(db, *mine)
    lock = sqlite3.connect(db, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    try:
        start = time.monotonic()
        assert threshold(svc)[0] == (130_000 if mine else 280_000)
        assert bare(svc)[0] == ("3.8K (web-fetch median, 20 runs)" if mine
                                else "5.9K (web-fetch median, 40 runs)")
        assert svc.finding("cold-resume").requests
        assert time.monotonic() - start < 2
    finally:
        lock.close()
