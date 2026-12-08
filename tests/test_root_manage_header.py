"""Dashboard header: add, rename and remove Data roots through POST endpoints (#172)."""
from __future__ import annotations

import io
import re
import threading

import pytest

from claude_cost import cli
from claude_cost.root_ops import RootManager
from claude_cost.roots import DataRootInfo
from claude_cost.web import create_app
from conftest import NOW
from helpers import DataRoot, req
from test_root_select_header import make_client

M = 1_000_000


@pytest.fixture
def made(tmp_path, configure):
    """A dashboard over one configured root `a`; `b` is a second root on disk, not yet configured."""
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "s-a", [req("m1", "2026-10-30T01:00:00Z", output=M)])
    b.write_transcript("p", "s-b", [req("m2", "2026-10-30T02:00:00Z", output=M)])
    env = configure(a)
    cli._ingest(cli.load_config(env), NOW)
    manager = RootManager(env, lambda config, roots: cli._ingest(config, NOW, roots=roots), threading.Lock())
    app = create_app(lambda selected=None: cli._open(manager.config, selected), lambda: NOW,
                     roots=lambda: manager.config.roots, manage_roots=manager)
    return app.test_client(), a, b, env


def post(client, url, **form):
    r = client.post(url, data=form)
    return r.status_code, r.get_json()


def names(env):
    return [r.name for r in cli.load_config(env).roots]


def sessions(client, query=""):
    html = client.get(f"/sessions?from=2026-10-30&to=2026-10-30{query}").get_data(as_text=True)
    return {s for s in ("s-a", "s-b") if s in html}


def test_add_writes_the_config_ingests_and_returns_the_name(made):
    client, a, b, env = made
    assert sessions(client) == {"s-a"}
    assert post(client, "/roots/add", path=str(b.path), name="side", desktop_store="") == (200, {"name": "side"})
    assert names(env) == ["a", "side"]
    assert sessions(client) == {"s-a", "s-b"}  # ingested, and the running dashboard sees the new config
    assert sessions(client, "&root=side") == {"s-b"}


def test_add_with_a_blank_name_gets_the_default_name(made):
    client, a, b, env = made
    assert post(client, "/roots/add", path=str(b.path), name="  ", desktop_store="") == (200, {"name": "b"})
    assert names(env) == ["a", "b"]


def test_add_records_the_desktop_store(made, tmp_path):
    client, a, b, env = made
    post(client, "/roots/add", path=str(b.path), name="", desktop_store=str(tmp_path / "d"))
    assert cli.load_config(env).roots[1].desktop_session_store == tmp_path / "d"


def test_add_errors_come_back_inline(made, tmp_path):
    client, a, b, env = made
    (tmp_path / "empty").mkdir()
    code, body = post(client, "/roots/add", path=str(tmp_path / "empty"), name="")
    assert code == 400 and "projects" in body["error"]
    code, body = post(client, "/roots/add", path=str(a.path), name="")
    assert code == 400 and "already a Data root" in body["error"]
    code, body = post(client, "/roots/add", path=str(b.path), name="a")
    assert code == 400 and "already used" in body["error"]
    assert names(env) == ["a"]


def test_rename_changes_the_name_and_the_page(made):
    client, a, b, env = made
    post(client, "/roots/add", path=str(b.path), name="side")
    assert post(client, "/roots/rename", root="side", name="other") == (200, {"name": "other"})
    assert names(env) == ["a", "other"]
    assert sessions(client, "&root=other") == {"s-b"}
    code, body = post(client, "/roots/rename", root="other", name="a")
    assert code == 400 and "already used" in body["error"]


def test_remove_deletes_the_root_and_its_data(made):
    client, a, b, env = made
    post(client, "/roots/add", path=str(b.path), name="side")
    assert post(client, "/roots/remove", root="side") == (200, {"name": "side"})
    assert names(env) == ["a"]
    assert sessions(client) == {"s-a"}
    post(client, "/roots/add", path=str(b.path), name="side")  # the data comes back when re-added
    assert sessions(client) == {"s-a", "s-b"}


def test_the_last_root_cannot_be_removed(made):
    client, a, b, env = made
    code, body = post(client, "/roots/remove", root="a")
    assert code == 400 and "last Data root" in body["error"]
    assert names(env) == ["a"]
    assert "data-root-remove=" not in client.get("/").get_data(as_text=True)  # not offered


def test_endpoints_change_state_only_through_post(made):
    client, a, b, env = made
    for url in ("/roots/add", "/roots/rename", "/roots/remove"):
        assert client.get(url).status_code == 405
    r = client.post("/roots/add", data={"path": str(b.path)}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and names(env) == ["a"]


def test_the_panel_offers_add_manage_and_per_row_actions(made):
    client, a, b, env = made
    post(client, "/roots/add", path=str(b.path), name="side")
    html = client.get("/").get_data(as_text=True)
    assert "data-root-add" in html and "data-root-manage" in html
    assert len(re.findall(r"data-root-remove=", html)) == 2
    assert len(re.findall(r"data-root-rename=", html)) == 2


def test_without_a_manager_the_panel_has_no_management_controls(tmp_path):
    a = DataRoot(tmp_path / "a")
    a.write_transcript("p", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M)])
    html = make_client(tmp_path, [DataRootInfo(a.path, "a")]).get("/").get_data(as_text=True)
    assert "data-root-add" not in html


def test_unexpected_failures_come_back_as_json_with_the_real_message(made, monkeypatch):
    import sqlite3
    client, a, b, env = made
    post(client, "/roots/add", path=str(b.path), name="side")

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr("claude_cost.root_ops.delete_root_data", boom)
    code, body = post(client, "/roots/remove", root="side")
    assert code == 500 and "database is locked" in body["error"]
    assert names(env) == ["a", "side"]


@pytest.fixture
def stale(tmp_path, configure):
    """A manager started over roots a, b, c; then `root remove a` runs in a terminal, so its config is stale."""
    roots = [DataRoot(tmp_path / n) for n in "abc"]
    for r, n in zip(roots, "abc"):
        r.write_transcript("p", f"s-{n}", [req(f"m-{n}", "2026-10-30T01:00:00Z", output=M)])
    env = configure(*roots)
    cli._ingest(cli.load_config(env), NOW)
    manager = RootManager(env, lambda config, rs: cli._ingest(config, NOW, roots=rs), threading.Lock())
    assert cli.main(["root", "remove", "a", "--yes"], env=env, now=NOW, out=io.StringIO(),
                    err=io.StringIO()) == 0
    return manager, env


def test_remove_follows_a_config_changed_behind_its_back(stale):
    manager, env = stale
    assert manager.remove("c").name == "c"
    assert names(env) == ["b"]
    assert [r.name for r in manager.config.roots] == ["b"]


def test_rename_follows_a_config_changed_behind_its_back(stale):
    manager, env = stale
    assert manager.rename("c", "side").name == "side"
    assert names(env) == ["b", "side"]


def test_a_failed_read_after_add_keeps_the_root_and_says_so(made):
    client, a, b, env = made

    def broken(config, roots):
        raise OSError("disk full")
    manager = next(c.cell_contents for c in client.application.view_functions["add_root"].__closure__
                   if isinstance(c.cell_contents, RootManager))
    manager.ingest = broken
    code, body = post(client, "/roots/add", path=str(b.path), name="side")
    assert code == 200 and body["name"] == "side"
    assert "added, but reading it failed: disk full" in body["warning"] and "Refresh" in body["warning"]
    assert names(env) == ["a", "side"]  # kept, so a retry is a Refresh, not "already a Data root"
