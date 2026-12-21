"""`today`, `week` and `compact` echo their filters on stderr (ADR-0017), `Data roots:` even with one root."""
from __future__ import annotations

import io

from claude_cost import cli

from conftest import NOW
from helpers import ingested_main, DataRoot, req


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def _env(tmp_path, configure):
    root = DataRoot(tmp_path / "solo")
    root.write_transcript("p", "s", [req("m1", "2026-10-30T01:00:00Z", output=1_000_000)])
    return configure(root), root.path.name


def test_today_echoes_its_day_and_roots(tmp_path, configure):
    env, name = _env(tmp_path, configure)
    code, out, err = run(["today"], env)
    assert code == 0
    assert out.startswith("Today (2026-10-30): $20.00")
    assert [l for l in err.splitlines() if l.startswith(("Period:", "Data roots:"))] == [
        "Period: 2026-10-30 (today)", f"Data roots: {name}"]


def test_week_echoes_current_period_against_baseline(tmp_path, configure):
    env, name = _env(tmp_path, configure)
    code, out, err = run(["week"], env)
    assert code == 0 and "Period:" not in out and "Data roots" not in out
    lines = err.splitlines()
    i = lines.index("Period: 2026-10-26 to 2026-10-30 (week) vs Baseline 2026-10-19 to 2026-10-23")
    assert lines[i + 1] == f"Data roots: {name}"


def test_compact_echoes_all_time_and_stdout_is_unchanged(tmp_path, configure):
    env, name = _env(tmp_path, configure)
    _, out, err = run(["compact", "--json"], env)
    assert "Period: all time" in err.splitlines() and f"Data roots: {name}" in err.splitlines()
    assert "Period:" not in out and "Data roots" not in out


def test_commands_without_filters_print_none(tmp_path, configure):
    env, _ = _env(tmp_path, configure)
    _, _, err = run(["root", "list"], env)
    assert "Data roots:" not in err and "Period:" not in err
