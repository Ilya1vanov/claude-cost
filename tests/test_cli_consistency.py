"""Spec #214 consistency fixes: help text, shared flags and the not-found exit code."""
import io

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main
from test_findings import _cold_session


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env(root, configure):
    _cold_session(root)
    return configure(root)


def test_drains_show_help_says_all_time_not_last7(capsys):
    with pytest.raises(SystemExit):
        cli.main(["drains", "show", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "default last7" not in text and "default: all time" in text


def test_drains_show_takes_since(env):
    _, _, err = run(["drains", "show", "cold-resume", "--since", "7d"], env)
    assert "Period: 2026-10-23 to 2026-10-30 (custom)" in err.splitlines()


@pytest.mark.parametrize("argv", [["drains", "list", "--root", "nope"], ["compact", "--root", "nope"],
                                  ["ingest", "--root", "nope"], ["root", "remove", "nope", "--yes"],
                                  ["root", "rename", "nope", "x"]])
def test_unknown_data_root_exits_1_and_lists_known_roots(env, argv):
    code, out, err = run(argv, env)
    assert code == 1 and "unknown Data root 'nope'; configured roots: " in err and out == ""
