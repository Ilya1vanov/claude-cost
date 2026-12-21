"""Spotlight and root commands that change something print only the id or name on stdout (#242)."""
import io
import json
import os

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import DataRoot, ingested_main, req

M = 1_000_000


@pytest.fixture
def cenv(root, configure):
    root.write_transcript("p", "aaaa1111", [req("m1", "2026-10-29T01:00:00Z", output=M)],
                          branch="proj-1", title="Ticket one")
    root.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)],
                          branch="proj-2", title="Ticket two")
    root.write_transcript("p", "cccc3333", [req("m3", "2026-10-29T03:00:00Z", output=M)],
                          prompt="keyless work", title="Keyless topic")
    env = configure(root)
    with open(os.path.join(env["CLAUDE_COST_CONFIG_DIR"], "config.toml"), "a") as f:
        f.write('spotlight_key_pattern = "PROJ-\\\\d+"\n')
    return env


def run(argv, env, **kw):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err, **kw)
    return code, out.getvalue(), [l for l in err.getvalue().splitlines() if not l.startswith("warning:")]


def sp(argv, env, **kw):
    return run(["spotlight", *argv], env, **kw)


def make(env, name="Sprint"):
    code, out, _ = sp(["create", name], env)
    assert code == 0
    return out.strip()


# (setup commands, command under test, id it prints, name it prints in JSON)
def cases(env):
    sid = make(env, "Base")
    return [
        (["create", "Fresh"], None),
        (["rename", sid, "Renamed"], sid),
        (["lock", "PROJ-1"], "auto:PROJ-1"),
        (["unlock", "PROJ-1"], "auto:PROJ-1"),
        (["add", sid, "aaaa1111"], sid),
        (["remove", sid, "aaaa1111"], sid),
        (["restore", "PROJ-1", "aaaa1111"], "auto:PROJ-1"),
        (["include", sid, "PROJ-1"], sid),
        (["exclude", sid, "PROJ-1"], sid),
        (["dismiss-key", "PROJ-2"], "auto:PROJ-2"),
        (["restore-key", "PROJ-2"], "auto:PROJ-2"),
        (["delete", sid, "--yes"], sid),
    ]


def test_every_spotlight_mutator_prints_one_id_and_a_sentence_on_stderr(cenv):
    for argv, expect in cases(cenv):
        code, out, err = sp(argv, cenv)
        assert code == 0, argv
        assert len(out.splitlines()) == 1, (argv, out)
        if expect is not None:
            assert out == expect + "\n", argv
        assert len(err) == 1 and not err[0].startswith("claude-cost:"), (argv, err)


def test_create_id_can_be_captured(cenv):
    code, out, err = sp(["create", "Checkout"], cenv)
    sid = out.strip()
    assert code == 0 and len(out.splitlines()) == 1 and " " not in sid
    assert json.loads(sp(["show", sid, "--json"], cenv)[1])["name"] == "Checkout"


def test_spotlight_json_object(cenv):
    sid = make(cenv, "Base")
    code, out, err = sp(["rename", sid, "Other", "--json"], cenv)
    assert code == 0
    assert json.loads(out) == {"id": sid, "name": "Other", "key": "", "kind": "picked", "locked": False}
    code, out, _ = sp(["lock", "PROJ-1", "--json"], cenv)
    assert json.loads(out) == {"id": "auto:PROJ-1", "name": "PROJ-1", "key": "PROJ-1", "kind": "auto", "locked": True}
    code, out, _ = sp(["create", "New", "--json"], cenv)
    assert set(json.loads(out)) == {"id", "name", "key", "kind", "locked"}


def test_dismissed_and_deleted_spotlights_still_print_their_object(cenv):
    out = sp(["dismiss-key", "PROJ-1", "--json"], cenv)[1]
    assert json.loads(out)["id"] == "auto:PROJ-1"
    out = sp(["restore-key", "PROJ-1", "--json"], cenv)[1]
    assert json.loads(out)["id"] == "auto:PROJ-1"
    sid = make(cenv, "Gone")
    out = sp(["delete", "Gone", "--yes", "--json"], cenv)[1]
    assert json.loads(out) == {"id": sid, "name": "Gone", "key": "", "kind": "picked", "locked": False}


@pytest.mark.parametrize("as_json", [False, True])
def test_a_repeated_change_prints_the_same_stdout(cenv, as_json):
    sid = make(cenv, "Base")
    flag = ["--json"] if as_json else []
    for argv in (["lock", "PROJ-1"], ["add", sid, "aaaa1111"], ["include", sid, "PROJ-1"],
                 ["exclude", sid, "PROJ-2"], ["dismiss-key", "PROJ-2"], ["restore", "PROJ-1", "bbbb2222"],
                 ["restore-key", "PROJ-1"]):
        first = sp([*argv, *flag], cenv)
        again = sp([*argv, *flag], cenv)
        assert first[0] == again[0] == 0 and first[1] == again[1], argv


def test_delete_dry_run(cenv):
    sid = make(cenv, "Base")
    code, out, err = sp(["delete", "Base", "--dry-run"], cenv)
    assert code == 0 and out == f"would delete Spotlight Base (id {sid})\n"
    code, out, err = sp(["delete", "Base", "--dry-run", "--json"], cenv)
    assert json.loads(out) == {"id": sid, "name": "Base", "key": "", "kind": "picked", "locked": False,
                               "dry_run": True}
    assert sp(["show", "Base"], cenv)[0] == 0  # still there


@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_cancelled_delete_says_so_on_stderr_only(cenv, flag):
    make(cenv, "Base")
    code, out, err = sp(["delete", "Base", *flag], cenv, ask=lambda _: "n", is_terminal=lambda: True)
    assert (code, out) == (0, "")
    assert any("Nothing was changed" in l for l in err)


# Data roots

@pytest.fixture
def two(tmp_path, configure):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "aaaa1111", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    b.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)])
    return a, b, configure(a)


def test_root_commands_print_the_name_and_a_sentence(two):
    a, b, env = two
    code, out, err = run(["root", "add", str(b.path), "--name", "side"], env)
    assert (code, out) == (0, "side\n") and any("side" in l for l in err)
    code, out, err = run(["root", "rename", "side", "other"], env)
    assert (code, out) == (0, "other\n") and len([l for l in err if l]) == 1
    code, out, err = run(["root", "remove", "other", "--yes"], env)
    assert (code, out) == (0, "other\n") and len(err) == 1


def test_root_json_is_the_list_object(two):
    a, b, env = two
    listed = json.loads(run(["root", "list", "--json"], env)[1])[0]
    code, out, _ = run(["root", "rename", listed["name"], "main", "--json"], env)
    assert json.loads(out) == {**listed, "name": "main"}
    code, out, _ = run(["root", "add", str(b.path), "--name", "side", "--json"], env)
    obj = json.loads(out)
    assert set(obj) == {"name", "path", "account", "desktop_session_store"} and obj["name"] == "side"
    again = run(["root", "add", str(b.path), "--name", "side", "--json"], env)
    assert again[1] == out
    code, out, _ = run(["root", "remove", "side", "--yes", "--json"], env)
    assert json.loads(out) == obj


def test_root_remove_dry_run_json_has_requests(two):
    a, b, env = two
    run(["root", "add", str(b.path), "--name", "side"], env)
    code, out, _ = run(["root", "remove", "side", "--dry-run", "--json"], env)
    obj = json.loads(out)
    assert code == 0 and obj["dry_run"] is True and obj["requests"] == 1 and obj["name"] == "side"
    code, out, _ = run(["root", "remove", "side", "--dry-run"], env)
    assert out.startswith("would remove Data root side")


def test_root_remove_dry_run_requests_is_null_when_the_store_is_unreadable(two):
    a, b, env = two
    run(["root", "add", str(b.path), "--name", "side"], env)
    cli.load_config(env).store_path.write_bytes(b"not a database" * 100)
    code, out, _ = run(["root", "remove", "side", "--dry-run", "--json"], env)
    assert code == 0 and json.loads(out)["requests"] is None


@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_cancelled_root_remove_says_so_on_stderr_only(two, flag):
    a, b, env = two
    run(["root", "add", str(b.path), "--name", "side"], env)
    code, out, err = run(["root", "remove", "side", *flag], env, ask=lambda _: "n", is_terminal=lambda: True)
    assert (code, out) == (0, "") and any("Nothing removed" in l for l in err)


# Fixes from verifying #237

@pytest.fixture
def stale(tmp_path, configure):
    """A session in a second Data root is dismissed from PROJ-1, then that root is removed."""
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "aaaa1111", [req("m1", "2026-10-29T01:00:00Z", output=M)],
                       branch="proj-1", title="Ticket zero")
    b.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)],
                       branch="proj-1", title="Ticket one")
    env = configure(a)
    with open(os.path.join(env["CLAUDE_COST_CONFIG_DIR"], "config.toml"), "a") as f:
        f.write('spotlight_key_pattern = "PROJ-\\\\d+"\n')
    run(["root", "add", str(b.path), "--name", "side"], env)
    assert sp(["remove", "auto:PROJ-1", "bbbb2222"], env)[0] == 0
    assert run(["root", "remove", "side", "--yes"], env)[0] == 0
    return env


def test_restore_undoes_a_dismissal_of_a_session_no_longer_in_the_store(stale):
    code, out, err = sp(["restore", "auto:PROJ-1", "bbbb2222"], stale)
    assert (code, out) == (0, "auto:PROJ-1\n") and err and "Restored 1 session" in err[0]
    assert sp(["restore", "auto:PROJ-1", "bbbb2222"], stale)[0] == 1  # undone, and the Session is gone
    code, out, err = sp(["restore", "auto:PROJ-1", "nope9999"], stale)
    assert code == 1 and out == "" and "no Session with id" in err[0]


def test_dashboard_restore_undoes_a_stale_dismissal(stale):
    from claude_cost.query import QueryService
    from claude_cost.web import create_app
    from claude_cost import store
    path = cli.load_config(stale).store_path
    client = create_app(lambda: QueryService(store.connect(path), "UTC", key_pattern=r"PROJ-\d+"),
                        lambda: NOW).test_client()
    assert client.post("/spotlights/auto:PROJ-1/restore", data={"session": "bbbb2222"}).status_code == 302
    assert client.post("/spotlights/auto:PROJ-1/restore", data={"session": "nope9999"}).status_code == 400


def test_restore_of_a_session_that_is_not_dismissed_says_nothing_changed(cenv):
    code, out, err = sp(["restore", "auto:PROJ-1", "aaaa1111", "aaaa1111"], cenv)
    assert (code, out) == (0, "auto:PROJ-1\n")
    assert "Restored" not in err[0] and "1" not in err[0].split("(")[0].replace("PROJ-1", "")
    sp(["remove", "auto:PROJ-1", "aaaa1111"], cenv)
    code, out, err = sp(["restore", "auto:PROJ-1", "aaaa1111", "aaaa1111"], cenv)
    assert out == "auto:PROJ-1\n" and err[0].startswith("Restored 1 session(s)")


@pytest.mark.parametrize("argv", [["dismiss-key", "proj-1"], ["restore-key", "proj-1"]])
def test_key_sentences_use_the_stored_key(cenv, argv):
    sp(["dismiss-key", "PROJ-1"], cenv) if argv[0] == "restore-key" else None
    code, out, err = sp(argv, cenv)
    assert code == 0 and "key PROJ-1:" in err[0]


def test_spotlight_changed_survives_a_vanished_spotlight():
    class Svc:
        def identify_spotlight(self, ref):
            return None
    out, err = io.StringIO(), io.StringIO()
    args = type("A", (), {"json": False})()
    cli._spotlight_changed(Svc(), None, "auto:PROJ-1", args, out, err, "Changed {name} ({id})")
    assert out.getvalue() == "auto:PROJ-1\n" and "auto:PROJ-1" in err.getvalue()


def test_root_add_repeat_says_it_is_reading_the_existing_root(two):
    a, b, env = two
    run(["root", "add", str(b.path), "--name", "side"], env)
    code, out, err = run(["root", "add", str(b.path), "--name", "side"], env)
    assert (code, out) == (0, "side\n")
    assert any("already configured" in l and "again" in l for l in err) and not any("Added" in l for l in err)


def test_root_add_repeat_compares_the_desktop_store_normalised(two, tmp_path):
    a, b, env = two
    ds = tmp_path / "ds"
    ds.mkdir()
    run(["root", "add", str(b.path), "--name", "side", "--desktop-store", str(ds)], env)
    code, out, _ = run(["root", "add", str(b.path), "--desktop-store", f"{tmp_path}/other/../ds"], env)
    assert (code, out) == (0, "side\n")


def test_the_delete_prompt_is_not_stdout_and_names_the_spotlight(cenv, capsys, monkeypatch):
    sid = make(cenv, "Alpha")
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))
    code, out, _ = sp(["delete", sid], cenv, is_terminal=lambda: True)
    captured = capsys.readouterr()
    assert (code, out) == (0, "") and captured.out == ""
    assert f"Delete Spotlight Alpha (id {sid})? [y/N] " in captured.err
