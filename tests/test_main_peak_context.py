"""`main peak context` on `session list` and `session show` (#304). NOW is 2026-10-30."""
import io
import json

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import Advisor, ingested_main, req


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def js(argv, env):
    code, out, err = run([*argv, "--json"], env)
    assert code == 0, err
    return json.loads(out)


def peaks(argv, env):
    return {r["id"]: r["main_peak_context"] for r in js(["session", "list", *argv], env)}


def at(mid, day, **kw):
    return req(mid, f"2026-10-{day}T10:00:00Z", **kw)


@pytest.fixture
def contexts(root, configure):
    """`own` has contexts of 180k and 100k, a 500k Subagent Request, a 900k Advisor call and a 700k
    Request before the default Period. `delegated` has only a Subagent Request in the Period, and
    one of its own before it. `plain` has 250k."""
    root.write_transcript("-w-app", "own", [
        at("o0", "01", input=700_000),
        at("o1", "28", input=20_000, cache_read=130_000, write_5m=10_000, write_1h=20_000, output=40_000,
           advisor=Advisor(input=900_000)),
        at("o2", "29", input=100_000)], cwd="/w/app")
    root.write_subagent_transcript("-w-app", "own", "a1", [at("o3", "29", input=500_000)],
                                   meta={"agentType": "Explore"})
    root.write_transcript("-w-app", "delegated", [at("d0", "02", input=40_000)], cwd="/w/app")
    root.write_subagent_transcript("-w-app", "delegated", "a2", [at("d1", "29", input=60_000)],
                                   meta={"agentType": "Explore"})
    root.write_transcript("-w-app", "plain", [at("p1", "29", input=250_000)], cwd="/w/app")
    return configure(root)


def test_it_is_the_largest_context_of_the_sessions_own_requests_in_the_period(contexts):
    assert peaks([], contexts) == {"own": 180_000, "delegated": None, "plain": 250_000}
    assert peaks(["--period", "all"], contexts) == {"own": 700_000, "delegated": 40_000, "plain": 250_000}
    assert js(["session", "show", "own"], contexts)["main_peak_context"] == 180_000


def test_text_has_no_tilde_and_a_dash_where_it_is_unknown(contexts):
    code, out, _ = run(["session", "list", "--sort", "main_peak_context"], contexts)
    head, *lines = out.splitlines()
    assert code == 0 and head.endswith("main peak context") and "~" not in out
    assert [(line.split()[0], line.split()[-1]) for line in lines] \
        == [("plain", "250.0k"), ("own", "180.0k"), ("delegated", "—")]
    assert "main peak context: 180.0k" in run(["session", "show", "own"], contexts)[1].splitlines()
    assert "main peak context: —" in run(["session", "show", "delegated"], contexts)[1].splitlines()


def test_a_session_with_no_request_in_the_period_has_none(contexts):
    flags = ["--since", "2026-10-30"]
    assert peaks(flags, contexts) == {}
    assert js(["session", "show", "own", *flags], contexts)["main_peak_context"] is None
    assert run(["session", "show", "own", *flags], contexts)[1] == ""


def test_it_is_filtered_like_the_other_columns(contexts):
    assert list(peaks(["--min-main-peak-context", "200k"], contexts)) == ["plain"]
    assert list(peaks(["--max-main-peak-context", "180k"], contexts)) == ["own"]
    _, _, err = run(["session", "list", "--min-main-peak-context", "200k"], contexts)
    assert "Value filters: main_peak_context min 200000" in err.splitlines()
    assert ("Not shown: 1 row with unknown main peak context "
            "(add --include-unknown-main-peak-context to include it)") in err.splitlines()
    flags = ["--min-main-peak-context", "200k", "--include-unknown-main-peak-context"]
    assert sorted(peaks(flags, contexts)) == ["delegated", "plain"]


def test_help_says_which_figures_include_subagents(capsys):
    with pytest.raises(SystemExit):
        cli.main(["session", "list", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert ("Cost, Requests and share include a Session's Subagents; main peak context counts only its own "
            "Requests, without Subagents or Advisor calls.") in text


@pytest.fixture
def two_projects(root, configure):
    """Session `split`: 100k filed under `app`, which its row shows, then 300k under `lab`."""
    root.write_transcript("-w-app", "split", [at("a1", "28", input=100_000)], cwd="/w/app")
    root.write_transcript("-w-lab", "split", [at("l1", "29", input=300_000)], cwd="/w/lab")
    return configure(root)


@pytest.mark.parametrize("flags,project,peak", [
    ([], "app", 300_000),
    (["--project", "/w/app"], "app", 100_000),
    (["--project", "-w-lab"], "-w-lab", 300_000),
])
def test_a_session_under_two_projects_counts_both_unless_one_is_named(two_projects, flags, project, peak):
    [row] = js(["session", "list", *flags], two_projects)
    assert (row["project"], row["main_peak_context"]) == (project, peak)
