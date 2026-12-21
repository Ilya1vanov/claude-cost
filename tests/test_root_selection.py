"""Root selection: a QueryService scoped to chosen Data roots, and `--root` on today / week."""
from __future__ import annotations

import io
import os
from datetime import date
from pathlib import Path

import pytest

from claude_cost import cli
from claude_cost.explore import ExploreSpec

from conftest import NOW
from helpers import ingested_main, DataRoot, req

D30 = date(2026, 10, 30)
M = 1_000_000  # output tokens = $20 on opus-5-5


@pytest.fixture
def two(tmp_path):
    """Two Data roots: "one" has s1 (1 request); "two" has s2 (2 requests) and a Subagent (1)."""
    one, two = DataRoot(tmp_path / "one"), DataRoot(tmp_path / "two")
    one.write_transcript("pa", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M)])
    two.write_transcript("pb", "s2", [req("m2", "2026-10-30T02:00:00Z", output=M),
                                      req("m3", "2026-10-30T03:00:00Z", output=M)])
    two.write_subagent_transcript("pb", "s2", "a1", [req("m4", "2026-10-30T04:00:00Z", output=M)])
    return one, two


def test_a_scoped_service_reports_only_that_roots_spend(two, service_for):
    one, two_ = two
    svc = service_for(one, two_, selection=[two_.path])
    assert svc.daily_spend(D30, D30)[0].requests == 3
    assert [s.session_id for s in svc.session_summaries()] == ["s2"]
    assert [a.agent_id for a in svc.subagent_summaries()] == ["a1"]
    rows = svc.explore(ExploreSpec("project", {})).rows
    assert {r.value: r.requests for r in rows} == {"pb": 3}
    assert svc.period_comparison("week", NOW).current_cost == pytest.approx(60.0)


def test_scoping_to_one_root_leaves_the_other_out_and_both_together_add_up(two, service_for):
    one, two_ = two
    assert service_for(one, two_, selection=[one.path]).daily_spend(D30, D30)[0].requests == 1
    assert service_for(one, two_, selection=[one.path, two_.path]).daily_spend(D30, D30)[0].requests == 4


def test_no_selection_reports_every_root(two, service_for):
    svc = service_for(*two)
    assert svc.daily_spend(D30, D30)[0].requests == 4
    assert [s.session_id for s in svc.session_summaries()] == ["s1", "s2"]
    assert svc.period_comparison("week", NOW).current_cost == pytest.approx(80.0)


# --- CLI ---------------------------------------------------------------------------------------

def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def write_config(env, body: str) -> None:
    (Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml").write_text(body + '\ntimezone = "UTC"\n')


@pytest.fixture
def env2(two, configure):
    one, two_ = two
    env = configure(one, two_)
    write_config(env, f'data_roots = [{{ path = "{one.path}", name = "home" }}, '
                      f'{{ path = "{two_.path}", name = "work" }}]')
    return env


def test_today_without_root_counts_both_and_names_the_roots(env2):
    code, out, err = run(["today"], env2)
    assert code == 0
    assert "Data roots: home, work" in err.splitlines() and "Data roots" not in out
    assert out.startswith("Today (")
    assert "$80.00 across 4 requests" in out


def test_root_matches_a_name_and_can_be_repeated(env2):
    _, out, err = run(["today", "--root", "work"], env2)
    assert "Data roots: work" in err.splitlines() and "Data roots" not in out
    assert "$60.00 across 3 requests" in out
    _, out, err = run(["today", "--root", "home", "--root", "work"], env2)
    assert "Data roots: home, work" in err.splitlines() and "Data roots" not in out
    assert "across 4 requests" in out


def test_root_matches_a_path_before_a_name_with_tilde_expanded(env2, two, tmp_path):
    one, two_ = two
    _, out, err = run(["today", "--root", str(one.path)], env2)
    assert "Data roots: home" in err.splitlines() and "Data roots" not in out
    (tmp_path / "home" / "tilde").mkdir()  # HOME is tmp_path/home in tests
    write_config(env2, f'data_roots = [{{ path = "{tmp_path}/home/tilde", name = "x" }}, '
                       f'{{ path = "{two_.path}", name = "~/tilde" }}]')
    _, out, err = run(["today", "--root", "~/tilde"], env2)
    assert "Data roots: x" in err.splitlines() and "Data roots" not in out


def test_week_takes_root_too(env2):
    _, out, err = run(["week", "--root", "home"], env2)
    assert "Data roots: home" in err.splitlines() and "Data roots" not in out
    assert "Cost: $20.00 vs" in out


def test_an_unmatched_root_exits_with_an_error_listing_the_configured_roots(env2):
    code, out, err = run(["today", "--root", "nope"], env2)
    assert code == 1 and out == ""
    assert "nope" in err and "home" in err and "work" in err


def test_a_single_configured_root_is_echoed_too_and_accepts_its_name(env2, two, configure):
    one, _ = two
    env = configure(one)
    _, out, err = run(["today"], env)
    assert f"Data roots: {one.path.name}" in err.splitlines()
    assert out.startswith("Today (2026-10-30): $20.00 across 1 requests")
    _, out, err = run(["week", "--root", one.path.name], env)
    assert f"Data roots: {one.path.name}" in err.splitlines() and "Data roots" not in out
