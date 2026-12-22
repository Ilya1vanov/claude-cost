"""skills/startup-optimize/SKILL.md says what every used Startup item was used for."""
import json
import re
from datetime import datetime

import pytest

import skill_doc
from helpers import (DataRoot, Req, agent_listing_line, caveat_line, deferred_tools_line,
                     ingested_main, mcp_listing_line, skill_body_line, skill_listing_line,
                     slash_command_line, tool_use_line)

NOW = "2026-10-30T12:00:00+00:00"
LISTING = skill_listing_line("2026-10-20T10:00:00Z", {n: "Does a thing." for n in (
    "notes", "acme:deploy", "idle")})


def write(root, session, day, *lines, **req):
    root.write_transcript("-w-app", session, [Req(f"m-{session}", f"{day}T10:00:30Z", write_5m=20_000, **req)],
                          extra_lines=[LISTING, *lines])


@pytest.fixture
def other(tmp_path):
    return DataRoot(tmp_path / "other")


@pytest.fixture
def store(root, other, configure):
    """A skill called in four Sessions, a Plugin's skill typed as a slash command, an MCP tool, a
    built-in tool called only by a Subagent, and an agent."""
    for n, day in enumerate(("2026-10-21", "2026-10-22", "2026-10-23", "2026-10-24"), 1):
        write(root, f"s{n}", day,
              tool_use_line(f"{day}T10:00:01Z", f"k{n}", "Skill", {"skill": "notes", "args": f"draft {n}"}),
              attribution_skill="notes")
    write(root, "s5", "2026-10-25",
          mcp_listing_line("2026-10-25T10:00:00Z", {"Git Hub": "Use it."}),
          agent_listing_line("2026-10-25T10:00:00Z", {"reviewer": "Reviews."}),
          deferred_tools_line("2026-10-25T10:00:00Z", ("mcp__Git_Hub__create_issue", "WebFetch")),
          caveat_line("c0", "2026-10-25T10:00:01Z"),
          slash_command_line("c1", "2026-10-25T10:00:02Z", "/deploy"),
          skill_body_line("c2", "2026-10-25T10:00:02Z", "c1"),
          tool_use_line("2026-10-25T10:00:03Z", "t1", "mcp__Git_Hub__create_issue", {"title": "x" * 5000}),
          tool_use_line("2026-10-25T10:00:04Z", "t2", "Agent",
                        {"subagent_type": "reviewer", "description": "review the parser"}))
    root.write_subagent_transcript(
        "-w-app", "s5", "a1", [Req("m-sub", "2026-10-25T10:00:10Z", write_5m=1_000)],
        meta={"agentType": "reviewer"},
        extra_lines=[tool_use_line("2026-10-25T10:00:11Z", "t3", "WebFetch",
                                   {"url": "https://example.com/changelog"})])
    write(other, "o1", "2026-10-26",
          tool_use_line("2026-10-26T10:00:01Z", "o", "Skill", {"skill": "notes", "args": "elsewhere"}))
    env = configure(root, other)
    assert ingested_main(["ingest"], env=env, now=datetime.fromisoformat(NOW)) == 0
    return env


@pytest.fixture
def skill(tmp_path, store):
    return skill_doc.Skill(tmp_path / "work", store, NOW)


def run(skill, *filters):
    """Steps 3 and 4: the rows, then the lookups. -> (stdout, item -> its snippets)."""
    for marker in ("rows.py", "uses.py"):
        done = skill.run(marker, skill.cost, skill.folder, "30d", *filters)
        assert done.returncode == 0, done.stderr
    batches = "".join(p.read_text() for p in sorted(skill.folder.glob("batch-*.txt")))
    parts = re.split(r"^## (.+)\n", batches, flags=re.M)
    return done.stdout, dict(zip(parts[1::2], parts[2::2]))


def test_a_skill_is_read_from_its_3_latest_sessions(skill):
    out, snippets = run(skill)
    text = snippets["skill/notes"]
    assert "elsewhere" in text and "draft 4" in text and "draft 3" in text
    assert "draft 2" not in text and "draft 1" not in text
    looked_up = json.loads((skill.folder / "lookups.json").read_text())["skill/notes"]
    assert looked_up["sessions"] and looked_up["projects"]


def test_a_typed_command_an_mcp_tool_an_agent_and_a_subagents_tool_are_found(skill):
    out, snippets = run(skill)
    assert "skill/acme:deploy" in snippets
    assert "create_issue" in snippets["mcp/git_hub"]
    assert "review the parser" in snippets["agent/reviewer"]
    assert "example.com/changelog" in snippets["tool/WebFetch"]
    assert "skill/idle" not in snippets


def test_snippets_stay_short_and_the_summary_small(skill):
    out, snippets = run(skill)
    assert len(snippets["mcp/git_hub"]) < 500
    assert "draft" not in out and len(out.splitlines()) < 12
    assert len(list(skill.folder.glob("batch-*.txt"))) <= 4


def test_the_root_and_started_since_filters_narrow_the_snippets(skill):
    assert "elsewhere" not in run(skill, "--root", "claude")[1]["skill/notes"]
    text = run(skill, "--started-since", "2026-10-26")[1]["skill/notes"]
    assert "elsewhere" in text and "draft" not in text


def test_a_missing_transcript_is_said_to_be_gone(skill, root):
    (root.path / "projects" / "-w-app" / "s5.jsonl").unlink()
    for n in range(1, 5):
        (root.path / "projects" / "-w-app" / f"s{n}.jsonl").unlink()
    (skill.folder.parent / "other" / "projects" / "-w-app" / "o1.jsonl").unlink()
    out, snippets = run(skill)
    assert "skill/notes: transcript gone" in out
    assert "mcp/git_hub: transcript gone" in out
    assert "skill/notes" not in snippets
    assert "tool/WebFetch" in snippets  # its Subagent's transcript is still there


def test_a_use_with_every_transcript_present_but_no_call_is_not_called_gone(skill, root):
    run(skill)
    path = root.path / "projects" / "-w-app" / "s5.jsonl"
    path.write_text("".join(ln for ln in path.read_text().splitlines(keepends=True) if "create_issue" not in ln))
    out, snippets = run(skill)
    assert "mcp/git_hub: no Session found" in out


def test_check_names_a_used_item_with_no_used_for(skill):
    run(skill)
    items = skill.read("items.json")["items"]
    cells = {f"{i['kind']}/{i['name']}": {"recommendation": "keep", **({"used_for": "u"} if i["uses"] else {})}
             for i in items}
    cells["plugin/acme"] = {"recommendation": "keep"}  # used, and needs none
    for missing, code in (((), 0), (("skill/notes", "tool/WebFetch"), 1)):
        written = {k: {n: v for n, v in c.items() if not (n == "used_for" and k in missing)}
                   for k, c in cells.items()}
        (skill.folder / "cells.json").write_text(json.dumps(written))
        assert skill.run("rows.py", skill.cost, skill.folder, "30d").returncode == 0
        assert skill.run("merge.py", skill.folder).returncode == 0
        done = skill.run("check.py", skill.folder)
        assert done.returncode == code, done.stdout + done.stderr
        for item in missing:
            assert f"no used_for: {item}" in done.stderr
        assert "skill/idle" not in done.stderr


def test_a_subagents_transcript_does_not_stand_for_its_sessions(skill, root):
    (root.path / "projects" / "-w-app" / "s5.jsonl").unlink()
    out, snippets = run(skill)
    assert "mcp/git_hub: transcript gone" in out
    assert "tool/WebFetch" in snippets


def test_a_line_separator_inside_a_call_does_not_lose_it(skill, root):
    path = root.path / "projects" / "-w-app" / "s4.jsonl"
    text = path.read_text().replace("draft 4", "draft\u20284")
    path.write_text(text, encoding="utf-8")
    assert "draft 4" in run(skill)[1]["skill/notes"]
