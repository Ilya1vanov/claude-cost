"""Seams: computed results (ADR-0019, #236): the slowest queries are stored, served again while
the data and the settings are the same, and never served stale."""
import io
import json
import pickle
import sqlite3
import time
from dataclasses import replace
from datetime import date

import pytest

from claude_cost import cli, computed_results, findings, ingest, pricing, root_ops, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import Period, QueryService
from conftest import NOW
from test_progress import Ticking
from helpers import DataRoot, DesktopStore, compact_line, prompt_snapshot_line, req

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
STARTUP = ExploreSpec("startup_item")
DETECTORS = len(findings.all_findings())  # each keeps a result of its own
LEARNED = 1  # the Compact analysis, which Oversized context asks for, keeps one too


def _seed(root, session="s1", extra=()):
    root.write_transcript("p", session, [
        req(f"{session}-m1", T.format(1), write_5m=12_000, output=1_000),
        req(f"{session}-m2", T.format(2), cache_read=12_000, input=50),
        req(f"{session}-c0", "2026-10-30T07:00:00Z", write_1h=20_000),
        req(f"{session}-c1", "2026-10-30T10:00:00Z", write_1h=110_000)],
        extra_lines=[prompt_snapshot_line(T.format(0), system=("x" * 28_000,)), *extra])


@pytest.fixture
def db(tmp_path):
    return tmp_path / "store.sqlite"


@pytest.fixture
def ran(monkeypatch):
    """Which detectors ran, by id: a counting detector in the detector list."""
    log = []
    defs = [replace(d, detect=lambda ctx, d=d: log.append(d.id) or d.detect(ctx)) for d in findings.all_findings()]
    monkeypatch.setattr(findings, "all_findings", lambda: defs)
    return log


def ingest_into(db, root, **kw):
    conn = store.connect(db)
    try:
        return ingest.ingest(conn, [root.path], **kw)
    finally:
        conn.close()


def service(db, **kw):
    kw.setdefault("timezone", "UTC")
    return QueryService(store.connect(db), **kw)


def rows(db):
    c = sqlite3.connect(db)
    try:
        return c.execute("SELECT key, stamp, size FROM computed_results ORDER BY key").fetchall()
    finally:
        c.close()


def stamp(db):
    c = sqlite3.connect(db)
    try:
        return c.execute("SELECT stamp FROM computed_results_stamp").fetchone()[0]
    finally:
        c.close()


def warm(db):
    svc = service(db)
    svc.findings()
    svc.startup(WEEK)
    svc.explore(STARTUP)
    svc.close()
    assert len(rows(db)) == DETECTORS + LEARNED + 2  # and the Startup report, and Explore


# --- hits ---

def test_a_second_identical_query_runs_no_detector(root, db, ran):
    _seed(root)
    ingest_into(db, root)
    svc = service(db)
    first = svc.findings()
    assert ran
    ran.clear()
    assert service(db).findings() == first
    assert ran == []
    assert service(db).finding("cold-resume") == first[0]
    assert ran == []  # the list kept it


def test_the_cached_result_equals_the_fresh_one_types_included(root, db):
    _seed(root)
    ingest_into(db, root)
    fresh = [service(db).findings(), service(db).startup(WEEK), service(db).explore(STARTUP)]
    again = [service(db).findings(), service(db).startup(WEEK), service(db).explore(STARTUP)]
    assert len(rows(db)) == DETECTORS + LEARNED + 2
    assert again == fresh
    for a, b in zip(fresh, again):
        assert type(a) is type(b)
    assert all(type(f.sessions) is tuple and type(f.requests) is tuple for f in again[0])
    assert type(again[1].rows) is list and type(again[1].unaccounted) is tuple
    assert type(again[2].rows) is tuple


def test_every_type_a_result_holds_survives_the_round_trip():
    from claude_cost.explore import ExploreRow
    value = [ExploreRow("a", 1.5, 2, 0.5, None, None, (("r", float("inf"), 1),)),
             {"k": (1, date(2026, 1, 2)), 3: None}, {1, 2}, frozenset({"x"}), True, 2, 2.0, "s"]
    back = computed_results.decode(computed_results.encode(value))
    assert back == value and [type(x) for x in back] == [type(x) for x in value]
    assert type(back[0].by_root) is tuple and type(back[1]["k"]) is tuple and type(back[0].by_root[0][1]) is float
    with pytest.raises(TypeError):
        computed_results.encode(object())


def test_an_unreadable_stored_result_is_a_miss(root, db, ran):
    _seed(root)
    ingest_into(db, root)
    first = service(db).findings()
    c = sqlite3.connect(db)
    c.execute("UPDATE computed_results SET value = ?", (pickle.dumps(first),))  # not JSON
    c.commit()
    ran.clear()
    assert service(db).findings() == first and ran  # computed again, and the row is replaced
    ran.clear()
    assert service(db).findings() == first and ran == []
    c.execute("UPDATE computed_results SET value = ?", (json.dumps({"C": "os:system", "v": ["x"]}).encode(),))
    c.commit()
    c.close()
    assert service(db).findings() == first  # a class outside the package is never built


def test_a_store_with_no_table_still_answers(root, db):
    _seed(root)
    ingest_into(db, root)
    c = sqlite3.connect(db)
    c.execute("DROP TABLE computed_results")
    c.commit()
    c.close()
    assert service(db).findings()


# --- the key ---

def test_a_changed_setting_misses_and_top_n_and_spotlights_do_not(root, db, ran):
    _seed(root)
    ingest_into(db, root)
    svc = service(db)
    svc.findings()
    ran.clear()
    svc.top_findings("week", NOW, top_n=3)
    assert ran  # top_findings reads findings over its own Period
    ran.clear()
    svc.top_findings("week", NOW, top_n=1)
    service(db, key_pattern="[A-Z]+-[0-9]+").top_findings("week", NOW, top_n=7)
    assert ran == []
    before = rows(db)
    svc.create_spotlight("mine", [])
    svc.spotlights()
    assert rows(db) == before
    service(db).findings()
    assert ran == []
    for kw in ({"thresholds": {"cold_resume_idle_minutes": 7}}, {"compare_model": "claude-sonnet-4-5"},
               {"price_table": pricing.build_table({"claude-opus-5-5": {"input": 1, "output": 2}})},
               {"timezone": "Asia/Tokyo"}):
        ran.clear()
        service(db, **kw).findings()
        assert ran, kw


def test_equal_queries_with_other_spelling_share_a_result(root, db, ran):
    _seed(root)
    ingest_into(db, root)
    default = findings.all_thresholds()["cold_resume_idle_minutes"].default
    service(db).findings()
    ran.clear()
    service(db, thresholds={"cold_resume_idle_minutes": default}).findings(None, None)
    service(db).startup(WEEK, ("tool", "system"))
    ran.clear()
    svc = service(db)
    a = svc.startup(WEEK, ("system", "tool"))
    assert ran == [] and a == svc.startup(WEEK, ("tool", "system", "system"))
    assert len(rows(db)) == DETECTORS + LEARNED + 1
    from claude_cost import startup
    assert svc.startup(WEEK, startup.KINDS) == svc.startup(WEEK)
    assert len(rows(db)) == DETECTORS + LEARNED + 2


def test_without_a_timezone_the_systems_zone_is_in_the_key(root, db, ran, monkeypatch):
    _seed(root)
    ingest_into(db, root)
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        service(db, timezone=None).findings()
        ran.clear()
        service(db, timezone=None).findings()
        assert ran == []
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        service(db, timezone=None).findings()
        assert ran
        assert len(rows(db)) == 2 * DETECTORS + LEARNED  # no zone shapes the Compact analysis
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_a_new_claude_cost_version_misses(root, db, ran, monkeypatch):
    _seed(root)
    ingest_into(db, root)
    service(db).findings()
    ran.clear()
    monkeypatch.setattr(computed_results.metadata, "version", lambda name: "99.0.0")
    service(db).findings()
    assert ran


def test_a_new_day_with_a_period_by_date_does_not_matter_but_a_new_period_misses(root, db, ran):
    _seed(root)
    ingest_into(db, root)
    svc = service(db)
    svc.top_findings("week", NOW)
    ran.clear()
    svc.top_findings("week", NOW.replace(hour=23))  # the same week
    assert ran == []
    svc.top_findings("week", NOW.replace(day=29, month=11))  # another one
    assert ran


# --- what clears ---

def test_an_ingest_that_adds_a_transcript_clears_and_the_next_query_includes_it(root, db, ran):
    _seed(root)
    ingest_into(db, root)
    before = service(db).findings()
    s = stamp(db)
    _seed(root, "s2")
    ingest_into(db, root)
    assert rows(db) == [] and stamp(db) > s
    after = service(db).findings()
    assert sum(f.attributed for f in after) > sum(f.attributed for f in before)


def test_an_ingest_that_changes_nothing_leaves_the_table_alone(root, db):
    _seed(root)
    ingest_into(db, root)
    warm(db)
    s, snapshot = stamp(db), rows(db)
    ingest_into(db, root)
    ingest_into(db, root)
    assert stamp(db) == s and rows(db) == snapshot


def test_rebuild_clears(root, db):
    _seed(root)
    ingest_into(db, root)
    warm(db)
    ingest_into(db, root, rebuild=True)
    assert rows(db) == []


def test_a_new_root_order_clears(root, db, tmp_path):
    other = DataRoot(tmp_path / "other")
    _seed(root)
    _seed(other, "s2")
    conn = store.connect(db)
    ingest.ingest(conn, [root.path, other.path])
    conn.close()
    warm(db)
    conn = store.connect(db)
    ingest.ingest(conn, [root.path, other.path], root_order=[other.path, root.path])
    conn.close()
    assert rows(db) == []


def test_reprice_clears_even_when_no_transcript_changed(root, db):
    _seed(root)
    ingest_into(db, root)
    warm(db)
    ingest_into(db, root, price_table=pricing.build_table({"claude-opus-5-5": {"input": 1, "output": 2}}))
    assert rows(db) == []


def test_regrouped_sessions_clear(root, db, tmp_path):
    desktop = DesktopStore(tmp_path / "desktop" / "acct" / "org")
    _seed(root, "s1")
    _seed(root, "s2")
    ingest_into(db, root, desktop_stores=[desktop.path.parent.parent])
    warm(db)
    desktop.write_session("d1", "s1", priorCliSessionIds=["s2"])
    ingest_into(db, root, desktop_stores=[desktop.path.parent.parent])
    assert rows(db) == []


def test_subagent_metadata_that_arrives_later_clears(root, db):
    _seed(root)
    sub = root.write_subagent_transcript("p", "s1", "a1", [req("a1-m1", T.format(3), write_5m=1_000)],
                                         meta={"agentType": "Explore"})
    ingest_into(db, root)
    warm(db)
    ingest_into(db, root)
    assert len(rows(db)) == DETECTORS + LEARNED + 2  # nothing changed
    sub.with_name("agent-a1.meta.json").write_text(json.dumps({"agentType": "general-purpose"}))
    ingest_into(db, root)
    assert rows(db) == []


def test_removing_a_data_root_clears(root, db, tmp_path):
    other = DataRoot(tmp_path / "other")
    _seed(root)
    _seed(other, "s2")
    conn = store.connect(db)
    ingest.ingest(conn, [root.path, other.path])
    conn.close()
    warm(db)
    conn = store.connect(db)
    root_ops.delete_root_data(conn, other.path)
    conn.close()
    assert rows(db) == []


def test_a_root_selection_has_results_of_its_own(root, db, ran, tmp_path):
    other = DataRoot(tmp_path / "other")
    _seed(root)
    _seed(other, "s2")
    conn = store.connect(db)
    ingest.ingest(conn, [root.path, other.path])
    conn.close()
    both = service(db).findings()
    one = service(db, roots=[root.path]).findings()
    assert one != both and len(rows(db)) == 2 * (DETECTORS + LEARNED) + 1  # and the selection's median
    assert service(db, roots=[root.path]).findings() == one


def test_reading_a_kept_list_writes_the_store_once(root, db, monkeypatch):
    _seed(root)
    ingest_into(db, root)
    first = service(db).findings()
    writes = []
    real = computed_results._open

    def traced(path):
        conn = real(path)
        conn.set_trace_callback(lambda sql: sql.startswith("SELECT") or writes.append(sql))
        return conn
    monkeypatch.setattr(computed_results, "_open", traced)
    assert service(db).findings() == first
    assert len(writes) == 1


# --- the stale write ---

def test_a_result_computed_before_an_ingest_is_never_stored_as_current(root, db, monkeypatch):
    _seed(root)
    ingest_into(db, root)
    seen = []
    real = findings.all_findings()

    def racing(d):
        def detect(ctx):
            if not seen:  # the first detector of the first run: an ingest lands while it computes
                seen.append(1)
                _seed(root, "s2")
                ingest_into(db, root)
            return d.detect(ctx)
        return replace(d, detect=detect)
    monkeypatch.setattr(findings, "all_findings", lambda: [racing(d) for d in real])
    old = service(db).findings()  # computed from the data as it was
    # no stale result was kept; the Compact analysis was learned after that ingest, so it is current
    assert [json.loads(k)[1] for k, *_ in rows(db)] == ["compact_thresholds"]
    new = service(db).findings()
    assert sum(f.attributed for f in new) > sum(f.attributed for f in old)


def _ingest_at_each_load(monkeypatch, db, root, times):
    """An ingest of a new Session lands as each of the first `times` loads of the detectors starts.
    Returns the loads, one entry each."""
    loads = []
    real = findings.load_rows

    def load_rows(*args, **kw):
        if len(loads) < times:
            _seed(root, f"later{len(loads)}")
            ingest_into(db, root)
        loads.append(1)
        return real(*args, **kw)
    monkeypatch.setattr(findings, "load_rows", load_rows)
    return loads


def test_an_ingest_during_the_compute_does_not_mix_kept_findings_with_newer_ones(root, db, monkeypatch):
    _seed(root)
    ingest_into(db, root)
    kept = service(db).finding("cold-resume")
    _ingest_at_each_load(monkeypatch, db, root, 1)
    got = service(db).findings()
    assert got == service(db).findings()
    assert got[0] != kept


def test_ingests_that_keep_landing_cause_one_more_compute_only(root, db, monkeypatch):
    _seed(root)
    ingest_into(db, root)
    service(db).finding("cold-resume")
    loads = _ingest_at_each_load(monkeypatch, db, root, 10)
    assert service(db).findings()
    assert len(loads) == 2


def test_the_compute_after_an_ingest_groups_transcripts_as_they_are_now(root, db, desktop, monkeypatch):
    stores = [desktop.path.parent.parent]
    _seed(root)
    _seed(root, "s2")
    root.write_subagent_transcript(
        "p", "s2", "a1", [req("w-a", T.format(3), input=60_000), req("w-b", T.format(4), cache_read=60_000),
                          req("w-c", T.format(6), cache_read=60_000)],
        meta={"agentType": "general-purpose"}, extra_lines=[compact_line("cb", T.format(5), 60_000, 1_000)])
    ingest_into(db, root, desktop_stores=stores)
    service(db).finding("cold-resume")
    merged = []
    real = findings.all_findings()

    def racing(d):
        def detect(ctx):
            if not merged:  # the first compute has loaded its grouping: now s2 becomes part of s1
                merged.append(1)
                desktop.write_session("d1", "s1", priorCliSessionIds=["s2"])
                ingest_into(db, root, desktop_stores=stores)
            return d.detect(ctx)
        return replace(d, detect=detect)
    monkeypatch.setattr(findings, "all_findings", lambda: [racing(d) for d in real])
    got = service(db).findings()
    assert got == service(db).findings()


# --- locking ---

def test_a_read_neither_fails_nor_waits_while_an_ingest_holds_the_lock(root, db):
    _seed(root)
    ingest_into(db, root)
    svc = service(db)
    svc.findings()  # warm one result
    holder = sqlite3.connect(db, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # what an ingest does for its whole run
    try:
        start = time.monotonic()
        hit = service(db).findings()  # last-used cannot be updated
        miss = service(db).startup(WEEK)  # the result cannot be saved
        assert time.monotonic() - start < 1.0
        assert hit and miss.rows is not None
        assert len(rows_while_locked(db)) == DETECTORS + LEARNED
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    for s in (svc,):
        assert not s._conn.in_transaction
    other = sqlite3.connect(db, isolation_level=None, timeout=0)
    other.execute("BEGIN IMMEDIATE")  # no read left a transaction open
    other.execute("ROLLBACK")
    other.close()


def rows_while_locked(db):
    return rows(db)


# --- size ---

def test_the_least_recently_used_go_first_and_the_limit_counts_stored_bytes(db, monkeypatch):
    store.connect(db).close()
    conn = sqlite3.connect(db)
    one = len(computed_results.encode("x" * 1000))
    monkeypatch.setattr(computed_results, "LIMIT_BYTES", one * 2 + 10)
    value = lambda c: c * 1000  # noqa: E731
    for key in "abc"[:2]:
        assert computed_results.fetch(conn, key, lambda k=key: value(k)) == value(key)
    assert computed_results.fetch(conn, "a", lambda: pytest.fail("a is stored")) == value("a")  # a is now newer than b
    computed_results.fetch(conn, "c", lambda: value("c"))
    assert [r[0] for r in rows(db)] == ["a", "c"]
    assert sum(r[2] for r in rows(db)) <= computed_results.LIMIT_BYTES
    big = computed_results.fetch(conn, "big", lambda: "y" * 100_000)
    assert len(big) == 100_000 and [r[0] for r in rows(db)] == ["a", "c"]  # not stored, nothing evicted


def test_a_stored_result_is_compressed_and_size_counts_the_compressed_bytes(db):
    store.connect(db).close()
    conn = sqlite3.connect(db)
    value = ["a long line of the same words " * 50] * 100
    assert computed_results.fetch(conn, "k", lambda: value) == value
    (stored, size), = sqlite3.connect(db).execute("SELECT value, size FROM computed_results").fetchall()
    assert size == len(stored) < len(json.dumps(value)) / 10
    assert computed_results.fetch(conn, "k", lambda: pytest.fail("stored")) == value


def test_an_uncompressed_or_corrupt_stored_result_is_a_miss(db):
    store.connect(db).close()
    conn = sqlite3.connect(db)
    assert computed_results.fetch(conn, "k", lambda: [1]) == [1]
    raw = sqlite3.connect(db)
    for bad in (json.dumps([2]).encode(), computed_results.encode([2])[:-4]):
        raw.execute("UPDATE computed_results SET value = ?", (bad,))
        raw.commit()
        assert computed_results.fetch(conn, "k", lambda: [3]) == [3]  # computed again, and replaces it
        assert computed_results.fetch(conn, "k", lambda: pytest.fail("replaced")) == [3]
    raw.close()


def test_a_caller_inside_a_transaction_computes_and_saves_nothing(db):
    store.connect(db).close()
    sqlite3.connect(db).execute("PRAGMA journal_mode = WAL").close()  # a snapshot can then go stale
    conn = sqlite3.connect(db)
    conn.execute("BEGIN")  # its snapshot may be older than the stamp a fresh connection reads
    conn.execute("SELECT 1 FROM computed_results").fetchall()
    assert conn.in_transaction
    other = sqlite3.connect(db)
    other.execute("UPDATE computed_results_stamp SET stamp = stamp + 1")  # an ingest lands meanwhile
    other.commit()
    other.close()
    assert computed_results.fetch(conn, "k", lambda: [1]) == [1]
    assert rows(db) == []
    conn.rollback()
    assert computed_results.fetch(conn, "k", lambda: [1]) == [1]
    assert len(rows(db)) == 1  # outside a transaction it is saved as before


# --- what is never stored ---

def test_a_spotlight_query_is_never_stored(root, db):
    _seed(root)
    ingest_into(db, root)
    svc = service(db)
    sp = svc.create_spotlight("mine", ["s1"])
    svc.spotlights()
    svc.spotlight(sp)
    svc.top_spotlights("week", NOW)
    svc.suggestions()
    assert rows(db) == []


def test_other_explore_groupings_are_not_stored(root, db):
    _seed(root)
    ingest_into(db, root)
    service(db).explore(ExploreSpec("model"))
    assert rows(db) == []


# --- the CLI ---

def test_a_hit_prints_the_same_echo_lines_and_only_progress_is_missing(root, configure):
    _seed(root)
    env = configure(root)
    assert cli.main(["ingest"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0

    def run(argv):
        out, err = io.StringIO(), io.StringIO()
        assert cli.main(argv, env=env, now=NOW, out=out, err=err, clock=Ticking()) == 0
        return out.getvalue(), err.getvalue().splitlines()
    for argv in (["drains", "list", "--period", "month"], ["startup", "list", "--period", "month"]):
        out1, err1 = run(argv)
        out2, err2 = run(argv)
        assert out1 == out2
        assert [l for l in err1 if l not in err2] and all(l in err1 for l in err2)
        assert [l for l in err1 if "claude-cost: finding" not in l and "working out" not in l] == err2


# --- the schema ---

def test_a_version_14_store_gets_the_table_in_one_step_and_no_rebuild(root, db):
    _seed(root)
    ingest_into(db, root)
    c = sqlite3.connect(db)
    c.executescript("DROP TABLE computed_results; DROP TABLE computed_results_stamp; PRAGMA user_version = 14;")
    c.close()
    markers = {r[0] for r in sqlite3.connect(db).execute("SELECT key FROM meta")}
    conn = store.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION == 19
    assert conn.execute("SELECT stamp FROM computed_results_stamp").fetchone()[0] == 1  # cleared by the step after it
    assert {r[0] for r in conn.execute("SELECT key FROM meta")} == markers
    assert not ingest.pending_reread(conn)
    conn.close()
