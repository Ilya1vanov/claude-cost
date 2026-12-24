"""`session` and `project` `list`/`show` (#256). NOW is 2026-10-30; 1M output tokens = $20."""
import io
import json

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import DataRoot, ingested_main, req

M = 1_000_000


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def js(argv, env):
    code, out, err = run([*argv, "--json"], env)
    assert code == 0, err
    return json.loads(out)


@pytest.fixture
def shop(root, desktop, configure):
    """`main-1` is continued in `main-2` and has a Subagent, a Side session `side` and a Fork `forked`.
    `old` was last active before the default Period."""
    root.write_transcript("-w-shop", "main-1", [req("m1", "2026-10-29T10:00:00Z", output=M)],
                          cwd="/w/shop", title="Fix\n  the   cart")
    root.write_transcript("-w-shop", "main-2", [req("m2", "2026-10-30T09:00:00Z", output=M)], cwd="/w/shop")
    root.write_subagent_transcript("-w-shop", "main-1", "a1", [req("m3", "2026-10-29T11:00:00Z", output=M)],
                                   meta={"agentType": "Explore"})
    root.write_transcript("-w-shop", "side", [req("m4", "2026-10-30T01:00:00Z", output=M // 2)], cwd="/w/shop")
    root.write_transcript("-w-shop", "forked", [req("m5", "2026-10-30T02:00:00Z", output=M // 4)], cwd="/w/shop")
    root.write_transcript("-w-api", "old", [req("m6", "2026-09-01T08:30:00Z", output=M)], cwd="/w/api")
    desktop.write_session("a", "main-2", priorCliSessionIds=["main-1"])
    desktop.write_session("b", "side", spawnedFrom={"sessionId": "local_a", "sideSession": True})
    desktop.write_session("c", "forked", forkedFromSessionId="local_a")
    env = configure(root)
    cfg = env["CLAUDE_COST_CONFIG_DIR"] + "/config.toml"
    with open(cfg, "a") as f:
        f.write(f'desktop_session_stores = ["{desktop.path.parent.parent}"]\n')
    return env


def test_session_list_is_costliest_first_with_every_column(shop):
    code, out, err = run(["session", "list"], shop)
    lines = out.splitlines()
    assert code == 0
    assert lines[0].split() == ["id", "name", "project", "started", "last", "activity", "cost", "requests", "share",
                                "main", "peak", "context"]
    assert [l.split()[0] for l in lines[1:]] == ["main-1", "side", "forked"]
    assert "Fix the cart" in lines[1] and "2026-10-29 10:00" in lines[1] and "2026-10-30 09:00" in lines[1]
    assert "Period: 2026-10-24 to 2026-10-30 (last7)" in err.splitlines()
    assert "Sort: cost desc" in err.splitlines() and "Data roots: claude" in err.splitlines()


def test_session_json_has_the_figures_times_and_link(shop):
    main, side, fork = js(["session", "list"], shop)
    assert main == {"id": "main-1", "name": "Fix\n  the   cart", "project": "shop",
                    "started": "2026-10-29T10:00:00+00:00", "last_activity": "2026-10-30T09:00:00+00:00",
                    "cost": pytest.approx(60.0), "requests": 3, "share": pytest.approx(60 / 75),
                    "parent": None, "link": None, "main_peak_context": 0}
    assert (side["parent"], side["link"], side["cost"]) == ("main-1", "side", pytest.approx(10.0))
    assert (fork["parent"], fork["link"], fork["cost"]) == ("main-1", "fork", pytest.approx(5.0))


@pytest.mark.parametrize("given", ["main-1", "main-2"])
def test_session_show_by_any_transcript_counts_subagents_not_side_sessions_or_forks(shop, given):
    shown = js(["session", "show", given], shop)
    assert (shown["id"], shown["requests"], shown["cost"]) == ("main-1", 3, pytest.approx(60.0))


def test_session_show_text_keeps_a_title_on_one_line(shop):
    _, out, _ = run(["session", "show", "main-2"], shop)
    assert "name: Fix the cart" in out.splitlines() and "last activity: 2026-10-30 09:00" in out.splitlines()


def test_a_period_counts_requests_by_their_own_time_and_started_stays_the_first_request(shop):
    shown = js(["session", "show", "main-1", "--since", "2026-10-30"], shop)
    assert (shown["requests"], shown["started"]) == (1, "2026-10-29T10:00:00+00:00")


def test_session_show_by_splits_its_cost(shop):
    rows = js(["session", "show", "main-2", "--by", "date"], shop)
    assert [(r["date"], r["requests"]) for r in rows] == [("2026-10-30", 1), ("2026-10-29", 2)]
    rows = js(["project", "show", "shop", "--by", "session"], shop)
    assert [r["session"] for r in rows] == ["main-1", "side", "forked"]
    _, out, _ = run(["project", "show", "shop", "--by", "session"], shop)
    assert len(out.splitlines()) == 4 and "Fix the cart" in out


@pytest.mark.parametrize("argv", [["session", "show", "main-1", "--by", "session"],
                                  ["project", "show", "shop", "--by", "project"]])
def test_by_refuses_the_dimension_that_would_give_one_row(shop, argv, capsys):
    with pytest.raises(SystemExit) as e:
        run(argv, shop)
    assert e.value.code == 2 and "invalid choice" in capsys.readouterr().err


@pytest.mark.parametrize("given", ["nope", "main", "Fix the cart"])
def test_an_unknown_session_exits_1_and_names_the_last_ingest(shop, given):
    code, out, err = run(["session", "show", given], shop)
    last = err.strip().splitlines()[-1]
    assert code == 1 and out == ""
    assert given in last and "last ingest 20" in last and "claude-cost ingest" in last


@pytest.mark.parametrize("noun,item", [("session", "old"), ("project", "api")])
def test_a_known_item_with_nothing_in_the_period_exits_0_and_says_when_it_was_active(shop, noun, item):
    code, out, err = run([noun, "show", item, "--json"], shop)
    assert code == 0 and (json.loads(out)["cost"], json.loads(out)["requests"]) == (0, 0)
    assert "last active 2026-09-01 08:30" in err
    code, out, err = run([noun, "show", item, "--by", "model"], shop)
    assert code == 0 and out == "" and "last active 2026-09-01 08:30" in err
    assert run([noun, "show", item, "--by", "model", "--json"], shop)[1] == "[]\n"
    code, out, err = run([noun, "show", item], shop)
    assert code == 0 and out == "" and "last active 2026-09-01 08:30" in err


def test_project_list_counts_sessions_and_requests(shop):
    code, out, err = run(["project", "list"], shop)
    assert code == 0 and out.splitlines()[0].split() == ["name", "path", "sessions", "last", "activity",
                                                         "cost", "requests", "share"]
    [row] = js(["project", "list"], shop)
    assert row == {"name": "shop", "path": "/w/shop", "key": "-w-shop", "sessions": 3,
                    "last_activity": "2026-10-30T09:00:00+00:00", "cost": pytest.approx(75.0),
                    "requests": 5, "share": pytest.approx(1.0)}
    month = js(["project", "list", "--since", "90d", "--sort", "name"], shop)
    assert [p["name"] for p in month] == ["api", "shop"]


@pytest.mark.parametrize("given", ["shop", "/w/shop", "/w/shop/", "-w-shop"])
def test_project_show_takes_a_name_a_path_or_the_encoded_folder_name(shop, given):
    assert js(["project", "show", given], shop)["key"] == "-w-shop"


@pytest.mark.parametrize("given", ["nope", "/w/nope", "-w-nope"])
def test_an_unknown_project_exits_1(shop, given):
    code, out, err = run(["project", "show", given], shop)
    assert code == 1 and out == "" and f"no Project {given!r}" in err


@pytest.fixture
def twins(root, configure):
    """Projects whose folder names collide, one of them under HOME."""
    def add(cwd, n):
        key = cwd.replace("/", "-").replace(".", "-")
        root.write_transcript(key, f"s{n}", [req(f"m{n}", "2026-10-30T01:00:00Z", output=M)], cwd=cwd)
        return key, cwd

    env = configure(root)
    cwds = ["/w/a/api", "/w/b/api", "/w/a/repo/.claude/worktrees/fix", "/w/b/repo/.claude/worktrees/fix",
            "/w/a/repo/.claude/worktrees/fix/sub", env["HOME"] + "/code/tool", "/w/x y/two"]
    env["KEYS"] = json.dumps([add(cwd, n) for n, cwd in enumerate(cwds)])
    return env


def test_printed_names_are_unique_and_every_printed_value_pastes_back(twins):
    rows = js(["project", "list"], twins)
    assert len({r["name"] for r in rows}) == len(rows) == len(json.loads(twins["KEYS"]))
    for row in rows:
        for given in (row["name"], row["path"], row["key"]):
            assert js(["project", "show", given], twins)["key"] == row["key"], given


@pytest.mark.parametrize("given,paths", [("api", ["/w/a/api", "/w/b/api"]),
                                         ("repo (fix)", ["/w/a/repo/.claude/worktrees/fix",
                                                         "/w/b/repo/.claude/worktrees/fix"])])
def test_an_ambiguous_project_name_exits_2_and_lists_paths(twins, given, paths):
    code, out, err = run(["project", "show", given], twins)
    assert code == 2 and out == ""
    assert [l.strip() for l in err.splitlines() if l.startswith("  ")] == paths


def test_project_paths_can_be_relative_or_under_home(twins, monkeypatch, tmp_path):
    assert js(["project", "show", "~/code/tool"], twins)["path"].endswith("/code/tool")
    home = tmp_path / "home"
    (home / "code" / "tool").mkdir(parents=True)
    monkeypatch.chdir(home / "code")
    # tmp_path may sit behind a symlink: the shell reports the resolved directory
    assert run(["project", "show", "./tool"], twins)[0] == 0


def test_a_key_that_looks_like_an_option_works_before_other_flags(root, configure):
    root.write_transcript("-home-me-x", "s", [req("m1", "2026-10-30T01:00:00Z", output=M)], cwd="/home/me/x")
    env = configure(root)
    code, out, err = run(["project", "show", "-home-me-x", "--json"], env)
    assert code == 0 and json.loads(out)["key"] == "-home-me-x", err


def test_a_session_or_project_of_an_unselected_root_is_unknown(shop, tmp_path, configure, root):
    other = DataRoot(tmp_path / "other")
    other.write_transcript("-w-far", "far", [req("f1", "2026-10-30T01:00:00Z", output=M)], cwd="/w/far")
    env = configure(root, other)
    assert run(["session", "show", "far", "--root", "claude"], env)[0] == 1
    assert run(["project", "show", "far", "--root", "claude"], env)[0] == 1
    assert run(["session", "show", "far", "--root", "other"], env)[0] == 0


def test_list_is_cut_to_30_rows_with_top_and_all(root, configure):
    for n in range(32):
        root.write_transcript("-w-p", f"s{n:02}", [req(f"m{n}", "2026-10-30T01:00:00Z", output=1000 + n)])
    env = configure(root)
    code, out, err = run(["session", "list"], env)
    assert len(out.splitlines()) == 31 and "showing 30 of 32 Sessions" in err
    assert len(run(["session", "list", "--all"], env)[1].splitlines()) == 33
    assert len(run(["session", "list", "--top", "2"], env)[1].splitlines()) == 3
    with pytest.raises(SystemExit) as e:
        run(["session", "list", "--top", "2", "--all"], env)
    assert e.value.code == 2


@pytest.mark.parametrize("noun", ["session", "project"])
def test_the_noun_alone_prints_its_help_and_exits_2(shop, noun):
    code, out, err = run([noun], shop)
    assert code == 2 and out == "" and f"usage: claude-cost {noun}" in err


@pytest.fixture
def moved(root, configure):
    """Session `split` alone, filed under two Projects; one working directory is kept for it."""
    root.write_transcript("-w-app", "split", [req("a1", "2026-10-29T10:00:00Z", output=M)], cwd="/w/app")
    root.write_transcript("-w-lab", "split", [req("l1", "2026-10-29T11:00:00Z", output=M)], cwd="/w/lab")
    return configure(root)


@pytest.mark.parametrize("given,key", [("/w/app", "-w-app"), ("-w-app", "-w-app"), ("app", "-w-app"),
                                       ("/w/lab", "-w-lab"), ("-w-lab", "-w-lab")])
def test_one_session_under_two_projects_leaves_each_its_own_folder(moved, given, key):
    assert js(["project", "show", given], moved)["key"] == key
    assert [p["key"] for p in js(["project", "list", "--project", given], moved)] == [key]


def test_a_project_does_not_take_another_projects_folder(moved):
    assert {p["key"]: (p["name"], p["path"]) for p in js(["project", "list"], moved)} \
        == {"-w-app": ("app", "/w/app"), "-w-lab": ("-w-lab", None)}


def test_a_session_is_shown_under_the_project_of_its_first_counted_request(moved):
    project = lambda *flags: js(["session", "show", "split", *flags], moved)["project"]
    assert project() == "app"
    assert project("--since", "2026-10-29T10:30") == "-w-lab"
    assert project("--since", "2026-10-29T12:00") == "app"  # nothing counted: the first ever
    assert js(["session", "list", "--since", "2026-10-29T10:30"], moved)[0]["project"] == "-w-lab"


@pytest.mark.parametrize("argv, said", ((["--since", "-5d"], "'-5d'"), (["-json"], "-json")))
def test_a_wrong_dashed_word_after_the_project_is_named_as_typed(shop, capsys, argv, said):
    try:
        code, out, err = run(["project", "show", "-w-shop", *argv], shop)
    except SystemExit as e:  # argparse writes to the real stderr
        code, out, err = e.code, "", capsys.readouterr().err
    assert (code, out) == (2, "")
    assert said in err and "\0" not in err and "x00" not in err
