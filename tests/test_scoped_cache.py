"""Root selection: the learned baselines of a selection are stored, read back, and never stale."""
from __future__ import annotations

from pathlib import Path

import pytest

from claude_cost import cache, compact, pricing, store
from claude_cost import ingest as ingest_mod
from claude_cost.query import QueryService
from claude_cost.root_ops import delete_root_data

from helpers import DataRoot
from test_compact import _ramp_sessions
from test_root_findings import _fresh, _runs, _shape
from test_subagent_opportunities import _wide


@pytest.fixture
def pair(tmp_path):
    return DataRoot(tmp_path / "one"), DataRoot(tmp_path / "two")


@pytest.fixture
def counted(monkeypatch):
    """Calls of each analysis a selection could recompute."""
    calls = {"analyze": 0, "median": 0, "bare": 0}
    for key, mod, name in (("analyze", compact, "analyze"), ("median", cache, "_learn_median_first"),
                           ("bare", cache, "_learn_bare_subagent")):
        original = getattr(mod, name)

        def wrapper(*a, _o=original, _k=key, **kw):
            calls[_k] += 1
            return _o(*a, **kw)
        monkeypatch.setattr(mod, name, wrapper)
    return calls


def _ingest(tmp_path, *roots):
    conn = store.connect(tmp_path / "store.sqlite")
    table = pricing.build_table(None)
    ingest_mod.ingest(conn, [r.path for r in roots], price_table=table)
    return conn, table


def _path(conn):
    return Path(conn.execute("PRAGMA database_list").fetchone()[2])


def _scoped(conn, table, *roots):
    """A service on its own connection, as a page load has: a selection's views stay on it."""
    return QueryService(store.connect(_path(conn)), "UTC", price_table=table, roots=[r.path for r in roots])


def test_a_second_scoped_call_reads_the_stored_analysis(pair, tmp_path, counted):
    one, two = pair
    _ramp_sessions(one, 20, post=10_000, prefix="a")
    _ramp_sessions(two, 20, post=60_000, prefix="b")
    conn, table = _ingest(tmp_path, one, two)
    first = _shape(_scoped(conn, table, one).compact_thresholds())
    runs = counted["analyze"]
    assert _shape(_scoped(conn, table, one).compact_thresholds()) == first
    assert counted["analyze"] == runs
    assert first == _shape(_fresh(tmp_path, "solo", one).compact_thresholds())


def test_baselines_of_a_selection_are_learned_once(pair, tmp_path, counted):
    one, two = pair
    _runs(one, 20, 3_800, "a")
    _wide(one, sid="wide-1")
    _runs(two, 20, 8_000, "b")
    conn, table = _ingest(tmp_path, one, two)
    _scoped(conn, table, one).findings()
    learned = dict(counted)
    assert learned["median"] and learned["bare"]
    _scoped(conn, table, one).findings()
    assert counted == learned


def test_selections_do_not_share_a_result(pair, tmp_path):
    one, two = pair
    _ramp_sessions(one, 20, post=10_000, prefix="a")
    _ramp_sessions(two, 20, post=60_000, prefix="b")
    conn, table = _ingest(tmp_path, one, two)
    only_one = _shape(_scoped(conn, table, one).compact_thresholds())
    only_two = _shape(_scoped(conn, table, two).compact_thresholds())
    assert only_one != only_two
    assert _shape(_scoped(conn, table, one).compact_thresholds()) == only_one


def test_ingest_into_a_selected_root_refreshes_the_stored_result(pair, tmp_path):
    one, two = pair
    _ramp_sessions(one, 20, post=10_000, prefix="a")
    _ramp_sessions(two, 20, post=60_000, prefix="b")
    conn, table = _ingest(tmp_path, one, two)
    before = _shape(_scoped(conn, table, one).compact_thresholds())
    _ramp_sessions(one, 20, post=40_000, prefix="c")  # more compactions, deeper
    ingest_mod.ingest(conn, [one.path, two.path], price_table=table)
    after = _shape(_scoped(conn, table, one).compact_thresholds())
    assert after != before
    assert after == _shape(_fresh(tmp_path, "solo", one).compact_thresholds())


def test_removing_a_root_refreshes_the_stored_result(pair, tmp_path):
    one, two = pair
    _ramp_sessions(one, 20, post=10_000, prefix="a")
    _ramp_sessions(two, 20, post=60_000, prefix="b")
    conn, table = _ingest(tmp_path, one, two)
    both = _shape(_scoped(conn, table, one, two).compact_thresholds())
    delete_root_data(conn, two.path, table)
    after = _shape(_scoped(conn, table, one, two).compact_thresholds())
    assert after != both
    assert after == _shape(_fresh(tmp_path, "solo", one).compact_thresholds())


def test_removing_a_root_refreshes_the_stored_baselines(pair, tmp_path):
    one, two = pair
    _runs(one, 20, 3_800, "a")
    _runs(two, 20, 8_000, "b")
    conn, table = _ingest(tmp_path, one, two)
    roots = (str(one.path), str(two.path))
    before = cache.bare_subagent_context(store.connect(_path(conn)), roots)
    delete_root_data(conn, two.path, table)
    after = cache.bare_subagent_context(store.connect(_path(conn)), roots)
    assert (before.runs, after.runs, after.tokens) == (40, 20, 3_800)
