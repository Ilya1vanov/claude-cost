"""Review fixes on Data roots: bulk delete, TOML names, partial-ingest markers, config path forms (#158)."""
from __future__ import annotations

import threading
import time
import tomllib
from pathlib import Path

import pytest

from claude_cost import cli, ingest, store
from claude_cost.config import load_config, write_value
from claude_cost.root_ops import RootManager, add_root, delete_root_data, remove_root, rename_root
from claude_cost.roots import RootError
from claude_cost.web import create_app
from conftest import NOW
from helpers import Advisor, DataRoot, req

M = 1_000_000


def ids(conn, table="requests"):
    return {r[0] for r in conn.execute(f"SELECT message_id FROM {table}")}


def test_delete_root_data_scales_and_handles_advisor_and_special_ids(tmp_path):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    many = [req(f"m_{i}%x", f"2026-10-29T01:{i % 60:02d}:00Z", output=10) for i in range(3000)]
    many.append(req("adv", "2026-10-29T02:00:00Z", output=10, advisor=Advisor(output=5)))
    a.write_transcript("p", "sa", many)
    # the other root's ids resemble the removed root's ones under LIKE wildcards and as prefixes
    b.write_transcript("p", "sb", [req("m_1%x-other", "2026-10-29T03:00:00Z", output=10),
                                   req("adv2", "2026-10-29T03:01:00Z", output=10, advisor=Advisor(output=5))])
    conn = store.connect(tmp_path / "s.sqlite")
    ingest.ingest(conn, [a.path, b.path])
    assert any(m.startswith("adv#advisor-") for m in ids(conn))  # Advisor calls are rows of their own
    t = time.monotonic()
    delete_root_data(conn, a.path)
    assert time.monotonic() - t < 5
    left = ids(conn)
    assert left and all(m.startswith(("m_1%x-other", "adv2")) for m in left)
    assert any(m.startswith("adv2#advisor-") for m in left)
    assert ids(conn, "request_attrs") <= left


@pytest.mark.parametrize("name", ["🚀 work", 'a "q" \\ b', "tab\there", "del\x7fx", "bell\x07", "é日本"])
def test_write_value_round_trips_awkward_strings(tmp_path, name):
    cfg = tmp_path / "config.toml"
    cfg.write_text("")
    write_value(cfg, "data_roots", [{"path": "/x", "name": name}])
    assert "\x7f" not in cfg.read_text()
    assert tomllib.loads(cfg.read_text())["data_roots"] == [{"path": "/x", "name": name}]


def test_a_partial_ingest_does_not_mark_the_other_roots_as_rebuilt(tmp_path):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "sa", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    b.write_transcript("p", "sb", [req("m2", "2026-10-29T02:00:00Z", output=M)])
    conn = store.connect(tmp_path / "s.sqlite")
    ingest.ingest(conn, [a.path, b.path])
    conn.execute("DELETE FROM meta WHERE key = 'web_searches'")  # a store from before the marker
    conn.commit()
    ingest.ingest(conn, [a.path], root_order=[a.path, b.path])  # `ingest --root a`
    assert conn.execute("SELECT 1 FROM meta WHERE key = 'web_searches'").fetchone() is None
    ingest.ingest(conn, [a.path, b.path])
    assert conn.execute("SELECT 1 FROM meta WHERE key = 'web_searches'").fetchone()


@pytest.fixture
def made(tmp_path, configure):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "s-a", [req("m1", "2026-10-30T01:00:00Z", output=M)])
    b.write_transcript("p", "s-b", [req("m2", "2026-10-30T02:00:00Z", output=M)])
    env = configure(a)
    cli._ingest(cli.load_config(env), NOW)
    manager = RootManager(env, lambda config, roots: cli._ingest(config, NOW, roots=roots), threading.Lock())
    app = create_app(lambda selected=None: cli._open(manager.config, selected), lambda: NOW,
                     roots=lambda: manager.config.roots, manage_roots=manager)
    return app.test_client(), manager, a, b, env


def test_a_store_error_comes_back_as_json(made):
    client, manager, a, b, env = made

    def locked(*args):
        raise store.StoreError("the store is locked")
    manager.rename = locked
    r = client.post("/roots/rename", data={"root": "a", "name": "z"})
    assert r.status_code == 500 and "locked" in r.get_json()["error"]


def test_a_failed_first_read_is_a_warning_not_an_error(made):
    client, manager, a, b, env = made

    def broken(config, roots):
        raise OSError("disk full")
    manager.ingest = broken
    r = client.post("/roots/add", data={"path": str(b.path), "name": "side"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["name"] == "side" and "reading it failed: disk full" in body["warning"]
    assert [x.name for x in cli.load_config(env).roots] == ["a", "side"]


@pytest.fixture
def relative(tmp_path, configure):
    """A config whose entries are written with `..`, over two real roots."""
    a, b = DataRoot(tmp_path / "w" / "a"), DataRoot(tmp_path / "b")
    env = configure(a)
    cfg = Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml"
    cfg.write_text(f'data_roots = ["{a.path}/../a", "{b.path}/../b"]\ntimezone = "UTC"\n')
    return load_config(env), Path(env["HOME"]), a, b, env


def test_config_entries_with_dotdot_match_add_rename_and_remove(relative):
    config, home, a, b, env = relative
    assert [r.path for r in config.roots] == [a.path, b.path]
    with pytest.raises(RootError, match="already a Data root"):
        add_root(config, home, str(b.path))
    assert rename_root(config, home, str(b.path), "side").name == "side"
    config = load_config(env)
    assert [r.name for r in config.roots] == ["a", "side"]
    remove_root(config, home, "side")
    assert [r.name for r in load_config(env).roots] == ["a"]
