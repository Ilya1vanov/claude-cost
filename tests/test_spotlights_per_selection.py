"""Spotlights under a Data root selection (#168): members, totals, hiding, suggestions, CLI --root."""
import io
import json
import os

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main, DataRoot, req

M = 1_000_000  # $20 on opus-5-5
KEY = r"PROJ-\d+"


@pytest.fixture
def two(tmp_path):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "a1", [req("m1", "2026-10-29T01:00:00Z", output=M)], branch="proj-1")
    a.write_transcript("p", "a2", [req("m2", "2026-10-29T02:00:00Z", output=M)], prompt="x")
    b.write_transcript("p", "b1", [req("m3", "2026-10-29T03:00:00Z", output=M)], branch="proj-1")
    b.write_transcript("p", "b2", [req("m4", "2026-10-29T04:00:00Z", output=M)], branch="proj-2")
    return a, b


def build(service_for, two, selection):
    a, b = two
    paths = {"a": a.path, "b": b.path}
    return service_for(a, b, key_pattern=KEY, selection=[paths[s] for s in selection])


def ids(detail):
    return {s.session_id for s in detail.sessions}


def test_members_and_total_follow_the_selection(service_for, two):
    svc = build(service_for, two, "ab")
    svc.create_spotlight("Mix", ["a2", "b2"])
    assert svc.spotlight("Mix").summary.total == pytest.approx(40.0)
    for sel, want in (("a", {"a2"}), ("b", {"b2"}), ("ab", {"a2", "b2"})):
        d = build(service_for, two, sel).spotlight("Mix")
        assert ids(d) == want
        assert d.summary.total == pytest.approx(20.0 * len(want))
        assert d.summary.sessions == len(want)


def test_included_spotlights_count_only_selected_members(service_for, two):
    svc = build(service_for, two, "ab")
    svc.create_spotlight("Sprint", ["a2"], includes=["PROJ-1"])
    scoped = build(service_for, two, "b").spotlight("Sprint")
    assert ids(scoped) == {"b1"}
    assert [i.sessions for i in scoped.included] == [1]
    assert ids(build(service_for, two, "ab").spotlight("Sprint")) == {"a1", "b1", "a2"}


def test_spotlight_without_members_is_hidden_not_deleted(service_for, two):
    svc = build(service_for, two, "ab")
    svc.create_spotlight("OnlyA", ["a2"])
    names = lambda s: {x.name for x in s.spotlights()}
    assert names(svc) >= {"OnlyA"}
    only_b = build(service_for, two, "b")
    assert "OnlyA" not in names(only_b) and "PROJ-2" in names(only_b)
    assert "OnlyA" in names(build(service_for, two, "ab"))  # reappears, pins untouched
    assert ids(build(service_for, two, "a").spotlight("OnlyA")) == {"a2"}


def test_auto_spotlights_and_suggestions_follow_the_selection(service_for, two):
    only_a = build(service_for, two, "a")
    assert {s.name for s in only_a.spotlights()} == {"PROJ-1"}
    assert ids(only_a.spotlight("PROJ-1")) == {"a1"}
    assert "PROJ-2" not in {g.key for g in only_a.suggestions()}


def cenv(two, configure):
    a, b = two
    env = configure(a, b)
    with open(os.path.join(env["CLAUDE_COST_CONFIG_DIR"], "config.toml"), "a") as f:
        f.write('spotlight_key_pattern = "PROJ-\\\\d+"\n')
    return env


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(["spotlight", *argv], env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_cli_commands_take_root(two, configure):
    env = cenv(two, configure)
    name_a = two[0].path.name
    code, out, _ = run(["list", "--root", name_a], env)
    assert code == 0 and "PROJ-1" in out and "PROJ-2" not in out
    code, out, _ = run(["list"], env)
    assert "PROJ-2" in out
    code, out, _ = run(["show", "PROJ-1", "--root", name_a], env)
    assert code == 0 and "a1" in out and "b1" not in out
    code, out, _ = run(["suggestions", "--root", name_a], env)
    assert code == 0 and "PROJ-2" not in out
    code, out, _ = run(["search", "1", "--root", name_a], env)
    assert code == 0 and "a1" in out and "b1" not in out
    code, _, err = run(["list", "--root", "nope"], env)
    assert code == 1 and "nope" in err


def test_a_spotlight_with_no_members_at_all_stays_visible_under_a_selection(service_for, two):
    build(service_for, two, "ab").create_spotlight("Fresh", [])
    assert "Fresh" in {x.name for x in build(service_for, two, "b").spotlights()}


def test_cli_prints_data_roots_line_in_text_not_in_json(two, configure):
    env = cenv(two, configure)
    name_a = two[0].path.name
    for argv in (["list"], ["show", "PROJ-1"], ["suggestions"], ["search", "1"]):
        _, out, err = run([*argv, "--root", name_a], env)
        assert f"Data roots: {name_a}" in err.splitlines() and "Data roots" not in out, argv
        _, out, _ = run([*argv, "--root", name_a, "--json"], env)
        json.loads(out)  # pure JSON: no Data roots line
