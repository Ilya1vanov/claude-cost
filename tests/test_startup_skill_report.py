"""skills/startup-optimize/SKILL.md lists every Startup item with a recommendation."""
import json
import re
import shlex
from datetime import datetime

import pytest

from claude_cost import cli

import skill_doc
from helpers import (Req, agent_listing_line, deferred_tools_line, ingested_main,
                     instructions_line, mcp_listing_line, reminder_line, skill_listing_line,
                     tool_use_line)
from test_startup_mcp_tools import _forget_names

NOW = "2026-10-30T12:00:00+00:00"
# what a reader writes where the skill leaves a blank
FILL = {"<time>": "2026-10-28"}  # any other blank takes "x"
PLACEHOLDER = re.compile(r"<[^<>\s]+>")


@pytest.mark.parametrize("command", skill_doc.commands())
def test_command_is_accepted_by_the_cli(command, env, monkeypatch):
    """Parse with the real argparse parser; handlers are stubbed so nothing runs."""
    ran = []
    monkeypatch.setattr(cli, "_dispatch", lambda args, *a, **k: ran.append(args) or 0)
    argv = shlex.split(PLACEHOLDER.sub(lambda m: FILL.get(m[0], "x"), command))[1:]
    try:
        cli.main(argv, env=env)
    except SystemExit as e:
        assert e.code == 0, f"CLI rejects `{command}`"  # --version
        return
    assert ran, command


def test_the_skill_is_short_and_has_the_frontmatter_and_steps_in_order():
    text = skill_doc.DOC.read_text()
    assert len(text.splitlines()) < 500
    head = text.split("---\n")[1]
    for field in ("name: startup-optimize", "description: ", "disable-model-invocation: true"):
        assert field in head
    assert re.findall(r"^## (\d)\. ", text, re.M) == list("12345678")
    assert re.findall(r"^- \[ \] (\d)\. ", text, re.M) == list("12345678")


SKILLS = [f"skill-{n:02}" for n in range(35)]


@pytest.fixture
def store(root, configure):
    """35 skills (one used), a Plugin with a skill and an MCP server, an agent, an instruction
    file, the deny rules of auto mode, and a server with used and unused tools."""
    listed = {n: "Does a thing." for n in [*SKILLS, "acme:deploy"]}
    lines = [
        skill_listing_line("2026-10-28T10:00:00Z", listed),
        agent_listing_line("2026-10-28T10:00:00Z", {"reviewer": "Reviews."}),
        mcp_listing_line("2026-10-28T10:00:00Z", {"plugin:acme:api": "Use it.", "Git Hub": "Use it."}),
        deferred_tools_line("2026-10-28T10:00:00Z", (
            "mcp__Git_Hub__list_issues", "mcp__Git_Hub__list_repos",
            "mcp__Git_Hub__create_issue", "mcp__plugin_acme_api__ping")),
        instructions_line("2026-10-28T10:00:00Z", {"/w/a|b/CLAUDE.md": "Be brief. " * 50}),
        reminder_line("2026-10-28T10:00:00Z", "auto_mode_rules",
                      "Denied tool calls, as tool or tool(pattern):\n" + "- NotebookEdit\n" * 5),
        tool_use_line("2026-10-28T10:00:01Z", "t1", "Skill", {"skill": "skill-00"}),
        tool_use_line("2026-10-28T10:00:02Z", "t2", "mcp__Git_Hub__create_issue"),
    ]
    root.write_transcript("-w-app", "s1", [Req("m1", "2026-10-28T10:00:05Z", write_5m=20_000)],
                          extra_lines=lines)
    root.write_transcript("-w-app", "s2", [Req("m2", "2026-10-29T10:00:05Z", write_5m=20_000)],
                          extra_lines=[skill_listing_line("2026-10-29T10:00:00Z", listed)])
    env = configure(root)
    assert ingested_main(["ingest"], env=env, now=datetime.fromisoformat(NOW)) == 0
    return env


@pytest.fixture
def skill(tmp_path, store):
    return skill_doc.Skill(tmp_path / "work", store, NOW)


@pytest.fixture
def listed(skill):
    done = skill.run("rows.py", skill.cli, skill.folder, "30d")
    assert done.returncode == 0, done.stderr
    return done.stdout


def rows(review: str) -> dict[str, list[str]]:
    """item -> its cells, from the review file."""
    out = {}
    for line in review.splitlines():
        cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)[1:-1]]
        if cells and cells[0].isdigit():
            assert cells[1] not in out, cells[1]
            out[cells[1]] = cells
    return out


def test_one_row_per_item_and_plugin(skill, listed):
    found = rows(skill.read("review.md"))
    for name in [*SKILLS, "acme:deploy"]:
        assert f"skill/{name}" in found
    for item in ("agent/reviewer", "instructions//w/a|b/CLAUDE.md", "mcp/git_hub",
                 "mcp/plugin_acme_api", "reminders/reminders", "plugin/acme"):
        assert item in found
    assert len(found) == skill.read("items.json")["items_total"] + 1  # one Plugin
    assert len(found) > 30


def test_rows_show_use_and_the_day_of_the_last_use(skill, listed):
    found = rows(skill.read("review.md"))
    uses_and_last = lambda item: found[item][3:5]
    assert uses_and_last("skill/skill-00") == ["1", "2026-10-28"]
    assert uses_and_last("skill/skill-01") == ["0", "none in Period"]
    assert uses_and_last("mcp/git_hub") == ["1", "2026-10-28"]
    assert uses_and_last("plugin/acme") == ["0", "none in Period"]
    assert uses_and_last("instructions//w/a|b/CLAUDE.md") == ["can't be seen", "can't be seen"]


def test_what_the_model_reads_is_compact(skill, listed):
    assert "skill/skill-34" in listed
    assert "create_issue 1" in listed and "list_* (2 tools" in listed
    assert "deny rules" in listed
    assert re.search(r"Unaccounted tokens, in no item: ~\d+ per start", listed)
    assert "est_cost" not in listed


def test_unknown_use_is_never_shown_as_unused(skill):
    _forget_names(skill.env, "s1")  # as when the transcript with the calls is gone
    done = skill.run("rows.py", skill.cli, skill.folder, "30d")
    assert done.returncode == 0, done.stderr
    assert "(+3 tools unknown)" in rows(skill.read("review.md"))["mcp/git_hub"][3]
    assert "list_issues unknown" in done.stdout


def test_a_plugin_known_by_its_server_alone_keeps_its_unknown_use(skill, root):
    listing = mcp_listing_line("2026-10-28T10:00:00Z", {"plugin:ghost:srv": "Use it."})
    tools = deferred_tools_line("2026-10-28T10:00:00Z", ("mcp__plugin_ghost_srv__go",))
    call = tool_use_line("2026-09-01T10:00:01Z", "t3", "mcp__plugin_ghost_srv__go")
    for sid, at, lines in (("old", "2026-09-01T10:00:05Z", [call]), ("new", "2026-10-28T11:00:00Z", [])):
        root.write_transcript("-w-app", sid, [Req(f"m-{sid}", at, write_5m=20_000)],
                              extra_lines=[listing, tools, *lines])
    now = datetime.fromisoformat(NOW)
    assert ingested_main(["ingest"], env=skill.env, now=now) == 0
    _forget_names(skill.env, "old")
    done = skill.run("rows.py", skill.cli, skill.folder, "30d")
    assert done.returncode == 0, done.stderr
    found = rows(skill.read("review.md"))
    assert found["mcp/plugin_ghost_srv"][3] == "unknown"
    assert found["plugin/plugin_ghost_srv"][3] == "unknown"


def test_a_standalone_server_does_not_taint_a_plugin_of_the_same_name(skill, root):
    lines = [skill_listing_line("2026-10-28T10:00:00Z", {"srv:thing": "Does a thing."}),
             mcp_listing_line("2026-10-28T10:00:00Z", {"srv": "Use it."}),
             deferred_tools_line("2026-10-28T10:00:00Z", ("mcp__srv__go",))]
    call = tool_use_line("2026-09-01T10:00:01Z", "t3", "mcp__srv__go")
    for sid, at, extra in (("old", "2026-09-01T10:00:05Z", [call]), ("new", "2026-10-28T11:00:00Z", [])):
        root.write_transcript("-w-app", sid, [Req(f"m-{sid}", at, write_5m=20_000)],
                              extra_lines=[*lines, *extra])
    assert ingested_main(["ingest"], env=skill.env, now=datetime.fromisoformat(NOW)) == 0
    _forget_names(skill.env, "old")
    done = skill.run("rows.py", skill.cli, skill.folder, "30d")
    assert done.returncode == 0, done.stderr
    found = rows(skill.read("review.md"))
    assert found["mcp/srv"][3] == "unknown"
    assert found["plugin/srv"][3] == "0"


def test_the_started_since_filter_reaches_every_listing(skill):
    done = skill.run("rows.py", skill.cli, skill.folder, "30d", "--started-since", "2026-10-29")
    assert done.returncode == 0, done.stderr
    found = rows(skill.read("review.md"))
    assert found["skill/skill-00"][3:5] == ["0", "none in Period"]
    assert "mcp/git_hub" not in found


def test_a_rejected_listing_shows_the_cli_error(skill):
    done = skill.run("rows.py", skill.cli, skill.folder, "30d", "--root", "nope")
    assert done.returncode != 0 and "nope" in done.stderr


def fill(skill, **override):
    cells = {item: {"used_for": "u", "description": "d", "recommendation": "keep"}
             for item in rows(skill.read("review.md"))}
    cells.update(override)
    (skill.folder / "cells.json").write_text(json.dumps(cells))
    return skill.run("merge.py", skill.folder)


def check(skill):
    done = skill.run("check.py", skill.folder)
    return done.returncode, done.stdout + done.stderr


def test_merge_writes_the_cells_into_their_rows(skill, listed):
    done = fill(skill, **{"skill/skill-00": {"description": "a | b\nc", "recommendation": "keep"}})
    assert done.returncode == 0, done.stderr
    found = rows(skill.read("review.md"))
    assert found["skill/skill-00"][6:] == ["a | b c", "keep"]
    assert found["instructions//w/a|b/CLAUDE.md"][7] == "keep"


def test_merge_names_a_cell_for_no_row_and_writes_nothing(skill, listed):
    before = skill.read("review.md")
    done = fill(skill, **{"skill/nope": {"recommendation": "keep"}})
    assert done.returncode != 0 and "skill/nope" in done.stderr
    assert skill.read("review.md") == before


def test_check_passes_a_complete_file(skill, listed):
    fill(skill)
    total = skill.read("items.json")["items_total"]
    code, out = check(skill)
    assert code == 0, out
    assert f"{total} of {total} items reviewed" in out


def test_check_names_each_failing_item(skill, listed):
    fill(skill, **{"skill/skill-03": {"description": "d"}, "plugin/acme": {}})
    review = skill.folder / "review.md"
    lines = review.read_text().splitlines(keepends=True)
    of = lambda item: next(ln for ln in lines if f"| {item} |" in ln)
    lines.remove(of("skill/skill-01"))
    lines.insert(lines.index(of("skill/skill-02")), of("skill/skill-02"))
    review.write_text("".join(lines))
    code, out = check(skill)
    assert code == 1
    assert "missing: skill/skill-01" in out
    assert "duplicate: skill/skill-02" in out
    assert "no recommendation: skill/skill-03" in out
    assert "no recommendation: plugin/acme" in out
    assert "items reviewed" not in out


def test_check_fails_on_a_listing_cut_short(skill, listed):
    fill(skill)
    items = skill.read("items.json")
    items["items"] = items["items"][:30]
    (skill.folder / "items.json").write_text(json.dumps(items))
    code, out = check(skill)
    assert code == 1 and "--all" in out
