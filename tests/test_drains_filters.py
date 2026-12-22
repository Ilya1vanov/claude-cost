"""`--session`, `--project` and `--started-since` on `drains` (#260). NOW is 2026-10-30; 1M 1h cache
write tokens = $8."""
import json
import sqlite3

import pytest

from helpers import req, skill_listing_line, tool_use_line
from test_compact import _ramp_sessions
from test_session_filter import M, js, run, with_desktop

EMPTY = "claude-cost: {} has no Requests in 2026-10-24 to 2026-10-30 under the Session filters; last active {}"
OMITTED = "claude-cost: the detail line and table cover every Request, so they are left out with Session filters"


def cold(root, sid, day, resume, project="-w-shop", **kw):
    """A Cold resume of `resume` tokens, three hours after a 20K first Request."""
    root.write_transcript(project, sid, [
        req(f"{sid}-first", f"2026-10-{day}T10:00:00Z", write_1h=20_000),
        req(f"{sid}-resume", f"2026-10-{day}T13:00:00Z", write_1h=resume)],
        cwd="/w/" + project.rsplit("-", 1)[-1], **kw)


@pytest.fixture
def data(root, desktop, configure):
    cold(root, "old", "28", 150_000)
    cold(root, "new", "30", 200_000, project="-w-lab")
    root.write_transcript("-w-shop", "quiet", [req("quiet-1", "2026-10-29T10:00:00Z", write_1h=20_000)],
                          cwd="/w/shop")
    return with_desktop(configure(root), desktop)


def rows(env, *argv):
    return {r["id"]: r for r in js(["drains", "list", *argv], env)}


def finding(env, *argv, id="cold-resume"):
    return js(["drains", "show", id, *argv], env)


@pytest.mark.parametrize("flags, cost, requests", [
    ([], 2.8, 2),
    (["--session", "old"], 1.2, 1),
    (["--session", "old", "--session", "new"], 2.8, 2),
    (["--project", "lab"], 1.6, 1),
    (["--started-since", "2026-10-29"], 1.6, 1),
    (["--session", "old", "--project", "shop", "--started-since", "2026-10-28"], 1.2, 1),
])
def test_figures_cover_only_the_selected_requests(data, flags, cost, requests):
    row = rows(data, *flags)["cold-resume"]
    assert (row["attributed"], row["requests"]) == (pytest.approx(cost), requests)


def test_the_median_first_request_context_is_not_learned_from_the_selection(data):
    """Median of 20K, 20K, 20K: a fresh start costs $0.16 whatever is selected."""
    assert finding(data, "--session", "old")["avoidable_low"] == pytest.approx(1.2 - 0.16)
    assert finding(data, "--session", "new")["avoidable_low"] == pytest.approx(1.6 - 0.16)


def test_avoidable_is_summed_from_the_selected_requests_not_the_built_finding(root, configure):
    """`small` alone would save less than nothing, so the unfiltered sum is below `old`'s own."""
    cold(root, "old", "28", 150_000)
    root.write_transcript("-w-shop", "small", [
        req("small-first", "2026-10-30T10:00:00Z", write_1h=20_000),
        req("small-resume", "2026-10-30T13:00:00Z", write_1h=5_000, cache_read=100_000)], cwd="/w/shop")
    env = configure(root)
    assert finding(env)["avoidable_low"] == pytest.approx(1.2 - 0.16 - 0.12)
    assert finding(env, "--session", "old")["avoidable_low"] == pytest.approx(1.2 - 0.16)
    assert finding(env, "--session", "small")["avoidable_low"] == 0


def test_a_filtered_result_and_an_unfiltered_one_do_not_replace_each_other(data):
    got = [finding(data, *flags)["attributed"]
           for flags in (["--session", "old"], [], ["--session", "new"], ["--session", "old"], [])]
    assert got == pytest.approx([1.2, 2.8, 1.6, 1.2, 2.8])


def test_a_finding_with_nothing_selected_is_left_out_of_list_and_empty_on_show(data):
    assert "cold-resume" in rows(data)
    assert "cold-resume" not in rows(data, "--session", "quiet")
    code, out, err = run(["drains", "show", "cold-resume", "--session", "quiet"], data)
    assert (code, out) == (0, "")
    assert EMPTY.format("cold-resume", "2026-10-30 13:00") in err.splitlines()
    assert OMITTED not in err
    assert finding(data, "--session", "quiet")["requests"] == 0
    assert finding(data, "--session", "quiet", "--by", "project") == []


def test_a_list_left_empty_says_why(data):
    code, out, err = run(["drains", "list", "--session", "quiet"], data)
    assert code == 0
    assert out.split() == ["id", "kind", "title", "attributed", "avoidable", "requests", "sessions"]
    assert ("claude-cost: no Drains or Opportunities cover a Request in 2026-10-24 to 2026-10-30 under the Session filters"
            in err.splitlines())


def test_by_splits_only_the_selected_requests(data):
    split = finding(data, "--session", "old", "--by", "project")
    assert [(r["project"], r["requests"]) for r in split] == [("shop", 1)]
    assert [r["session"] for r in finding(data, "--project", "lab", "--by", "session")] == ["new"]


@pytest.mark.parametrize("verb", [["list"], ["show", "cold-resume"]])
def test_the_filters_are_echoed(data, verb):
    _, _, err = run(["drains", *verb], data)
    assert err.splitlines()[1:4] == ["Session: all", "Project: all", "Started since: any"]
    _, _, err = run(["drains", *verb, "--session", "old", "--project", "shop", "--started-since", "2026-10-01"],
                    data)
    assert err.splitlines()[1:4] == ["Session: old", "Project: shop", "Started since: 2026-10-01"]


@pytest.mark.parametrize("flags, code, message", [
    (["--session", "nope"], 1, "claude-cost: no Session with id 'nope'"),
    (["--project", "nope"], 1, "claude-cost: no Project 'nope'"),
    (["--started-since", "soon"], 2, "claude-cost: --started-since must be"),
])
def test_a_wrong_value_is_refused_as_on_the_other_nouns(data, flags, code, message):
    got, out, err = run(["drains", "list", *flags], data)
    assert (got, out) == (code, "") and message in err


def test_an_ambiguous_project_exits_2(root, configure):
    for n in ("1", "2"):  # two folders named `app`, so a bare `app` fits both
        root.write_transcript(f"-w-{n}-app", f"s{n}", [req(f"r{n}", "2026-10-30T10:00:00Z")], cwd=f"/w/{n}/app")
    code, out, err = run(["drains", "list", "--project", "app"], configure(root))
    assert (code, out) == (2, "") and "more than one Project" in err


def test_an_unknown_id_exits_1_under_filters(data):
    code, out, err = run(["drains", "show", "nope", "--session", "old"], data)
    assert (code, out) == (1, "") and "no item named 'nope'" in err


def test_an_idle_session_is_named_with_a_past_period(data):
    _, _, err = run(["drains", "list", "--session", "new", "--since", "2026-10-01", "--until", "2026-10-29"], data)
    assert ("claude-cost: no Requests of Session new in 2026-10-01 to 2026-10-29; last active 2026-10-30 13:00"
            in err.splitlines())


# --- the detail line and table, and the Unused startup item verdicts ---

def skill(day, *names):
    return skill_listing_line(f"2026-10-{day}T00:30:00Z", {n: "d" * 20_000 for n in names})


@pytest.fixture
def listed(root, configure):
    """Two Sessions of one Project load `tdd` and `big`; only `user` uses `tdd`."""
    for sid, extra in (("user", [tool_use_line("2026-10-29T10:06:00Z", "t1", "Skill", {"skill": "tdd"})]),
                       ("other", [])):
        root.write_transcript("-w-shop", sid, [
            req(f"{sid}-1", "2026-10-29T10:00:00Z", write_1h=100_000),
            req(f"{sid}-2", "2026-10-29T10:05:00Z", cache_read=1_000_000),
        ], extra_lines=[skill("29", "tdd", "big"), *extra], cwd="/w/shop")
    return configure(root)


def test_unused_verdicts_stay_those_of_every_session(listed):
    """`other` never used `tdd`, but the Project did: only `big` is charged to it, as unfiltered."""
    everything = finding(listed, id="unused-startup-item")
    one = finding(listed, "--session", "other", id="unused-startup-item")
    assert "1 unused startup item in 1 project" in everything["detail"]
    assert one["avoidable_low"] == pytest.approx(everything["avoidable_low"] / 2)
    assert one["requests"] == 2


def test_show_leaves_out_the_detail_and_table_and_says_so(listed):
    _, plain, err = run(["drains", "show", "unused-startup-item"], listed)
    assert "unused startup item in" in plain and "\nbig  skill  " in plain and OMITTED not in err
    code, out, err = run(["drains", "show", "unused-startup-item", "--session", "other"], listed)
    assert code == 0 and "unused startup item in" not in out and "\nbig  skill  " not in out
    assert out.splitlines()[-1].startswith("avoidable = ")  # the formula stays
    assert OMITTED in err.splitlines()
    one = finding(listed, "--session", "other", id="unused-startup-item")
    assert one["detail"] == ""
    assert OMITTED not in run(["drains", "show", "unused-startup-item", "--session", "other", "--by", "project"],
                              listed)[2]


# --- the Compact threshold ---

def test_the_compact_threshold_is_learned_from_every_request(root, configure):
    """`big` has no compaction of its own: alone, no threshold could be learned."""
    _ramp_sessions(root, 20)
    root.write_transcript("p", "big", [req(f"big-{k}", f"2026-10-30T10:0{k}:00Z", cache_read=1_000_000)
                                       for k in range(5)])
    env = configure(root)
    learned = run(["compact", "--json"], env)[1]
    one = finding(env, "--session", "big", id="oversized-context")
    per_session = {r["session"]: r["cost"] for r in finding(env, "--by", "session", id="oversized-context")}
    assert one["requests"] == 5 and one["attributed"] == pytest.approx(per_session["big"])
    assert one["avoidable_low"] > 0
    assert run(["compact", "--json"], env)[1] == learned


# --- the same Requests as the other nouns count ---

@pytest.fixture
def linked(root, desktop, configure):
    """Cold resumes in: `first` continued in `main`, with a Subagent, a Side session and a Fork; and
    `split`, a Session with a resume under each of two Projects."""
    cold(root, "first", "27", 110_000)
    cold(root, "main", "28", 120_000)
    root.write_subagent_transcript("-w-shop", "main", "a1", [
        req("sub-first", "2026-10-28T13:10:00Z", write_1h=20_000),
        req("sub-resume", "2026-10-28T16:00:00Z", write_1h=130_000)], meta={"agentType": "Explore"})
    cold(root, "side", "29", 140_000)
    cold(root, "forked", "29", 150_000)
    cold(root, "split", "30", 160_000)
    root.write_transcript("-w-lab", "split", [req("split-lab", "2026-10-30T16:30:00Z", write_1h=170_000)],
                          cwd="/w/lab")
    desktop.write_session("a", "main", priorCliSessionIds=["first"])
    desktop.write_session("b", "side", spawnedFrom={"sessionId": "local_a", "sideSession": True})
    desktop.write_session("c", "forked", forkedFromSessionId="local_a")
    return with_desktop(configure(root), desktop)


@pytest.mark.parametrize("flags, cold_tokens", [
    ([], 110 + 120 + 130 + 140 + 150 + 160 + 170),
    (["--session", "main"], 110 + 120 + 130),    # both transcripts and the Subagent; no Side session or Fork
    (["--session", "first"], 110 + 120 + 130),
    (["--session", "side"], 140),
    (["--project", "shop"], 110 + 120 + 130 + 140 + 150 + 160),
    (["--project", "lab"], 170),                 # with `shop`, the whole: `split` is filed under both
    (["--started-since", "2026-10-29"], 140 + 150 + 160 + 170),
    (["--session", "main", "--session", "split", "--project", "lab", "--started-since", "2026-10-29"], 170),
])
def test_the_selected_requests_are_those_the_other_nouns_count(linked, flags, cold_tokens):
    assert finding(linked, *flags)["attributed"] == pytest.approx(cold_tokens * 1000 * 8 / M)


# --- learned figures ---

def test_filtered_runs_leave_the_learned_figures_as_they_were(linked, tmp_path):
    def learned():
        [path] = tmp_path.rglob("*.sqlite")
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT key, value FROM meta ORDER BY key").fetchall()

    for scoped in ([], ["--root", "claude"]):
        run(["drains", "list", *scoped], linked)
        before = learned()
        for flags in (["--session", "side"], ["--project", "lab"], ["--started-since", "1d"]):
            assert run(["drains", "list", *flags, *scoped], linked)[0] == 0
        assert learned() == before
