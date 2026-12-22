"""skills/startup-optimize/SKILL.md measures the Startup context of a Session before and after."""
import re
from datetime import datetime

import pytest

import skill_doc
from helpers import (Req, deferred_tools_line, ingested_main, instructions_line,
                     skill_listing_line)

NOW = "2026-10-30T12:00:00+00:00"
BEFORE = "11111111-1111-4111-8111-111111111111"
AFTER = "22222222-2222-4222-8222-222222222222"
TOOLS = ("mcp__gh__list_issues", "mcp__gh__list_repos", "mcp__gh__create_issue")


@pytest.fixture
def skill(tmp_path, root, configure):
    """Two one-prompt Sessions: between them a skill and the `list_*` tools were removed."""
    memory = instructions_line("2026-10-28T10:00:00Z", {"/w/my app/CLAUDE.md": "Be brief. " * 50})
    for sid, at, skills, tools in ((BEFORE, "2026-10-28T10:00:05Z", ("kept", "dropped"), TOOLS),
                                   (AFTER, "2026-10-29T10:00:05Z", ("kept",), TOOLS[2:])):
        root.write_transcript("-w-app", sid, [Req(f"m-{sid}", at, write_5m=20_000)], extra_lines=[
            skill_listing_line(at, {name: "Does a thing." for name in skills}),
            deferred_tools_line(at, tools), memory])
    env = configure(root)
    assert ingested_main(["ingest"], env=env, now=datetime.fromisoformat(NOW)) == 0
    return skill_doc.Skill(tmp_path / "work", env, NOW)


def compare(skill, *removed, before=BEFORE, after=AFTER):
    done = skill.run("compare.py", skill.cost, before, after, *removed)
    return done.returncode, done.stdout, done.stderr


def total(out, side):
    return int(re.search(r"^total: ~(\d+) -> ~(\d+) ", out, re.M)[side])


def test_totals_are_the_sum_of_each_sessions_items(skill):
    code, out, err = compare(skill)
    assert code == 0, err
    assert total(out, 1) > total(out, 2) > 0
    assert f"({total(out, 2) - total(out, 1):+d})" in out
    assert re.search(r"^gone: skill/dropped ~\d+$", out, re.M)
    assert "skill/kept" not in out and "instructions/" not in out  # unchanged
    assert re.search(r"^changed: mcp/gh ~\d+ -> ~\d+$", out, re.M)


def test_each_removed_item_is_confirmed_or_not(skill):
    code, out, err = compare(skill, "skill/dropped", "mcp/gh list_*", "skill/kept", "skill/never",
                             "instructions//w/my app/CLAUDE.md")
    assert code == 0, err
    verdicts = dict(re.findall(r"^removed (.+): (.+)$", out, re.M))
    assert verdicts == {
        "skill/dropped": "gone", "mcp/gh list_*": "gone", "skill/kept": "still there",
        "skill/never": "not in the before Session, so not confirmed",
        "instructions//w/my app/CLAUDE.md": "still there"}


def test_a_session_the_store_lacks_is_an_error_not_a_saving(skill):
    code, out, err = compare(skill, after="33333333-3333-4333-8333-333333333333")
    assert code != 0 and "33333333" in err and "total:" not in out
