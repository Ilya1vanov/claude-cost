"""`--started-since` on `startup`, `extensions`, `session list` and `project list` (#259).
NOW is 2026-10-30; 1M output tokens = $20."""
import pytest

from helpers import DataRoot, req, skill_listing_line
from test_session_filter import js, run, with_desktop

M = 1_000_000
T = "2026-10-29T12:00"


def write(root, sid, *times, project="-w-shop", **kw):
    """A Session that loads the skill `s-<sid>`, with a $20 Request at each time."""
    listing = skill_listing_line(times[0], {f"s-{sid}": "d" * 200})
    root.write_transcript(project, sid, [req(f"{sid}-{t}", t, output=M, write_1h=1000) for t in times],
                          extra_lines=[listing], cwd="/w/" + project.rsplit("-", 1)[-1], **kw)


@pytest.fixture
def shop(root, desktop, configure):
    """Around T: `old` began before it, continues after it and runs a new Subagent then, and has a
    Side session `side` and a Fork `forked` that began after; `first` (before) is continued in
    `second` (after); `edge` began exactly at T; `new` after it."""
    write(root, "old", "2026-10-29T08:00:00Z", "2026-10-30T09:00:00Z")
    root.write_subagent_transcript("-w-shop", "old", "a1", [req("sub", "2026-10-30T10:00:00Z", output=M)],
                                   meta={"agentType": "Explore"})
    write(root, "side", "2026-10-30T01:00:00Z")
    write(root, "forked", "2026-10-30T02:00:00Z")
    write(root, "first", "2026-10-29T09:00:00Z")
    write(root, "second", "2026-10-30T03:00:00Z")
    write(root, "edge", "2026-10-29T12:00:00Z")
    write(root, "new", "2026-10-30T04:00:00Z", project="-w-lab")
    desktop.write_session("a", "old")
    desktop.write_session("b", "side", spawnedFrom={"sessionId": "local_a", "sideSession": True})
    desktop.write_session("c", "forked", forkedFromSessionId="local_a")
    desktop.write_session("d", "second", priorCliSessionIds=["first"])
    return with_desktop(configure(root), desktop)


def loaded(argv, env):
    return {r["name"].removeprefix("s-") for r in js(["startup", "list", *argv], env)["items"] if r["kind"] == "skill"}


KEPT = {"side", "forked", "edge", "new"}


def test_sessions_are_judged_by_their_first_request(shop):
    assert loaded(["--started-since", T], shop) == KEPT
    assert loaded([], shop) == KEPT | {"old", "first", "second"}
    assert loaded(["--started-since", T], shop) == KEPT  # not the unfiltered computed result
    assert loaded(["--started-since", "2026-10-30T01:30"], shop) == {"forked", "new"}


def test_since_counts_part_of_an_old_session_and_started_since_leaves_it_out(shop):
    def sessions(flag):
        rows = js(["session", "list", flag, T], shop)
        return {r["id"]: r["requests"] for r in rows}
    assert sessions("--since")["old"] == 2  # its own late Request and its new Subagent's
    assert set(sessions("--started-since")) == KEPT


def test_a_new_subagent_of_an_old_session_is_left_out(shop):
    assert [r["name"] for r in js(["extensions", "list", "--kind", "agent"], shop)] == ["Explore"]
    assert js(["extensions", "list", "--kind", "agent", "--started-since", T], shop) == []


def test_show_and_by_are_narrowed(shop):
    one = js(["startup", "show", "s-new", "--started-since", T], shop)
    assert one["loaded"] == 1
    assert [r["project"] for r in js(["startup", "show", "s-new", "--started-since", T, "--by", "project"], shop)] \
        == ["-w-lab"]


@pytest.mark.parametrize("value, echoed", ((None, "any"), ("1d", "2026-10-29"), ("2026-10-29", "2026-10-29"),
                                           (T + "+02:00", "2026-10-29T10:00:00+00:00")))
def test_the_filter_is_echoed_and_in_json(shop, value, echoed):
    flags = [] if value is None else ["--started-since", value]
    for argv in (["startup", "list"], ["extensions", "list"], ["session", "list"], ["project", "list"]):
        code, _, err = run([*argv, *flags], shop)
        assert code == 0 and f"Started since: {echoed}" in err.splitlines()
    assert js(["startup", "list", *flags], shop)["started_since"] == (None if value is None else echoed)


def test_the_lists_keep_lifetime_facts_and_count_only_the_kept_sessions(shop):
    projects = {r["name"]: (r["sessions"], r["cost"]) for r in js(["project", "list", "--started-since", T], shop)}
    assert projects == {"shop": (3, pytest.approx(60.06, abs=0.1)), "lab": (1, pytest.approx(20.02, abs=0.1))}
    edge, = [r for r in js(["session", "list", "--started-since", T, "--since", "2026-10-29", "--until", "2026-10-29"], shop)]
    assert (edge["id"], edge["started"]) == ("edge", "2026-10-29T12:00:00+00:00")


def test_a_known_session_that_began_earlier_is_empty_and_says_so(shop):
    code, out, err = run(["startup", "list", "--started-since", T, "--session", "old", "--session", "new"], shop)
    assert code == 0 and "s-new" in out and "s-old" not in out
    assert ("claude-cost: Session old started 2026-10-29 08:00, before --started-since; "
            "last active 2026-10-30 10:00") in err.splitlines()
    assert "Session new " not in err
    code, out, err = run(["extensions", "list", "--started-since", T, "--session", "second"], shop)
    assert (code, out.split("\n")[1:]) == (0, [""]) and "Session first started 2026-10-29 09:00" in err


def test_it_combines_with_a_period_and_kind(shop):
    assert loaded(["--started-since", T, "--since", "2026-10-30", "--kind", "skill"], shop) == {"side", "forked", "new"}


def test_a_date_starts_at_local_midnight(root, configure, env):
    write(root, "before", "2026-10-29T21:59:00Z")
    write(root, "after", "2026-10-29T22:00:00Z")
    configure(root)
    with open(env["CLAUDE_COST_CONFIG_DIR"] + "/config.toml") as f:
        text = f.read().replace('"UTC"', '"Etc/GMT-2"')
    with open(env["CLAUDE_COST_CONFIG_DIR"] + "/config.toml", "w") as f:
        f.write(text)
    assert loaded(["--started-since", "2026-10-30"], env) == {"after"}


def test_the_first_request_is_the_first_in_the_selected_data_roots(root, configure, tmp_path):
    second = DataRoot(tmp_path / "work")
    write(root, "both", "2026-10-28T08:00:00Z")
    second.write_transcript("-w-shop", "both", [req("later", "2026-10-30T08:00:00Z", output=M)])
    env = configure(root, second)
    assert js(["session", "list", "--started-since", T], env) == []
    assert [r["id"] for r in js(["session", "list", "--started-since", T, "--root", "work"], env)] == ["both"]


@pytest.mark.parametrize("value", ("yesterday", "", "20261001", "2026-10-31", "2026-10-30T13:00"))
def test_a_wrong_value_exits_2_naming_the_flag_and_the_value(shop, value):
    for argv in (["startup", "list"], ["session", "list"], ["extensions", "show", "Explore"]):
        code, out, err = run([*argv, "--started-since", value], shop)
        assert (code, out) == (2, "")
        assert err.startswith("claude-cost: --started-since ") and value in err
        if not value.startswith("2026-10-3"):
            assert "YYYY-MM-DD" in err and "Nd" in err


@pytest.mark.parametrize("argv, lacks", ((["startup", "show", "s-old"], "not loaded"),
                                         (["extensions", "show", "Explore"], "not used")))
def test_show_of_a_known_item_of_older_sessions_only_is_empty(shop, argv, lacks):
    code, out, err = run([*argv, "--started-since", T], shop)
    assert (code, out) == (0, "")
    assert f"{lacks} in 2026-10-24 to 2026-10-30 under the Session filters; " in err
    assert "Started since: 2026-10-29T12:00:00+00:00" in err.splitlines()
    one = js([*argv, "--started-since", T], shop)
    assert one["requests" if "requests" in one else "loaded"] == 0
    assert js([*argv, "--started-since", T, "--by", "project"], shop) == []


def test_an_empty_list_says_the_filters_left_it_empty(shop):
    code, _, err = run(["session", "list", "--started-since", "2026-10-30T11:00"], shop)
    assert code == 0
    assert "claude-cost: no Sessions with Requests in 2026-10-24 to 2026-10-30 under the Session filters" in err


@pytest.fixture
def moved(root, configure):
    """`early` began before T in Project `lab` and later works in `shop`; `late` began after T and
    works in both. Both load skills and run an Explore Subagent in `shop` after T."""
    for name in ("lab", "shop"):  # from before the Period: gives each Project its printed name
        write(root, f"seed-{name}", "2026-09-01T08:00:00Z", project=f"-w-{name}")
    for sid, start in (("early", "2026-10-29T08:00:00Z"), ("late", "2026-10-30T01:00:00Z")):
        write(root, sid, start, project="-w-lab")
        write(root, sid, "2026-10-30T02:00:00Z")
        root.write_subagent_transcript("-w-shop", sid, f"a-{sid}", [req(f"sub-{sid}", "2026-10-30T03:00:00Z", output=M)],
                                       meta={"agentType": "Explore"})
    return configure(root)


BOTH = ["--project", "shop", "--started-since", T]


def test_a_start_is_the_first_request_even_when_project_hides_it(moved):
    assert [(r["id"], r["requests"], r["started"]) for r in js(["session", "list", *BOTH], moved)] \
        == [("late", 2, "2026-10-30T01:00:00+00:00")]
    assert [(r["name"], r["sessions"], r["requests"]) for r in js(["project", "list", *BOTH], moved)] \
        == [("shop", 1, 2)]
    assert loaded(BOTH, moved) == {"late"}
    explore, = js(["extensions", "list", "--kind", "agent", *BOTH], moved)
    assert (explore["invocations"], explore["cost"]) == (1, pytest.approx(20.0))
    # without the start filter both count, so it is `--started-since` that leaves `early` out
    assert loaded(["--project", "shop"], moved) == {"early", "late"}


@pytest.mark.parametrize("argv", (["startup", "list"], ["extensions", "list"], ["session", "list"],
                                  ["project", "list"]))
def test_both_filters_are_echoed_in_order(moved, argv):
    code, _, err = run([*argv, *BOTH], moved)
    lines = err.splitlines()
    i = lines.index("Project: shop")
    assert code == 0 and lines[i + 1] == "Started since: 2026-10-29T12:00:00+00:00"


def test_session_project_and_started_since_all_narrow(moved):
    assert loaded([*BOTH, "--session", "late"], moved) == {"late"}
    code, out, err = run(["startup", "list", *BOTH, "--session", "early"], moved)
    assert (code, out) == (0, "")
    assert "Session early started 2026-10-29 08:00, before --started-since" in err


def test_a_project_of_older_sessions_only_says_so(moved):
    code, out, err = run(["extensions", "list", "--project", "lab", "--started-since", "2026-10-30T02:30"], moved)
    assert code == 0
    assert ("claude-cost: every Session of Project lab started before --started-since; "
            "last active 2026-10-30 01:00") in err.splitlines()
