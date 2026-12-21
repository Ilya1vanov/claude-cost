"""Spec #214 consistency fixes: help text, shared flags, the skills alias and the not-found exit code."""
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


def test_drains_parent_since_survives_show(env):
    _, _, err = run(["drains", "--since", "7d", "show", "cold-resume"], env)
    assert "Period: 2026-10-23 to 2026-10-30 (custom)" in err.splitlines()


@pytest.mark.parametrize("argv", [["drains", "--root", "nope", "list"], ["compact", "--root", "nope"],
                                  ["ingest", "--root", "nope"], ["root", "remove", "nope", "--yes"],
                                  ["root", "rename", "nope", "x"]])
def test_unknown_data_root_exits_1_and_lists_known_roots(env, argv):
    code, out, err = run(argv, env)
    assert code == 1 and "unknown Data root 'nope'; configured roots: " in err and out == ""


def test_skills_points_at_extensions_list_and_echoes_its_filters(env):
    code, _, err = run(["skills"], env)
    lines = err.splitlines()
    assert code == 0 and "extensions list --kind skill" in lines[0]
    assert any(l.startswith("Period: ") for l in lines) and "Kinds: skill" in lines
    assert any(l.startswith("Data roots: ") for l in lines)
