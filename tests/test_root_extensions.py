"""Root selection on Extensions: the top-extensions query counts only the selected Data roots, and
`extensions` / `skills` take `--root`."""
import io
import json
from datetime import date
from pathlib import Path

import pytest

from claude_cost import cli
from claude_cost.query import Period
from conftest import NOW
from helpers import ingested_main, DataRoot, mcp_result_line, req, skill_body_line, slash_command_line, tool_use_line

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))
M = 1_000_000  # output tokens: $20 on the test model
KINDS = ("skill", "agent", "mcp")


def _typed(uuid, minute, name):
    """A confirmed typed skill command, as lines for `extra_lines`."""
    return [slash_command_line(uuid, T.format(minute), name),
            skill_body_line("b" + uuid, T.format(minute), uuid)]


@pytest.fixture
def two(tmp_path):
    """"busy" has a typed skill, a Skill tool call and an MCP call; "quiet" has one plain request."""
    busy, quiet = DataRoot(tmp_path / "busy"), DataRoot(tmp_path / "quiet")
    busy.write_transcript("p", "s1", [
        req("m1", T.format(1), output=M, skills=("tooluse",), attribution_skill="tooluse"),
        req("m2", T.format(4), input=100_000)],
        extra_lines=_typed("c1", 0, "/typed") + [tool_use_line(T.format(2), "tu1", "mcp__figma__tool"),
                                                 mcp_result_line(T.format(2), "tu1", "x" * 36_000)])
    quiet.write_transcript("q", "s2", [req("m9", T.format(5), output=M)])
    return busy, quiet


def _names(rows):
    return {(r.kind, r.name) for r in rows}


def test_a_selection_leaves_out_every_extension_of_the_other_root(two, service_for):
    busy, quiet = two
    every = {("skill", "tooluse"), ("skill", "typed"), ("mcp", "figma")}
    assert _names(service_for(busy, quiet).top_extensions(WEEK, KINDS)) == every
    assert service_for(busy, quiet, selection=[quiet.path]).top_extensions(WEEK, KINDS) == ()
    assert _names(service_for(busy, quiet, selection=[busy.path]).top_extensions(WEEK, KINDS)) == every


def test_a_typed_name_is_not_qualified_by_a_skill_of_an_unselected_root(tmp_path, service_for):
    plug, typed = DataRoot(tmp_path / "plug"), DataRoot(tmp_path / "typed")
    plug.write_transcript("p", "s1", [req("m1", T.format(1), output=M, attribution_skill="plug:review")])
    typed.write_transcript("q", "s2", [req("m2", T.format(3), output=M)],
                           extra_lines=_typed("c1", 2, "/review"))
    assert ("skill", "plug:review") in _names(service_for(plug, typed).top_extensions(WEEK, KINDS))
    assert _names(service_for(plug, typed, selection=[typed.path]).top_extensions(WEEK, KINDS)) == {
        ("skill", "review")}


# --- CLI ---------------------------------------------------------------------------------------

def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env2(two, configure):
    busy, quiet = two
    env = configure(busy, quiet)
    (Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml").write_text(
        f'data_roots = [{{ path = "{busy.path}", name = "busy" }}, '
        f'{{ path = "{quiet.path}", name = "quiet" }}]\ntimezone = "UTC"\n')
    return env


@pytest.mark.parametrize("argv", [["extensions", "list"], ["extensions", "list", "--kind", "skill"]])
def test_extensions_list_takes_root(env2, argv):
    code, out, err = run(argv + ["--json", "--root", "quiet"], env2)
    assert code == 0 and json.loads(out) == []
    assert "Data roots: quiet" in err.splitlines()
    code, out, err = run(argv + ["--json", "--root", "busy"], env2)
    assert code == 0 and json.loads(out) != []
    assert "Data roots: busy" in err.splitlines()


def test_extensions_without_root_counts_both_and_names_the_roots(env2):
    code, out, err = run(["extensions", "list", "--json"], env2)
    assert code == 0 and len(json.loads(out)) == 3
    assert "Data roots: busy, quiet" in err.splitlines()


def test_extensions_with_an_unmatched_root_exits_with_an_error(env2):
    code, out, err = run(["extensions", "list", "--root", "nope"], env2)
    assert code == 1 and out == "" and "nope" in err
