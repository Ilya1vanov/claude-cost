from __future__ import annotations

import io
import subprocess

import pytest

from helpers import ingested_main
from claude_cost import cli

from conftest import NOW


def run(argv, env, **kw):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err, **kw)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("since", ["99999999d", "-5d"])
def test_bad_since_is_one_line_exit_2(env, root, since):
    code, _, err = run(["drains", "list", "--since", since], env)
    assert code == 2
    assert "claude-cost: --since must be" in err
    assert "Traceback" not in err


def test_missing_editor_is_one_line_exit_1(env):
    def missing(cmd):
        raise FileNotFoundError(2, "No such file or directory", cmd[0])

    code, _, err = run(["config", "edit"], {**env, "EDITOR": "nosuch"}, run_editor=missing)
    assert code == 1
    assert err.startswith("claude-cost: ") and "nosuch" in err
    assert err.count("\n") == 1


def test_config_edit_returns_the_editors_exit_status(env):
    failed = lambda cmd: subprocess.CompletedProcess(cmd, 3)
    assert run(["config", "edit"], {**env, "EDITOR": "ed"}, run_editor=failed)[0] == 3


def test_unwritable_store_is_one_line_exit_1(env, root, monkeypatch):
    def boom(*a, **k):
        raise PermissionError(13, "Permission denied", "store.db")

    run(["ingest"], env)
    monkeypatch.setattr(cli.store, "connect", boom)
    code, _, err = run(["today"], env)
    assert code == 1
    assert err.startswith("claude-cost: ") and "Permission denied" in err
    assert "Traceback" not in err


def test_ctrl_c_exits_130_quietly(monkeypatch, capsys):
    def interrupt(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "main", interrupt)
    with pytest.raises(SystemExit) as e:
        cli.main_entry()
    assert e.value.code == 130
    assert "Traceback" not in capsys.readouterr().err


def test_broken_pipe_exits_quietly(monkeypatch, capsys):
    def pipe(*a, **k):
        raise BrokenPipeError

    monkeypatch.setattr(cli, "main", pipe)
    with pytest.raises(SystemExit) as e:
        cli.main_entry()
    assert e.value.code == 141
    assert "Traceback" not in capsys.readouterr().err


def test_malformed_editor_is_one_line_exit_1(env):
    code, _, err = run(["config", "edit"], {**env, "EDITOR": 'vim "'}, run_editor=lambda cmd: None)
    assert code == 1
    assert err.startswith("claude-cost: ") and "Traceback" not in err


def test_unwritable_config_dir_is_one_line_exit_1(env, monkeypatch):
    def boom(*a, **k):
        raise PermissionError(13, "Permission denied", "config.toml")

    monkeypatch.setattr(cli.config_mod, "ensure_config_file", boom)
    code, _, err = run(["today"], env)
    assert code == 1
    assert err.startswith("claude-cost: ") and "Permission denied" in err
