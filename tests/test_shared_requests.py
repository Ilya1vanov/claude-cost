"""Seam: a Request or Project found under two Data roots (ADR-0001, ADR-0002, ADR-0011),
through the query service."""
from datetime import date

import pytest

from claude_cost import ingest as ingest_mod
from claude_cost import pricing, store
from claude_cost.explore import ExploreSpec
from claude_cost.query import QueryService

from helpers import DataRoot, req

D30 = date(2026, 10, 30)
M = 1_000_000  # output tokens = $20 on opus-5-5


@pytest.fixture
def copy_root(tmp_path) -> DataRoot:
    return DataRoot(tmp_path / "claude-copy")


def _service(tmp_path, name, roots, selection=None):
    conn = store.connect(tmp_path / f"{name}.sqlite")
    table = pricing.build_table(None)
    ingest_mod.ingest(conn, [r.path for r in roots], price_table=table)
    return QueryService(conn, "UTC", price_table=table,
                        roots=[r.path for r in selection] if selection else None)


def _both(root, copy_root):
    for r in (root, copy_root):
        r.write_transcript("proj", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M)],
                           cwd="/work/shop")


def total(svc):
    d = svc.daily_spend(D30, D30)[0]
    return d.requests, d.cost


def test_request_in_two_roots_counts_once_under_one_root(tmp_path, root, copy_root):
    _both(root, copy_root)
    assert total(_service(tmp_path, "all", [root, copy_root])) == (1, pytest.approx(20.0))
    first = total(_service(tmp_path, "a", [root, copy_root], [root]))
    second = total(_service(tmp_path, "b", [root, copy_root], [copy_root]))
    assert first == (1, pytest.approx(20.0))  # config order: the first root wins the tie
    assert second == (0, 0)


def test_owning_root_does_not_depend_on_ingest_order(tmp_path, root, copy_root):
    _both(root, copy_root)
    conn = store.connect(tmp_path / "x.sqlite")
    table = pricing.build_table(None)
    ingest_mod.ingest(conn, [copy_root.path], price_table=table)
    ingest_mod.ingest(conn, [root.path, copy_root.path], price_table=table)
    assert conn.execute("SELECT data_root FROM requests").fetchone()[0] == str(root.path)
    conn2 = store.connect(tmp_path / "y.sqlite")
    ingest_mod.ingest(conn2, [copy_root.path, root.path], price_table=table)
    assert conn2.execute("SELECT data_root FROM requests").fetchone()[0] == str(copy_root.path)


def test_reordering_roots_moves_a_tied_request(tmp_path, root, copy_root):
    _both(root, copy_root)
    conn = store.connect(tmp_path / "x.sqlite")
    table = pricing.build_table(None)
    ingest_mod.ingest(conn, [root.path, copy_root.path], price_table=table)
    ingest_mod.ingest(conn, [copy_root.path, root.path], price_table=table)
    assert conn.execute("SELECT data_root FROM requests").fetchone()[0] == str(copy_root.path)


def test_session_transcript_decides_before_config_order(tmp_path, root, copy_root):
    # the later root holds the original (filename = sessionId); the earlier one a resume copy
    root.write_transcript("proj", "resumed", [req("m1", "2026-10-30T01:00:00Z", output=M,
                                                  session_id="orig")], cwd="/work/shop")
    copy_root.write_transcript("proj", "orig", [req("m1", "2026-10-30T01:00:00Z", output=M)],
                               cwd="/work/shop")
    conn = store.connect(tmp_path / "x.sqlite")
    ingest_mod.ingest(conn, [root.path, copy_root.path], price_table=pricing.build_table(None))
    assert conn.execute("SELECT data_root FROM requests").fetchone()[0] == str(copy_root.path)


def test_project_in_two_roots_is_one_row_with_per_root_split(tmp_path, root, copy_root):
    root.write_transcript("proj", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M)],
                          cwd="/work/shop")
    copy_root.write_transcript("proj", "s2", [req("m2", "2026-10-30T02:00:00Z", output=2 * M)],
                               cwd="/work/shop")
    svc = _service(tmp_path, "all", [root, copy_root])
    result = svc.explore(ExploreSpec("project"))
    (row,) = result.rows
    assert (row.value, row.cost, row.requests) == ("proj", pytest.approx(60.0), 2)
    assert row.by_root == ((str(root.path), pytest.approx(20.0), 1),
                           (str(copy_root.path), pytest.approx(40.0), 1))
    scoped = _service(tmp_path, "one", [root, copy_root], [copy_root]).explore(ExploreSpec("project"))
    (one,) = scoped.rows
    assert one.cost == pytest.approx(40.0)
    assert one.by_root == ((str(copy_root.path), pytest.approx(40.0), 1),)


def test_breakdown_page_shows_the_per_root_split_of_a_shared_project(tmp_path, root, copy_root):
    from claude_cost.web import create_app
    from conftest import NOW
    root.write_transcript("proj", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M)], cwd="/work/shop")
    copy_root.write_transcript("proj", "s2", [req("m2", "2026-10-30T02:00:00Z", output=2 * M)],
                               cwd="/work/shop")
    html = create_app(lambda: _service(tmp_path, "web", [root, copy_root]), lambda: NOW
                      ).test_client().get("/breakdowns?group=project").get_data(as_text=True)
    assert html.count("shop</span>") == 1
    assert f"{root.path}: $20.00 (1 requests)" in html
    assert f"{copy_root.path}: $40.00 (1 requests)" in html
