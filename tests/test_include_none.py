"""`show --by` leaves the `(none)` row out unless `--include-none` asks for it (#267)."""
import io
import json

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main, mcp_result_line, prompt_snapshot_line, req, tool_use_line

M = 1_000_000
FABLE = "claude-fable-5-5"  # its Requests are what the fable-usage Drain covers
T = "2026-10-29T10:0{}:00Z"
SKILLS = dict(skills=("review",), attribution_skill="review")


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def seeded(root, configure):
    """Session s1 has Requests with and without a git branch; s2 and `bare` only without."""
    root.write_transcript("p", "s1", [
        req("m1", T.format(1), output=M, git_branch="main", model=FABLE, write_5m=12_000, **SKILLS),
        req("m2", T.format(2), output=M, model=FABLE, cache_read=12_000, **SKILLS)],
        extra_lines=[prompt_snapshot_line(T.format(0), system=("x" * 4_000,),
                                          tools=[{"name": "mcp__gh__a", "description": "d" * 300,
                                                  "server": "gh"}], uuid="full")])
    root.write_transcript("p", "s2", [req("m3", T.format(3), output=M, attribution_skill="bare",
                                          skills=("bare",))])
    return configure(root)


NOUNS = [["extensions", "show", "skill/review"], ["startup", "show", "system prompt"],
         ["session", "show", "s1"], ["project", "show", "p"], ["drains", "show", "fable-usage"]]


def rows(argv, env):
    code, out, err = run([*argv, "--json"], env)
    assert code == 0, err
    return json.loads(out), err


@pytest.mark.parametrize("show", NOUNS, ids=lambda a: a[0])
def test_the_none_row_is_left_out_and_named_on_stderr(seeded, show):
    shown, err = rows([*show, "--by", "branch"], seeded)
    everything, full_err = rows([*show, "--by", "branch", "--include-none"], seeded)
    none = next(r for r in everything if r["branch"] == "(none)")
    assert shown == [r for r in everything if r is not none and r["branch"] != "(none)"]
    assert shown and sum(r["share"] for r in shown) < 1
    tilde = "~" if show[0] == "startup" else ""
    n = none["requests"]
    assert f"Not shown: (none) {tilde}${none['cost']:.2f}, {n} request{'s' * (n != 1)}" in err.splitlines()
    assert "Not shown" not in full_err


def test_the_text_table_leaves_it_out_too(seeded):
    code, out, err = run(["extensions", "show", "skill/review", "--by", "branch"], seeded)
    assert code == 0 and "(none)" not in out and "main" in out and "50.1%" in out
    assert "Not shown: (none) $" in err
    _, out, err = run(["extensions", "show", "skill/review", "--by", "branch", "--include-none"], seeded)
    assert "(none)" in out and "Not shown" not in err


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_every_row_hidden_is_said_and_is_not_no_spend(seeded, extra):
    code, out, err = run(["extensions", "show", "skill/bare", "--by", "branch", *extra], seeded)
    assert code == 0 and (json.loads(out) == [] if extra else out == "")
    assert "Not shown: (none) $" in err and "1 request\n" in err
    assert "every row is (none); --include-none prints it" in err and "no spend" not in err


def test_main_is_always_shown(seeded):
    shown, err = rows(["session", "show", "s1", "--by", "subagent"], seeded)
    assert [r["subagent"] for r in shown] == ["(main)"] and "Not shown" not in err


@pytest.mark.parametrize("show", NOUNS, ids=lambda a: a[0])
@pytest.mark.parametrize("by", [[], ["--by", "model"]], ids=["no-by", "model"])
def test_include_none_without_a_none_row_to_include_is_a_usage_error(seeded, show, by):
    code, out, err = run([*show, *by, "--include-none"], seeded)
    assert (code, out) == (2, "") and "--by branch" in err


@pytest.mark.parametrize("noun", [a[0] for a in NOUNS])
def test_help_says_what_include_none_does_to_shares(seeded, noun, capsys):
    with pytest.raises(SystemExit):
        cli.main([noun, "show", "--help"], env=seeded)
    text = " ".join(capsys.readouterr().out.split())
    assert "--include-none" in text and "less than 100%" in text


def test_an_mcp_cost_left_out_is_marked_estimated(root, configure):
    root.write_transcript("p", "s1", [req("m1", T.format(1), input=100_000), req("m2", T.format(3), input=100_000)],
                          extra_lines=[tool_use_line(T.format(2), "tu1", "mcp__gh__a"),
                                       mcp_result_line(T.format(2), "tu1", "x" * 25_000)])
    code, _, err = run(["extensions", "show", "mcp/gh", "--by", "branch"], configure(root))
    assert code == 0 and "Not shown: (none) ~$" in err
