"""`drains list` and `drains show` (#223): the noun runner on findings. NOW is 2026-10-30."""
import io
import json

import pytest

from claude_cost import cli, findings
from conftest import NOW
from helpers import ingested_main
from test_findings import _cold_session


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env(root, configure):
    _cold_session(root)  # cold-resume on 2026-10-30
    return configure(root)


def cells(out):
    return [line.split() for line in out.splitlines()]


def test_list_is_one_table_drains_then_opportunities_in_detector_order(env):
    code, out, err = run(["drains", "list"], env)
    rows = cells(out)
    ids = [r[0] for r in rows[1:]]
    defs = findings.all_findings()
    expected = [d.id for k in ("drain", "opportunity") for d in defs if d.kind == k]
    assert code == 0 and ids == expected
    assert rows[0] == ["id", "kind", "title", "attributed", "avoidable", "requests", "sessions"]
    assert "Cold resume" in out and "details" not in out
    assert "Period: all time" in err.splitlines() and "Data roots: claude" in err.splitlines()


def test_list_default_is_detector_order_and_says_so_not_kind_asc(env):
    _, _, err = run(["drains", "list"], env)
    assert "Sort: detector order" in err.splitlines() and "Sort: kind asc" not in err
    _, by_kind, err = run(["drains", "list", "--sort", "kind"], env)
    assert "Sort: kind asc" in err.splitlines()
    assert by_kind.splitlines()[0].split()[:2] == ["id", "kind"]


def test_bare_drains_echoes_its_period_and_data_roots(env):
    _, _, err = run(["drains"], env)
    assert {"Period: all time", "Data roots: claude"} <= set(err.splitlines())
    _, _, err = run(["drains", "--since", "2026-10-01"], env)
    assert "Period: 2026-10-01 to 2026-10-30 (custom)" in err.splitlines()


def test_list_sort_avoidable_ranks_by_the_lower_bound(env):
    _, out, _ = run(["drains", "list", "--sort", "avoidable", "--json"], env)
    lows = [r["avoidable_low"] for r in json.loads(out)]
    present = [v for v in lows if v is not None]
    assert present == sorted(present, reverse=True) and lows[:len(present)] == present
    assert present[0] == pytest.approx(1.04)


def test_list_json_has_no_formula_or_detail(env):
    _, out, _ = run(["drains", "list", "--json"], env)
    row = next(r for r in json.loads(out) if r["id"] == "cold-resume")
    assert "formula" not in row and row["attributed"] == pytest.approx(1.20) and row["requests"] == 1


def attributed(env, *argv):
    _, out, err = run(["drains", "list", "--json", *argv], env)
    return next(r for r in json.loads(out) if r["id"] == "cold-resume")["attributed"], err


def test_until_alone_means_everything_up_to_that_day(env):
    cost, err = attributed(env, "--until", "2026-10-29")
    assert cost == 0 and "Period: up to 2026-10-29 (custom)" in err.splitlines()
    assert attributed(env, "--until", "2026-10-30")[0] == pytest.approx(1.20)


def test_since_and_until_and_presets_label_the_period(env):
    _, _, err = run(["drains", "list", "--since", "2026-10-01", "--until", "2026-10-30"], env)
    assert "Period: 2026-10-01 to 2026-10-30 (custom)" in err.splitlines()
    _, _, err = run(["drains", "list", "--period", "week"], env)
    assert "Period: 2026-10-26 to 2026-10-30 (week)" in err.splitlines()


@pytest.mark.parametrize("extra", [["--since", "7d"], ["--until", "2026-10-15"]])
def test_period_with_since_or_until_exits_2(env, extra):
    code, out, err = run(["drains", "list", "--period", "week", *extra], env)
    assert code == 2 and out == "" and "--period cannot be combined" in err


def test_unknown_sort_key_exits_2(env):
    code, out, err = run(["drains", "list", "--sort", "nope"], env)
    assert code == 2 and out == "" and "unknown sort key" in err


def test_show_prints_the_finding_block_with_its_formula(env):
    code, out, err = run(["drains", "show", "cold-resume"], env)
    assert code == 0
    assert "id: cold-resume" in out and "attributed: $1.20" in out
    assert "Period: all time" in err.splitlines()
    assert json.loads(run(["drains", "show", "cold-resume", "--json"], env)[1])["formula"] in out


def test_show_json_is_one_object_and_matches_the_bare_drains_entry(env):
    code, out, _ = run(["drains", "show", "cold-resume", "--json"], env)
    _, bare, _ = run(["drains", "--json"], env)
    assert code == 0 and json.loads(out) == next(f for f in json.loads(bare) if f["id"] == "cold-resume")


def test_show_accepts_an_opportunity_id(env):
    opp = next(d.id for d in findings.all_findings() if d.kind == "opportunity")
    code, out, _ = run(["drains", "show", opp], env)
    assert code == 0 and f"id: {opp}" in out and "kind: opportunity" in out


def test_show_unknown_id_exits_1_and_lists_similar_ids(env):
    code, out, err = run(["drains", "show", "cold-resum"], env)
    assert code == 1 and out == ""
    assert "no item named 'cold-resum'" in err and "similar: cold-resume" in err


def test_bare_drains_still_prints_everything_with_a_deprecation_note(env):
    code, out, err = run(["drains"], env)
    assert code == 0 and "Cold resume: attributed $1.20" in out
    assert "`claude-cost drains` without a subcommand is deprecated" in err


@pytest.mark.parametrize("argv", [["drains", "list"], ["drains", "show", "cold-resume"]])
def test_list_and_show_keep_the_per_detector_progress_line(env, argv):
    from test_progress_commands import Ticking
    out, err = io.StringIO(), io.StringIO()
    assert ingested_main(["today"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0  # builds the store
    assert cli.main(argv, env=env, now=NOW, out=out, err=err, clock=Ticking()) == 0
    assert err.getvalue().count("claude-cost: finding Drains and Opportunities\n") == 1
    assert "finding Drains" not in out.getvalue()


# --- show --by, --since / --until (#229) ---

def test_show_by_project_splits_the_findings_attributed_spend(env):
    code, out, _ = run(["drains", "show", "cold-resume", "--by", "project", "--json"], env)
    rows = json.loads(out)
    assert code == 0 and [r["project"] for r in rows] == ["p"]
    assert rows[0]["cost"] == pytest.approx(1.20) and rows[0]["requests"] == 1 and rows[0]["share"] == 1.0
    _, table, _ = run(["drains", "show", "cold-resume", "--by", "project"], env)
    assert table.splitlines()[0].split() == ["project", "cost", "requests", "share"]


def test_show_by_session_lists_the_sessions_behind_the_finding(env):
    _, out, _ = run(["drains", "show", "cold-resume", "--by", "session", "--json"], env)
    assert [r["session"] for r in json.loads(out)] == ["s1"]


def test_show_by_keeps_the_resolver_error_and_rejects_an_unknown_dimension(env, capsys):
    assert run(["drains", "show", "nope", "--by", "project"], env)[0] == 1
    with pytest.raises(SystemExit) as e:
        run(["drains", "show", "cold-resume", "--by", "weather"], env)
    assert e.value.code == 2 and "session" in capsys.readouterr().err


def test_show_takes_since_and_until(env):
    code, out, err = run(["drains", "show", "cold-resume", "--since", "2026-10-01", "--until", "2026-10-29",
                          "--json"], env)
    assert code == 0 and json.loads(out)["attributed"] == 0
    assert "Period: 2026-10-01 to 2026-10-29 (custom)" in err.splitlines()
    code, out, _ = run(["drains", "show", "cold-resume", "--until", "2026-10-30", "--json"], env)
    assert code == 0 and json.loads(out)["attributed"] == pytest.approx(1.20)


@pytest.mark.parametrize("verb", [["list"], ["show", "cold-resume"]])
def test_until_after_today_exits_2(env, verb):
    code, out, err = run(["drains", *verb, "--until", "2026-10-31"], env)
    assert code == 2 and out == "" and "--until 2026-10-31 is after today (2026-10-30)" in err
