"""`drains` covers the last 7 days by default, and "unused" in the Unused startup item Drain looks
back at least 30 days (#272). NOW is 2026-10-30 12:00 UTC: the default Period is 10-24 to 10-30 and
the look-back 10-01 to 10-30."""
from datetime import timedelta

import pytest

from claude_cost import findings, web

from conftest import NOW
from helpers import DataRoot, req, skill_listing_line, tool_use_line
from test_session_filter import js, run

UNUSED = "unused-startup-item"
LISTING = {"tdd": "d" * 27_000}


def load(root, ts="2026-10-28T10:00:00Z", sid="load", project="p"):
    """A Session that carries the skill `tdd` and does not use it."""
    root.write_transcript(project, sid, [req(f"{sid}-1", ts, write_1h=100_000)],
                          extra_lines=[skill_listing_line(ts, LISTING)])


def use(root, ts, sid="use", project="p"):
    """A Session that uses `tdd` at `ts` and does not carry it."""
    root.write_transcript(project, sid, [req(f"{sid}-1", ts, write_1h=1_000)],
                          extra_lines=[tool_use_line(ts, f"{sid}-t", "Skill", {"skill": "tdd"})])


def unused(env, *argv):
    """Whether the Drain holds anything: here only `tdd` can be in it."""
    return js(["drains", "show", UNUSED, *argv], env)["attributed"] > 0


@pytest.fixture
def one(root, configure):
    """One Data root, with the item loaded in the default Period."""
    load(root)
    return lambda: configure(root)


def test_drains_covers_the_last_7_days_by_default(root, configure):
    load(root, "2026-10-23T10:00:00Z", "older")
    load(root, "2026-10-24T10:00:00Z", "newer")
    env = configure(root)
    code, _, err = run(["drains", "list"], env)
    assert code == 0 and "Period: 2026-10-24 to 2026-10-30 (last7)" in err
    assert js(["drains", "show", UNUSED], env)["requests"] == 1
    assert js(["drains", "show", UNUSED, "--period", "all"], env)["requests"] == 2
    code, _, err = run(["drains", "list", "--period", "all"], env)
    assert code == 0 and "Period: all time" in err


@pytest.mark.parametrize("command", [["list"], ["show", UNUSED]])
def test_until_without_since_is_a_usage_error(one, command):
    code, out, err = run(["drains", *command, "--until", "2026-10-30"], one())
    assert code == 2 and out == ""
    assert "--until needs --since" in err and f"claude-cost drains {command[0]} --since" in err


def test_a_fixed_drain_drops_out_of_a_bounded_list_and_stays_in_all_time(root, configure):
    load(root, "2026-09-01T10:00:00Z", "old")
    root.write_transcript("p", "now", [req("now-1", "2026-10-28T10:00:00Z", write_1h=1_000)])
    env = configure(root)
    assert js(["drains", "list"], env) == []
    code, out, err = run(["drains", "list"], env)
    assert code == 0 and "no Drains or Opportunities cover a Request in 2026-10-24 to 2026-10-30" in err
    everything = {r["id"]: r for r in js(["drains", "list", "--period", "all"], env)}
    assert everything[UNUSED]["requests"] == 1 and everything["cold-resume"]["requests"] == 0
    code, out, err = run(["drains", "show", UNUSED], env)
    assert code == 0 and out == "" and "has no Requests" in err


@pytest.mark.parametrize("ts, expected", [
    ("2026-10-10T10:00:00Z", False),     # 20 days ago
    ("2026-09-20T10:00:00Z", True),      # 40 days ago
    ("2026-10-01T00:00:00Z", False),     # the first moment of the 30th day back
    ("2026-09-30T23:59:59Z", True),
])
def test_an_item_is_unused_when_not_used_in_the_30_days_up_to_the_end(root, one, ts, expected):
    use(root, ts)
    assert unused(one()) is expected


@pytest.mark.parametrize("ts, expected", [("2026-09-30T22:00:00Z", False), ("2026-09-30T21:59:59Z", True)])
def test_the_look_back_counts_local_days_across_a_clock_change(root, one, ts, expected):
    """Berlin leaves summer time on 10-25: 10-01 starts at 09-30 22:00 UTC, an hour more than
    30 times 24 hours before the end of 10-30."""
    use(root, ts)
    env = one()
    with open(env["CLAUDE_COST_CONFIG_DIR"] + "/config.toml") as f:
        text = f.read()
    with open(env["CLAUDE_COST_CONFIG_DIR"] + "/config.toml", "w") as f:
        f.write(text.replace('"UTC"', '"Europe/Berlin"'))
    assert unused(env) is expected


@pytest.mark.parametrize("ts, expected", [
    ("2026-09-01T00:00:00Z", False),   # the Period ends 09-30: the look-back starts 09-01
    ("2026-08-31T23:59:59Z", True),
    ("2026-10-01T00:00:00Z", True),    # after the end
])
def test_a_past_period_looks_back_from_its_own_end(root, configure, ts, expected):
    load(root, "2026-09-28T10:00:00Z")
    use(root, ts)
    assert unused(configure(root), "--since", "2026-09-24", "--until", "2026-09-30") is expected


@pytest.mark.parametrize("ts, expected", [("2026-09-28T12:00:00Z", False), ("2026-09-28T11:59:59Z", True)])
def test_an_exact_end_looks_back_30_days_from_that_moment(root, configure, ts, expected):
    load(root)
    use(root, ts)
    assert unused(configure(root), "--since", "2026-10-28T00:00", "--until", "2026-10-28T12:00") is expected


@pytest.mark.parametrize("since, expected", [("2026-10-01", True), ("2026-09-01", True), ("2026-08-25", False)])
def test_a_period_of_30_days_or_more_does_not_look_back(root, one, since, expected):
    use(root, "2026-08-25T10:00:00Z")
    assert unused(one(), "--since", since) is expected


def test_an_item_removed_before_the_period_costs_nothing(root, configure):
    load(root, "2026-10-10T10:00:00Z")
    root.write_transcript("p", "now", [req("now-1", "2026-10-28T10:00:00Z", write_1h=1_000)])
    env = configure(root)
    assert js(["drains", "show", UNUSED], env)["attributed"] == 0


def test_the_cost_is_counted_in_the_period_alone(root, one):
    load(root, "2026-10-10T10:00:00Z", "older")
    env = one()
    assert js(["drains", "show", UNUSED], env)["requests"] == 1
    assert "tdd  skill  1 project" in run(["drains", "show", UNUSED], env)[1]


def test_a_use_in_another_data_root_counts_only_when_that_root_is_selected(tmp_path, root, configure):
    other = DataRoot(tmp_path / "other")
    load(root)
    use(other, "2026-10-10T10:00:00Z")
    env = configure(root, other)
    assert not unused(env)
    assert unused(env, "--root", str(root.path))


@pytest.mark.parametrize("flags", [["--session", "load"], ["--started-since", "2026-10-28"], ["--project", "p"]])
def test_the_session_filters_do_not_change_the_verdict(root, one, flags):
    use(root, "2026-10-10T10:00:00Z")
    assert not unused(one(), *flags)


def test_show_by_splits_only_what_is_still_unused(root, one):
    use(root, "2026-10-10T10:00:00Z")
    env = one()
    assert js(["drains", "show", UNUSED, "--by", "project"], env) == []


def page(svc_for, root, path, now=NOW):
    service = svc_for(root)
    client = web.create_app(lambda: service, now=lambda: now).test_client()
    response = client.get(path)
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.parametrize("path", [f"/findings/{UNUSED}?since=7d", "/findings?since=7d"])
def test_the_dashboard_pages_look_back_from_today(root, service_for, path):
    load(root)
    assert "Unused startup item" in page(service_for, root, path)
    assert "$0.80" in page(service_for, root, path)
    use(root, "2026-10-10T10:00:00Z")
    assert "$0.80" not in page(service_for, root, path)


def test_a_stored_page_is_not_served_after_the_day_moves_on(root, service_for):
    """The same `since`, the same data: only the Period's end, so the look-back, has moved."""
    load(root)
    use(root, "2026-10-02T10:00:00Z")
    path = f"/findings/{UNUSED}?since=2026-10-24"
    assert "1 unused startup item in" not in page(service_for, root, path)
    assert "1 unused startup item in" in page(service_for, root, path, now=NOW + timedelta(days=10))


@pytest.mark.parametrize("ts, expected", [("2026-10-10T10:00:00Z", False), ("2026-09-20T10:00:00Z", True)])
def test_the_dashboard_cards_look_back_from_their_period(root, service_for, ts, expected):
    load(root)
    use(root, ts)
    assert (UNUSED in [f.id for f in service_for(root).top_findings("last7", NOW)]) is expected


@pytest.mark.parametrize("argv", [["list"], ["list", "--json"], ["show", UNUSED], ["show", UNUSED, "--json"],
                                  ["show", UNUSED, "--by", "model"], ["list", "--period", "week"]])
def test_list_and_show_say_avoidable_figures_are_not_additive(one, argv):
    code, out, err = run(["drains", *argv], one())
    assert code == 0, err
    assert err.splitlines()[-1] == findings.NOT_ADDITIVE_NOTE
    assert "not additive" not in out


def test_a_refused_drains_command_has_no_note(one):
    code, _, err = run(["drains", "show", "nope"], one())
    assert code == 1 and "not additive" not in err
