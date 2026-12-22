"""`show --by project` prints the name `--project` takes (#274). NOW is 2026-10-30."""
import pytest

from helpers import DataRoot, req, skill_listing_line
from test_session_filter import js, run

SPLIT = [("startup", "skill/review"), ("extensions", "skill/review"), ("drains", "cold-resume")]
# key -> printed name: folder names that collide, in one Data root or across two; a worktree; a
# Project with no recorded folder
NAMES = {"-w-a-api": "a/api", "-w-b-api": "b/api", "-w-repo--claude-worktrees-fix": "repo (fix)",
         "-w-bare": "-w-bare"}


@pytest.fixture
def apps(root, tmp_path, configure):
    """One Session per Project, each with a Cold resume under the `review` skill; `-w-b-api`'s is in
    a second Data root."""
    other = DataRoot(tmp_path / "other")
    cwds = {"-w-a-api": "/w/a/api", "-w-b-api": "/w/b/api",
            "-w-repo--claude-worktrees-fix": "/w/repo/.claude/worktrees/fix", "-w-bare": None}
    for key, cwd in cwds.items():
        sid = "s" + key
        (other if key == "-w-b-api" else root).write_transcript(key, sid, [
            req(f"{sid}-1", "2026-10-29T10:00:00Z", write_1h=20_000, attribution_skill="review"),
            req(f"{sid}-2", "2026-10-29T13:00:00Z", write_1h=150_000, attribution_skill="review")],
            cwd=cwd, extra_lines=[skill_listing_line("2026-10-29T09:00:00Z", {"review": "r" * 300})])
    return configure(root, other)


def by_project(env, noun, item, *flags):
    return {r["key"]: r["project"] for r in js([noun, "show", item, *flags, "--by", "project"], env)}


@pytest.mark.parametrize("noun,item", SPLIT)
def test_rows_have_the_printed_name_and_the_encoded_one_as_key(apps, noun, item):
    assert by_project(apps, noun, item) == NAMES
    _, out, _ = run([noun, "show", item, "--by", "project"], apps)
    header, *rows = out.splitlines()
    assert header.split()[0] == "project"
    assert sorted(r.split("  ")[0] for r in rows) == sorted(NAMES.values())


def test_the_names_are_those_project_list_prints(apps):
    assert {r["key"]: r["name"] for r in js(["project", "list"], apps)} == NAMES


@pytest.mark.parametrize("flags,keys", [
    (["--root", "claude"], ["-w-a-api", "-w-bare", "-w-repo--claude-worktrees-fix"]),
    (["--project", "a/api"], ["-w-a-api"]),
    (["--session", "s-w-a-api"], ["-w-a-api"]),
    (["--since", "2026-10-29", "--started-since", "2026-10-29"], sorted(NAMES))])
@pytest.mark.parametrize("noun,item", SPLIT)
def test_a_name_stays_the_same_whatever_narrows_the_rows(apps, noun, item, flags, keys):
    assert by_project(apps, noun, item, *flags) == {k: NAMES[k] for k in keys}


@pytest.mark.parametrize("key", NAMES)
def test_every_printed_value_and_the_key_work_in_project_on_every_noun(apps, key):
    for given in (NAMES[key], key):
        for noun, item in SPLIT:
            assert list(by_project(apps, noun, item, "--project", given)) == [key]
            assert run([noun, "list", "--project", given], apps)[0] == 0
        assert [r["id"] for r in js(["session", "list", "--project", given], apps)] == ["s" + key]
        assert [r["key"] for r in js(["project", "list", "--project", given], apps)] == [key]
        assert js(["project", "show", given], apps)["key"] == key


def test_session_show_names_each_project_of_its_requests(root, configure):
    for key, cwd, n in (("-w-a-api", "/w/a/api", 1), ("-w-b-api", "/w/b/api", 2)):
        root.write_transcript(key, "split", [req(f"m{n}", f"2026-10-29T1{n}:00:00Z", output=n)], cwd=cwd)
    env = configure(root)
    got = by_project(env, "session", "split")
    assert len(set(got.values())) == 2
    for key, name in got.items():
        assert js(["project", "show", name], env)["key"] == key
