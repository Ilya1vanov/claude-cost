"""Seams: the top-extensions query through the query service (#174) and the `claude-cost
extensions` command with the deprecated `skills` alias."""
import io
import json
from datetime import date

import pytest

from claude_cost import cli
from claude_cost.query import Period
from conftest import NOW
from helpers import ingested_main, req

M = 1_000_000  # output tokens: $20 on the test model
T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))


def _rows(svc, kinds=("skill", "agent"), limit=None, period=WEEK):
    return svc.top_extensions(period, kinds, limit)


def _by(svc, **kw):
    return {(r.kind, r.name): r for r in _rows(svc, **kw)}


def _agent(root, agent_id, reqs, agent_type="Explore", **meta):
    root.write_subagent_transcript("p", "s1", agent_id, reqs, meta={"agentType": agent_type, **meta})


def test_agent_rows_cover_named_plugin_and_builtin_types_and_leave_out_fork_and_unknown(root, service_for):
    root.write_transcript("p", "s1", [req("m0", T.format(0), output=M)])
    _agent(root, "a1", [req("m1", T.format(1), output=M)], "code-reviewer")
    _agent(root, "a2", [req("m2", T.format(2), output=M)], "plug:helper")
    _agent(root, "a3", [req("m3", T.format(3), output=M)], "Explore")
    _agent(root, "a4", [req("m4", T.format(4), output=M)], "fork")
    _agent(root, "a5", [req("m5", T.format(5), output=M)], "Plan", isFork=True)
    root.write_subagent_transcript("p", "s1", "a6", [req("m6", T.format(6), output=M)])  # no meta
    assert set(_by(service_for(root))) == {
        ("agent", "code-reviewer"), ("agent", "plug:helper"), ("agent", "Explore")}


def test_agent_cost_is_its_subagents_requests_and_invocations_are_runs(root, service_for):
    root.write_transcript("p", "s1", [req("m0", T.format(0), output=M)])
    _agent(root, "a1", [req("m1", T.format(1), output=M), req("m2", T.format(2), output=2 * M)])
    _agent(root, "a2", [req("m3", T.format(3), output=M)])
    row = _by(service_for(root))[("agent", "Explore")]
    assert (row.cost, row.requests, row.invocations) == (pytest.approx(80), 3, 2)
    assert row.share == pytest.approx(80 / 100)
    assert row.avg_per_invocation == pytest.approx(40)


def test_a_run_counts_in_the_period_of_its_first_request(root, service_for):
    _agent(root, "a1", [req("m1", "2026-10-20T10:00:00Z", output=M), req("m2", T.format(1), output=M)])
    _agent(root, "a2", [req("m3", T.format(2), output=M)])
    row = _by(service_for(root))[("agent", "Explore")]
    assert (row.requests, row.invocations) == (2, 1)


def test_a_skill_and_an_agent_with_the_same_name_are_separate_rows(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", T.format(0), output=M, skills=("review",), attribution_skill="review")])
    _agent(root, "a1", [req("m2", T.format(1), output=M)], "review")
    assert set(_by(service_for(root))) == {("skill", "review"), ("agent", "review")}


def test_skill_rows_match_top_skills_and_kinds_filter(root, service_for):
    root.write_transcript("p", "s1", [
        req("m1", T.format(0), output=M, skills=("big",), attribution_skill="big"),
        req("m2", T.format(1), output=M),
        req("m3", T.format(2), output=M, attribution_skill="idle")])
    _agent(root, "a1", [req("m4", T.format(3), output=M, skills=("quiet",))])
    svc = service_for(root)
    rows = _rows(svc, kinds=("skill",))
    assert [(r.name, r.cost, r.requests, r.share, r.invocations, r.avg_per_invocation) for r in rows] == [
        (s.skill, s.cost, s.requests, s.share, s.invocations, s.avg_per_invocation)
        for s in svc.top_skills(WEEK)]
    assert {r.kind for r in rows} == {"skill"}
    assert [r.name for r in rows][-1] == "quiet"  # invoked without cost ranks last
    assert "(none)" not in {r.name for r in _rows(svc)}


def test_rows_sort_by_cost_then_limit_applies(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(0), output=M, attribution_skill="small")])
    _agent(root, "a1", [req("m2", T.format(1), output=3 * M)])
    svc = service_for(root)
    assert [(r.kind, r.name) for r in _rows(svc)] == [("agent", "Explore"), ("skill", "small")]
    assert [(r.kind, r.name) for r in _rows(svc, limit=1)] == [("agent", "Explore")]


# --- CLI ---

def _run(argv, env, command="extensions"):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main([command, *argv], env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def cenv(root, configure):
    root.write_transcript("p", "s1", [
        req("m1", T.format(0), output=M, skills=("big",), attribution_skill="big"),
        req("m2", T.format(1), output=3 * M, attribution_skill="big"),
        req("m3", T.format(2), output=M)])
    _agent(root, "a1", [req("m4", T.format(3), output=M)], "Plan")
    return configure(root)


def test_extensions_prints_kind_name_cost_share_invocations_and_average(cenv):
    code, out, _ = _run(["--period", "week"], cenv)
    lines = out.splitlines()
    assert code == 0
    assert lines[0].split() == ["kind", "name", "cost", "requests", "share", "invocations", "avg/invocation"]
    assert lines[1].split() == ["skill", "big", "$80.00", "2", "66.7%", "1", "$80.00"]
    assert lines[2].split() == ["agent", "Plan", "$20.00", "1", "16.7%", "1", "$20.00"]
    assert len(lines) == 3


def test_extensions_kind_and_top_flags(cenv):
    _, out, _ = _run(["--period", "week", "--kind", "agent"], cenv)
    assert [l.split()[:2] for l in out.splitlines()[1:]] == [["agent", "Plan"]]
    _, out, _ = _run(["--period", "week", "--top", "1"], cenv)
    assert len(out.splitlines()) == 2
    with pytest.raises(SystemExit):
        _run(["--kind", "bogus"], cenv)


def test_extensions_json_has_every_field(cenv):
    _, out, _ = _run(["--period", "week", "--json"], cenv)
    assert json.loads(out)[0] == {
        "kind": "skill", "name": "big", "cost": pytest.approx(80), "requests": 2,
        "share": pytest.approx(2 / 3), "invocations": 1, "avg_per_invocation": pytest.approx(80)}


def test_skills_is_a_deprecated_alias_that_keeps_its_old_output(cenv):
    code, out, err = _run(["--period", "week"], cenv, command="skills")
    lines = out.splitlines()
    assert code == 0
    assert lines[0].split() == ["skill", "cost", "requests", "share", "invocations", "avg/invocation"]
    assert lines[1].split() == ["big", "$80.00", "2", "66.7%", "1", "$80.00"]
    assert len(lines) == 2
    assert ("`claude-cost skills` is deprecated; use `claude-cost extensions list --kind skill`. "
            "It will be removed in the next major release.\n") in err
    _, jout, jerr = _run(["--period", "week", "--json"], cenv, command="skills")
    assert json.loads(jout)[0] == {
        "skill": "big", "cost": pytest.approx(80), "requests": 2,
        "share": pytest.approx(2 / 3), "invocations": 1, "avg_per_invocation": pytest.approx(80)}
    assert "deprecated" in jerr


# --- `extensions list` (#217) ---

def _list(argv, env):
    return _run(["list", *argv], env)


def test_list_prints_the_same_rows_as_bare_extensions(cenv):
    assert _list(["--period", "week"], cenv)[1] == _run(["--period", "week"], cenv)[1]


def test_list_sorts_by_cost_descending_by_default(cenv):
    _, out, err = _list(["--period", "week"], cenv)
    assert [l.split()[1] for l in out.splitlines()[1:]] == ["big", "Plan"]
    assert "Sort: cost desc\n" in err


def test_list_sort_defaults_to_the_natural_order_and_order_overrides_it(cenv):
    _, out, err = _list(["--period", "week", "--sort", "name"], cenv)
    assert [l.split()[1] for l in out.splitlines()[1:]] == ["Plan", "big"]  # text A to Z
    assert "Sort: name asc\n" in err
    _, out, err = _list(["--period", "week", "--sort", "name", "--order", "desc"], cenv)
    assert [l.split()[1] for l in out.splitlines()[1:]] == ["big", "Plan"]
    assert "Sort: name desc\n" in err
    _, out, _ = _list(["--period", "week", "--sort", "requests", "--order", "asc"], cenv)
    assert [l.split()[1] for l in out.splitlines()[1:]] == ["Plan", "big"]


def test_list_sorts_before_top(cenv):
    _, out, _ = _list(["--period", "week", "--sort", "name", "--top", "1"], cenv)
    assert [l.split()[1] for l in out.splitlines()[1:]] == ["Plan"]


def test_list_unknown_sort_key_exits_2_and_lists_the_valid_keys(cenv):
    code, out, err = _list(["--sort", "bogus"], cenv)
    assert code == 2 and out == ""
    assert err == ("claude-cost: unknown sort key 'bogus'; choose from "
                   "kind, name, cost, requests, share, invocations, avg_per_invocation\n")


def test_list_echoes_its_filters_on_stderr_even_with_one_root(cenv):
    code, out, err = _list(["--period", "week"], cenv)
    assert code == 0
    lines = err.splitlines()
    i = lines.index("Period: 2026-10-26 to 2026-10-30 (week)")
    assert lines[i:i + 6] == ["Period: 2026-10-26 to 2026-10-30 (week)", "Session: all", "Project: all",
                             "Started since: any", "Kinds: all", "Sort: cost desc"]
    assert lines[i + 6] == "Data roots: claude"
    assert "Period:" not in out


def test_list_echoes_the_given_kinds(cenv):
    _, _, err = _list(["--period", "week", "--kind", "agent,skill"], cenv)
    assert "Kinds: agent,skill\n" in err
    _, _, err = _list(["--period", "week", "--kind", "agent"], cenv)
    assert "Kinds: agent\n" in err


def test_list_json_stays_a_plain_list(cenv):
    _, out, _ = _list(["--period", "week", "--json"], cenv)
    assert json.loads(out) == json.loads(_run(["--period", "week", "--json"], cenv)[1])
    assert isinstance(json.loads(out), list)


def test_flags_work_before_or_after_list(cenv):
    _, before, _ = _run(["--period", "week", "--top", "1", "list"], cenv)
    _, after, _ = _list(["--period", "week", "--top", "1"], cenv)
    assert before == after and len(after.splitlines()) == 2


def test_bare_extensions_prints_one_deprecation_note_and_the_filters(cenv):
    code, out, err = _run(["--period", "week"], cenv)
    assert code == 0 and out.splitlines()[1].split()[1] == "big"
    assert err.count("claude-cost:") == 1 and "`claude-cost extensions list`" in err
    assert {"Period: 2026-10-26 to 2026-10-30 (week)", "Kinds: all", "Data roots: claude"} <= set(err.splitlines())
    assert "Sort:" not in err
    assert "deprecated" not in _list(["--period", "week"], cenv)[2]
