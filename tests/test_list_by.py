"""Seam: `claude-cost <noun> list --by`: only `startup list --by plugin` groups a list; any other
`--by` exits 2 and names a `show <item> --by` command that runs (#269)."""
import io
import re

import pytest

from claude_cost import nouns
from conftest import NOW
from helpers import ingested_main, req, skill_listing_line

LISTS = {"startup": (nouns.StartupReport, "<item>", "review"),
         "extensions": (nouns.ExtensionsReport, "<item>", "review"),
         "session": (nouns.SessionsReport, "<session>", "s1"),
         "project": (nouns.ProjectsReport, "<project>", "p"),
         "drains": (nouns.DrainsReport, "<item>", "cold-resume")}


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:00:00Z", write_5m=30_000, skills=("review",),
                                          attribution_skill="review")],
                          extra_lines=[skill_listing_line("2026-10-29T09:00:00Z", {"review": "r" * 300})])
    return configure(root)


@pytest.mark.parametrize("value", ["date", "bogus", "plugins", "session", "project"])
@pytest.mark.parametrize("noun", LISTS)
def test_the_suggested_command_runs(env, capsys, noun, value):
    report, placeholder, item = LISTS[noun]
    with pytest.raises(SystemExit) as e:
        run([noun, "list", "--by", value], env)
    captured = capsys.readouterr()
    assert e.value.code == 2 and captured.out == ""
    command = re.search(r"`claude-cost (.*?)`", captured.err)[1]
    assert command.startswith(f"{noun} show {placeholder} --by ")
    suggested = command.split()[-1]
    # the typed value where `show --by` takes it, else one that it does take
    assert suggested == value if value in report.by else suggested in report.by
    if value not in report.by:
        assert ", ".join(report.by) in captured.err
    code, _, err = run(command.replace(placeholder, item).split(), env)
    assert code == 0, err


@pytest.mark.parametrize("noun", [n for n in LISTS if n != "startup"])
def test_the_list_help_does_not_offer_by(env, capsys, noun):
    with pytest.raises(SystemExit):
        run([noun, "list", "--help"], env)
    assert "--by" not in capsys.readouterr().out
