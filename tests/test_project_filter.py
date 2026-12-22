"""`--project` on `startup`, `extensions`, `session list` and `project list` (#258).
NOW is 2026-10-30; 1M output tokens = $20."""
from pathlib import Path

import pytest

from claude_cost import store, usage
from claude_cost.query import QueryService
from claude_cost.session_filters import LearnedFigureError, Project, SessionFilters
from helpers import (DataRoot, compact_line, deferred_tools_line, mcp_listing_line, req, skill_listing_line,
                     slash_command_line, skill_body_line, tool_use_line)
from test_session_filter import M, costs, js, run

APP, TMP = "-w-app", "-tmp-work-app"  # printed as `w/app` and `work/app`
TREE = "-w-app--claude-worktrees-fix"


def listing(ts, *names, chars=200):
    return skill_listing_line(ts, {n: "d" * chars for n in names})


def write_split(root, last: str):
    """Session `split` is filed under two Projects, its first Request under `APP`; its last one is
    under `last`."""
    root.write_transcript(APP, "split", [req("a1", "2026-10-29T10:00:00Z", output=M, write_1h=20_000)],
                          cwd="/w/app", extra_lines=[listing("2026-10-29T09:59:00Z", "alpha", chars=40_000)])
    root.write_transcript(TMP, "split", [req("t1", "2026-10-29T11:00:00Z", output=M, cache_read=20_000)],
                          cwd="/tmp/work/app")
    root.append_to_transcript(last, "split", [req("z", "2026-10-29T12:00:00Z", cache_read=20_000)])


def startup(env, *flags):
    doc = js(["startup", "list", *flags], env)
    return doc, {r["name"]: r["est_cost"] for r in doc["items"]}


@pytest.mark.parametrize("last", (APP, TMP))
def test_the_two_projects_of_a_stream_add_up_to_the_whole(root, configure, last):
    write_split(root, last)
    env = configure(root)
    whole, items = startup(env)
    app, app_items = startup(env, "--project", APP)
    tmp, tmp_items = startup(env, "--project", TMP)
    assert items["alpha"] > 0 and app_items["alpha"] > 0 and tmp_items["alpha"] > 0
    assert app_items["alpha"] + tmp_items["alpha"] == pytest.approx(items["alpha"])
    assert app["totals"]["est_cost"] + tmp["totals"]["est_cost"] == pytest.approx(whole["totals"]["est_cost"])
    # the conversation before `work/app` began is not Unaccounted there: the first Request is `w/app`'s
    assert app["est_unaccounted_tokens"] == whole["est_unaccounted_tokens"] > 0
    assert tmp["est_unaccounted_tokens"] == 0  # 0: no Stream counts


def test_a_stream_under_two_projects_and_two_data_roots(tmp_path, configure):
    first, second = DataRoot(tmp_path / "claude"), DataRoot(tmp_path / "work")
    write_split(first, TMP)
    second.write_transcript(TMP, "split", [req("w1", "2026-10-29T13:00:00Z", cache_read=20_000)],
                            cwd="/tmp/work/app", extra_lines=[listing("2026-10-29T09:59:00Z", "alpha", chars=40_000)])
    env = configure(first, second)
    for roots in ((), ("--root", "claude")):
        whole, items = startup(env, *roots)
        app, app_items = startup(env, "--project", APP, *roots)
        tmp, tmp_items = startup(env, f"--project={TMP}", *roots)
        assert app_items["alpha"] + tmp_items["alpha"] == pytest.approx(items["alpha"])
        assert tmp["est_unaccounted_tokens"] == 0  # 0: no Stream counts
        assert app["est_unaccounted_tokens"] == whole["est_unaccounted_tokens"]
    _, only = startup(env, "--project", TMP, "--root", "work")
    assert only["alpha"] > 0


@pytest.fixture
def apps(root, configure):
    """`w/app`, its worktree, and `work/app` whose Session `later` uses skills."""
    root.write_transcript(APP, "one", [req("o1", "2026-10-30T01:00:00Z", output=M, write_1h=1000)],
                          cwd="/w/app", extra_lines=[listing("2026-10-30T00:30:00Z", "alpha")])
    root.write_transcript(TREE, "tree", [req("w1", "2026-10-30T02:00:00Z", output=M, write_1h=1000)],
                          cwd="/w/app/.claude/worktrees/fix",
                          extra_lines=[listing("2026-10-30T00:30:00Z", "beta")])
    root.write_transcript(TMP, "later", [req("l1", "2026-10-30T03:00:00Z", output=M, write_1h=1000,
                                             attribution_skill="p:tdd")],
                          cwd="/tmp/work/app", extra_lines=[listing("2026-10-30T00:30:00Z", "gamma")])
    root.write_transcript(APP, "old", [req("x1", "2026-09-01T08:30:00Z", output=M)], cwd="/w/app")
    return configure(root)


@pytest.mark.parametrize("flags", (["--project", "work/app"], ["--project", "/tmp/work/app"],
                                   ["--project", TMP], [f"--project={TMP}"]))
def test_every_form_names_the_same_project(apps, flags):
    assert set(startup(apps, *flags)[1]) == {"gamma"}
    assert set(costs(["extensions", "list", *flags], apps)) == {("skill", "p:tdd")}
    assert [r["id"] for r in js(["session", "list", *flags], apps)] == ["later"]
    assert [r["key"] for r in js(["project", "list", *flags], apps)] == [TMP]
    assert js(["startup", "show", "gamma", *flags], apps)["loaded"] == 1
    assert js(["extensions", "show", "p:tdd", *flags], apps)["cost"] == pytest.approx(20.008)


def test_a_worktree_is_a_project_of_its_own_and_several_add_up(apps):
    assert set(startup(apps, "--project", "w/app")[1]) == {"alpha"}
    assert set(startup(apps, "--project", "app (fix)")[1]) == {"beta"}
    assert set(startup(apps, "--project", "w/app", "--project", TREE)[1]) == {"alpha", "beta"}


def test_the_filter_is_echoed_and_in_json(apps):
    code, _, err = run(["startup", "list"], apps)
    assert code == 0 and err.splitlines()[1:3] == ["Session: all", "Project: all"]
    assert js(["startup", "list"], apps)["projects"] is None
    code, _, err = run(["extensions", "list", "--project", TMP, "--project", "w/app"], apps)
    assert "Project: w/app, work/app" in err.splitlines()
    assert js(["startup", "list", "--project", TMP], apps)["projects"] == ["work/app"]
    for noun in ("session", "project"):
        code, _, err = run([noun, "list"], apps)
        assert "Project: all" in err.splitlines() and "Session:" not in err
        code, _, err = run([noun, "show", "one" if noun == "session" else "w/app"], apps)
        assert "Project:" not in err


def test_a_known_project_with_nothing_in_the_period_is_empty_and_says_when_it_was_active(apps):
    since = ("--since", "2026-10-30T02:30")
    for argv in (["startup", "list"], ["extensions", "list"], ["session", "list"], ["project", "list"]):
        code, _, err = run([*argv, "--project", "w/app", *since, "--json"], apps)
        assert code == 0
        assert "claude-cost: no Requests of Project w/app in 2026-10-30T02:30:00+00:00 to " in err
        assert "last active 2026-10-30 01:00" in err
    assert js(["extensions", "list", "--project", "w/app", *since], apps) == []


@pytest.mark.parametrize("argv", (["startup", "list"], ["extensions", "list"], ["session", "list"],
                                  ["project", "list"], ["startup", "show", "alpha"]))
def test_an_unknown_project_exits_1_and_an_ambiguous_one_2(apps, argv):
    code, out, err = run([*argv, "--project", "w/app", "--project", "nope"], apps)
    assert (code, out) == (1, "") and "claude-cost: no Project 'nope'" in err
    code, out, err = run([*argv, "--project", "app"], apps)
    assert (code, out) == (2, "")
    assert "names more than one Project" in err and "/w/app" in err and "/tmp/work/app" in err


def test_session_list_keeps_the_lifetime_times(root, configure):
    write_split(root, TMP)
    row, = js(["session", "list", "--project", APP], configure(root))
    assert (row["started"], row["last_activity"]) == ("2026-10-29T10:00:00+00:00", "2026-10-29T12:00:00+00:00")
    assert row["requests"] == 1


def test_it_combines_with_session_kind_and_period(apps):
    assert startup(apps, "--project", "w/app", "--session", "later")[1] == {}
    assert set(startup(apps, "--project", "w/app", "--session", "one", "--session", "later")[1]) == {"alpha"}
    assert set(startup(apps, "--project", "w/app", "--kind", "skill", "--period", "all")[1]) == {"alpha"}
    assert set(costs(["extensions", "list", "--project", "work/app", "--kind", "agent"], apps)) == set()


def uses(env, name, *flags):
    return next((r["uses"] for r in js(["startup", "list", "--period", "all", *flags], env)["items"]
                 if r["name"] == name), 0)


def test_uses_and_invocations_of_the_other_project_are_not_counted(root, configure):
    names = [listing("2026-10-29T09:59:00Z", "called", "typed")]
    root.write_transcript(APP, "s", [req("a1", "2026-10-29T10:00:00Z", output=M, write_1h=1000)], cwd="/w/app",
                          extra_lines=[*names, slash_command_line("u1", "2026-10-29T09:59:30Z", "/typed"),
                                       skill_body_line("u2", "2026-10-29T09:59:30Z", "u1")])
    root.write_transcript(TMP, "s", [req("t1", "2026-10-29T11:00:00Z", output=M, write_1h=1000)],
                          cwd="/tmp/work/app",
                          extra_lines=[tool_use_line("2026-10-29T11:00:00Z", "c1", "Skill", {"skill": "called"})])
    env = configure(root)
    assert (uses(env, "typed"), uses(env, "called")) == (1, 1)
    # a typed command has the one Project it is given before anything is narrowed
    assert uses(env, "typed", "--project", APP) + uses(env, "typed", "--project", TMP) == 1
    assert (uses(env, "called", "--project", APP), uses(env, "called", "--project", TMP)) == (0, 1)
    invocations = lambda project: {r["name"]: r["invocations"]
                                   for r in js(["extensions", "list", "--project", project], env)}
    app, tmp = invocations(APP), invocations(TMP)
    assert "called" not in app and tmp["called"] == 1
    assert app.get("typed", 0) + tmp.get("typed", 0) == 1


def test_a_subagent_run_counts_under_the_project_of_its_first_request(root, configure):
    for project, cwd, mid, hour in ((APP, "/w/app", "a", 10), (TMP, "/tmp/work/app", "t", 11)):
        root.write_transcript(project, "s", [req(f"{mid}0", f"2026-10-29T{hour}:00:00Z", output=M)], cwd=cwd,
                              extra_lines=[listing("2026-10-29T09:59:00Z", "alpha")])
        root.write_subagent_transcript(project, "s", "r1", [req(f"{mid}1", f"2026-10-29T{hour}:30:00Z", output=M)],
                                       meta={"agentType": "Explore"})
    env = configure(root)
    runs = lambda project: js(["extensions", "show", "Explore", "--project", project], env)["invocations"]
    assert (runs(APP), runs(TMP)) == (1, 0)
    # without a filter the run is still a use in the Project it always was, so no verdict moves
    used = usage.collect(store.connect(Path(env["CLAUDE_COST_DATA_DIR"]) / "store.sqlite"), 0, float("inf"))
    assert (used.used_in(TMP, "agent", "Explore"), used.used_in(APP, "agent", "Explore")) == (True, False)


@pytest.mark.parametrize("selected", (False, True))
def test_a_service_narrowed_by_project_refuses_learned_figures(root, service_for, tmp_path, selected):
    write_split(root, TMP)
    service_for(root).close()
    narrowed = QueryService(store.connect(tmp_path / "store.sqlite"), "UTC",
                            roots=[root.path] if selected else None,
                            filters=SessionFilters(projects=(Project(APP, APP),)))
    with pytest.raises(LearnedFigureError):
        narrowed.findings()
    assert not narrowed._conn.in_transaction


@pytest.mark.parametrize("noun, item", (("startup", "gamma"), ("extensions", "p:tdd")))
def test_show_of_an_item_the_other_project_has_is_empty_not_unknown(apps, noun, item):
    code, out, err = run([noun, "show", item, "--project", "w/app"], apps)
    assert (code, out) == (0, ""), err
    assert "under the Session filters" in err
    assert run([noun, "show", item, "--project", "w/app", "--by", "model", "--json"], apps)[:2] == (0, "[]\n")
    shown = js([noun, "show", item, "--project", "w/app"], apps)
    assert shown["requests" if noun == "extensions" else "loaded"] == 0


NOTHING_TOGETHER = "claude-cost: no Requests under the Session filters together in "


@pytest.mark.parametrize("noun", ("startup", "extensions", "drains"))
def test_filters_that_select_nothing_together_say_so_with_last_activity(apps, noun):
    code, _, err = run([noun, "list", "--session", "one", "--project", "work/app"], apps)
    note = next(line for line in err.splitlines() if line.startswith(NOTHING_TOGETHER))
    assert code == 0
    assert note.endswith("; last active: Session one 2026-10-30 01:00, Project work/app 2026-10-30 03:00")
    assert NOTHING_TOGETHER not in run([noun, "list", "--session", "one", "--project", "w/app"], apps)[2]
    # one idle filter explains itself
    err = run([noun, "list", "--session", "old", "--project", "work/app", "--period", "week"], apps)[2]
    assert "no Requests of Session old" in err and NOTHING_TOGETHER not in err


@pytest.mark.parametrize("flags", (["--session", "bare"], ["--project", "work/app"],
                                   ["--started-since", "2026-10-30T03:00"]))
def test_project_and_skill_names_are_the_same_under_a_filter(root, configure, flags):
    """`work/app` and `w/app` share a folder name. `tdd` is typed bare in `bare`; only a Request of
    `full`, which the filters hide, shows that it is the Plugin's `p:tdd`."""
    root.write_transcript(APP, "full", [req("f1", "2026-10-30T02:00:00Z", output=M, attribution_skill="p:tdd")],
                          cwd="/w/app")
    root.write_transcript(TMP, "bare", [req("b1", "2026-10-30T03:00:00Z", output=M, attribution_skill="q:x")],
                          cwd="/tmp/work/app",
                          extra_lines=[tool_use_line("2026-10-30T03:00:00Z", "c1", "Skill", {"skill": "tdd"})])
    env = configure(root)
    assert [r["name"] for r in js(["project", "list", *(flags if flags[0] != "--session" else [])], env)
            if r["key"] == TMP] == ["work/app"]
    if flags[0] != "--session":
        assert [r["project"] for r in js(["session", "list", *flags], env)] == ["work/app"]
    assert ("skill", "p:tdd") in costs(["extensions", "list"], env)
    assert set(costs(["extensions", "list", *flags], env)) == {("skill", "p:tdd"), ("skill", "q:x")}
    assert [r["project"] for r in js(["extensions", "show", "q:x", *flags, "--by", "project"], env)] == [TMP]  # keys until #250


def test_an_idle_project_does_not_count_as_an_idle_session(apps):
    """Every Session of `w/app` began too early, which its note words with "Session"; `later` and
    `app (fix)` are both active, never together."""
    code, _, err = run(["startup", "list", "--session", "later", "--project", "w/app", "--project", TREE,
                        "--started-since", "2026-10-30T02:00"], apps)
    assert code == 0 and "every Session of Project w/app started before" in err
    assert NOTHING_TOGETHER in err


def test_session_filters_agree_over_names_a_removed_server_and_a_compaction(root, configure):
    """`split` is filed under two Projects, `early` started the day before; both load a server that is
    removed and a built-in name that is announced again after a compaction."""
    server, builtin = "mcp__Gone__" + "x" * 1_689, "B" * 1_700

    def lines(day):
        at = lambda minute: f"2026-10-{day}T10:0{minute}:00Z"
        return [mcp_listing_line(at(0), {"Gone": "i" * 2_792}), deferred_tools_line(at(0), (server, builtin)),
                mcp_listing_line(at(2), {}, removed=("Gone",), uuid="rm"),
                deferred_tools_line(at(2), (), removed=(server,), uuid="rm"),
                compact_line(f"c{day}", at(4), 20_000, 5_000), deferred_tools_line(at(4), (builtin,), uuid="again")]

    for sid, day in (("split", "29"), ("early", "28")):
        root.write_transcript(APP, sid, [req(f"{sid}-1", f"2026-10-{day}T10:01:00Z", write_1h=12_000)],
                              cwd="/w/app", extra_lines=lines(day))
    root.write_transcript(TMP, "split", [req("t3", "2026-10-29T10:03:00Z", cache_read=12_000),
                                         req("t5", "2026-10-29T10:05:00Z", cache_read=12_000)],
                          cwd="/tmp/work/app")
    env = configure(root)

    def figures(*flags):
        _, items = startup(env, *flags)
        drain = js(["drains", "list", *flags], env)
        (avoidable,) = [f["avoidable_low"] for f in drain if f["id"] == "unused-listing"]
        assert avoidable == pytest.approx(sum(items.values()))
        return items

    def added(*parts):
        return {name: sum(p.get(name, 0.0) for p in parts) for name in set().union(*parts)}

    whole = figures()
    assert set(whole) == {"gone", builtin}
    split, early = figures("--session", "split"), figures("--session", "early")
    assert added(split, early) == pytest.approx(whole)
    app, tmp = figures("--project", APP), figures("--project", TMP)
    assert added(app, tmp) == pytest.approx(whole)
    assert added(figures("--session", "split", "--project", APP), tmp) == pytest.approx(split)
    assert figures("--started-since", "2026-10-29") == pytest.approx(split)
    # the server stops at the compaction: `t3` reads both, `t5` the built-in name (1_000 tokens, $0.20 per 1M) alone
    assert tmp[builtin] == pytest.approx(2 * 1_000 * 2e-7)
