"""`--since/--until` with a date or a date with a time, and `--period all` (#255). NOW is 2026-10-30 12:00Z."""
import io
import json
from datetime import date
from zoneinfo import ZoneInfo

import pytest

from claude_cost import localtime
from conftest import NOW
from helpers import ingested_main, req

M = 1_000_000  # one M output tokens of claude-opus-5-5 is $20


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env(configure, root):
    skill = {"attribution_skill": "tdd"}
    root.write_transcript("proj", "straddles", [
        req("before", "2026-10-20T08:59:59Z", output=M, **skill),
        req("at_since", "2026-10-20T09:00:00Z", output=2 * M, **skill),
        req("at_until", "2026-10-20T18:00:00Z", output=4 * M, **skill),
        req("late", "2026-10-20T23:59:59Z", output=8 * M, **skill)])
    root.write_transcript("proj", "ancient", [req("old", "2026-01-05T10:00:00Z", output=16 * M, **skill)])
    return configure(root)


def cost(env, *args):
    """The cost of the `tdd` skill and the `Period:` line."""
    code, out, err = run(["extensions", "list", "--json", *args], env)
    assert code == 0, err
    return sum(r["cost"] for r in json.loads(out)), err.splitlines()[0]


@pytest.mark.parametrize("args,dollars,line", [
    (["--since", "2026-10-20T09:00"], 280, "Period: 2026-10-20T09:00:00+00:00 to 2026-10-30 (custom)"),
    (["--since", "2026-10-20T09:00:00Z"], 280, "Period: 2026-10-20T09:00:00+00:00 to 2026-10-30 (custom)"),
    (["--since", "2026-10-20T11:00+02:00"], 280, "Period: 2026-10-20T09:00:00+00:00 to 2026-10-30 (custom)"),
    (["--since", "2026-10-20", "--until", "2026-10-20T18:00"], 60,
     "Period: 2026-10-20 to 2026-10-20T18:00:00+00:00 (custom)"),
    (["--since", "2026-10-20", "--until", "2026-10-20"], 300, "Period: 2026-10-20 to 2026-10-20 (custom)"),
    (["--since", "10d", "--until", "2026-10-20T18:00:01"], 140,
     "Period: 2026-10-20 to 2026-10-20T18:00:01+00:00 (custom)"),
    (["--period", "all"], 620, "Period: all time"),
])
def test_the_period_counts_from_its_start_up_to_its_end(env, args, dollars, line):
    assert cost(env, *args) == (dollars, line)


def test_a_time_is_read_in_the_configured_timezone(env, tmp_path):
    cfg = tmp_path / "config" / "config.toml"
    cfg.write_text(cfg.read_text().replace('"UTC"', '"Europe/Berlin"'))
    assert cost(env, "--since", "2026-10-20T11:00", "--until", "2026-10-20T20:00:01") == (
        120, "Period: 2026-10-20T11:00:00+02:00 to 2026-10-20T20:00:01+02:00 (custom)")


def test_a_local_time_that_occurs_twice_means_the_first():
    def parse(text):
        return localtime.parse_time(text, date(2026, 10, 30), ZoneInfo("Europe/Berlin")).isoformat()
    assert parse("2026-10-25T02:30") == "2026-10-25T02:30:00+02:00"
    assert parse("2026-10-25T02:30+01:00") == "2026-10-25T02:30:00+01:00"


@pytest.mark.parametrize("value", ["soon", "20261020", "2026-10-20 09:00", "2026-10-20T09", "2026-10-20T25:00",
                                   "2026-13-01", "2026-10-20T09:00+0200", "2026-10-20T09:00:00.5"])
@pytest.mark.parametrize("flag", ["--since", "--until"])
def test_an_unreadable_time_exits_2_naming_the_flag_value_and_forms(env, flag, value):
    args = [flag, value] if flag == "--since" else ["--since", "20d", flag, value]
    code, out, err = run(["extensions", "list", *args], env)
    assert code == 2 and out == ""
    assert f"{flag} must be YYYY-MM-DD, YYYY-MM-DDTHH:MM[:SS] with an optional Z or ±HH:MM" in err
    assert repr(value) in err
    assert ("Nd" in err) == (flag == "--since")


def test_days_back_is_for_since_alone(env):
    code, _, err = run(["extensions", "list", "--since", "20d", "--until", "1d"], env)
    assert code == 2 and "--until must be YYYY-MM-DD" in err


@pytest.mark.parametrize("args,message", [
    (["--since", "2026-10-30T12:00:01"], "--since 2026-10-30T12:00:01+00:00 is in the future"),
    (["--since", "2026-10-31"], "--since 2026-10-31 is after today (2026-10-30)"),
    (["--since", "2026-10-20T09:00", "--until", "2026-10-20T09:00"], "does not end after it starts"),
    (["--since", "2026-10-20T09:00", "--until", "2026-10-19"], "does not end after it starts"),
    (["--since", "2026-10-20", "--until", "2026-10-20T00:00"], "does not end after it starts"),
    (["--since", "2026-10-20", "--until", "2026-10-31T00:00:01"], "after today (2026-10-30)"),
])
def test_a_future_start_or_an_end_not_after_the_start_exits_2(env, args, message):
    code, out, err = run(["extensions", "list", *args], env)
    assert code == 2 and out == "" and message in err


def test_until_may_be_midnight_ending_today(env):
    assert cost(env, "--since", "2026-10-20", "--until", "2026-10-31T00:00")[0] == 300


def test_json_period_keeps_dates_and_carries_exact_bounds(env):
    def period(*args):
        code, out, err = run(["startup", "list", "--json", *args], env)
        assert code == 0, err
        return json.loads(out)["period"]

    assert period("--since", "2026-10-20") == {"start": "2026-10-20", "end": "2026-10-30"}
    assert period("--since", "2026-10-20T09:00") == {"start": "2026-10-20T09:00:00+00:00", "end": "2026-10-30"}
    assert period("--period", "all") == {"start": None, "end": None}


@pytest.mark.parametrize("command", [
    ["extensions", "list"], ["extensions", "show", "tdd"], ["extensions", "show", "tdd", "--by", "date"],
    ["extensions"], ["skills"], ["startup", "list"], ["startup"], ["drains", "list"],
    ["drains", "show", "cold-resume"], ["drains", "show", "cold-resume", "--by", "project"],
    ["session", "list"], ["session", "show", "ancient"], ["session", "show", "ancient", "--by", "date"],
    ["project", "list"], ["project", "show", "proj"], ["project", "show", "proj", "--by", "date"]])
def test_period_all_works_wherever_there_is_a_period(env, command):
    code, _, err = run([*command, "--period", "all"], env)
    assert code == 0, err
    assert "Period: all time" in err.splitlines()


@pytest.mark.parametrize("noun,item", [("session", "straddles"), ("project", "proj")])
def test_session_and_project_count_an_exact_period(env, noun, item):
    args = ["--since", "2026-10-20T09:00", "--until", "2026-10-20T18:00", "--json"]
    code, out, err = run([noun, "list", *args], env)
    assert code == 0 and [r["cost"] for r in json.loads(out)] == [40]
    assert err.splitlines()[0] == "Period: 2026-10-20T09:00:00+00:00 to 2026-10-20T18:00:00+00:00 (custom)"
    code, out, _ = run([noun, "show", item, *args], env)
    assert code == 0 and json.loads(out)["cost"] == 40


def test_session_and_project_notes_show_exact_bounds(env):
    args = ["--since", "2026-10-21T09:00"]
    bounds = "2026-10-21T09:00:00+00:00 to 2026-10-30"
    assert f"no Sessions with Requests in {bounds}" in run(["session", "list", *args], env)[2]
    assert f"no Requests in {bounds}; last active" in run(["project", "show", "proj", *args], env)[2]


def test_an_unknown_project_points_at_period_all(env):
    code, _, err = run(["project", "show", "nope"], env)
    assert code == 1 and "claude-cost project list --period all --all" in err


@pytest.mark.parametrize("command", [["extensions", "show", "tdd"], ["session", "show", "straddles"],
                                     ["project", "show", "proj"]])
def test_show_by_takes_an_exact_period(env, command):
    code, out, err = run([*command, "--since", "2026-10-20T09:00", "--until", "2026-10-20T18:00",
                          "--by", "date", "--json"], env)
    assert code == 0, err
    assert [(r["date"], r["cost"]) for r in json.loads(out)] == [("2026-10-20", 40)]


def test_bare_drains_takes_a_time(env):
    code, _, err = run(["drains", "--since", "2026-10-20T09:00"], env)
    assert code == 0 and "Period: 2026-10-20T09:00:00+00:00 to 2026-10-30 (custom)" in err.splitlines()
    code, _, err = run(["drains", "--since", "soon"], env)
    assert code == 2 and "--since must be YYYY-MM-DD" in err
    code, _, err = run(["drains", "--since", "2026-10-30T13:00"], env)
    assert code == 2 and "is in the future" in err


def test_drains_until_alone_takes_a_time(env):
    code, _, err = run(["drains", "list", "--until", "2026-10-20T18:00"], env)
    assert code == 0 and "Period: up to 2026-10-20T18:00:00+00:00 (custom)" in err.splitlines()


def test_findings_over_an_exact_period_are_not_mixed_up_with_those_over_whole_days(env, configure, root):
    # cold writes after long breaks: the Cold resume Drain covers each of them
    root.write_transcript("proj", "resumed", [
        req(f"c{hour}", f"2026-10-22T{hour}:00:00Z", write_1h=M, input=10) for hour in ("06", "09", "12")])

    def requests(*args):
        code, out, err = run(["drains", "list", "--json", *args], env)
        assert code == 0, err
        return {f["id"]: f["requests"] for f in json.loads(out) if f["requests"]}

    days = ["--since", "2026-10-22", "--until", "2026-10-22"]
    exact = ["--since", "2026-10-22", "--until", "2026-10-22T11:00"]
    whole = requests(*days)
    part = requests(*exact)
    assert whole != part
    assert requests(*days) == whole and requests(*exact) == part
    assert requests("--period", "all") == requests()
