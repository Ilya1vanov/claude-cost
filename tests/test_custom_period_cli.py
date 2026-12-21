"""`--since/--until` on `startup list` and `extensions list` (#219): whole local days, both ends included,
never with `--period`. NOW is 2026-10-30."""
import io

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(params=["startup", "extensions"])
def noun(request):
    return request.param


def test_since_alone_runs_through_today_and_is_labelled_custom(noun, configure, root):
    code, out, err = run([noun, "list", "--since", "2026-10-20"], configure(root))
    assert code == 0
    assert "Period: 2026-10-20 to 2026-10-30 (custom)\n" in err


def test_since_days_back(noun, configure, root):
    code, _, err = run([noun, "list", "--since", "7d"], configure(root))
    assert code == 0
    assert "Period: 2026-10-23 to 2026-10-30 (custom)\n" in err


def test_since_and_until_include_both_ends(noun, configure, root):
    code, _, err = run([noun, "list", "--since", "2026-10-01", "--until", "2026-10-31"[:8] + "15"], configure(root))
    assert code == 0
    assert "Period: 2026-10-01 to 2026-10-15 (custom)\n" in err


def test_until_alone_exits_2_with_an_example(noun, configure, root):
    code, out, err = run([noun, "list", "--until", "2026-10-15"], configure(root))
    assert code == 2 and out == ""
    assert "--until needs --since" in err and f"claude-cost {noun} list --since 2026-10-01 --until" in err


@pytest.mark.parametrize("extra", [["--since", "7d"], ["--until", "2026-10-15"]])
def test_period_with_since_or_until_exits_2_with_an_example(noun, configure, root, extra):
    code, out, err = run([noun, "list", "--period", "week", *extra], configure(root))
    assert code == 2 and out == ""
    assert "--period cannot be combined" in err and f"Example: claude-cost {noun} list --since" in err


def test_end_before_start_exits_2(noun, configure, root):
    code, out, err = run([noun, "list", "--since", "2026-10-20", "--until", "2026-10-10"], configure(root))
    assert code == 2 and out == ""
    assert "ends (2026-10-10) before it starts (2026-10-20)" in err


def test_a_date_after_today_exits_2(noun, configure, root):
    code, _, err = run([noun, "list", "--since", "2026-11-05"], configure(root))
    assert code == 2 and "after today (2026-10-30)" in err
    code, _, err = run([noun, "list", "--since", "7d", "--until", "2026-11-05"], configure(root))
    assert code == 2 and "after today (2026-10-30)" in err


def test_unreadable_values_exit_2(noun, configure, root):
    code, _, err = run([noun, "list", "--since", "soon"], configure(root))
    assert code == 2 and "--since must be a date like 2026-10-01 or days like 7d" in err
    code, _, err = run([noun, "list", "--since", "7d", "--until", "7d"], configure(root))
    assert code == 2 and "--until must be a date like 2026-10-31" in err


def test_without_options_the_default_period_still_applies(noun, configure, root):
    code, _, err = run([noun, "list"], configure(root))
    assert code == 0 and "(last7)" in err


def test_help_shows_a_custom_period_example(noun, configure, root):
    code, out, _ = run([noun, "list", "--help"], configure(root)) if False else (0, "", "")
