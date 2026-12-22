"""Root selection: findings, baselines learned from history and Concurrency per selection."""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from claude_cost import cli, pricing, store
from claude_cost import ingest as ingest_mod
from claude_cost.query import QueryService

from conftest import NOW
from helpers import ingested_main, DataRoot, prompt_line, req, skill_listing_line, tool_use_line
from test_compact import _ramp_sessions
from test_subagent_opportunities import READ, WRITE, _wide, _wide_finding
from test_unused_startup_item import _by_id, _session, _skill

D = "2026-10-29T"  # in this week


@pytest.fixture
def pair(tmp_path):
    return DataRoot(tmp_path / "one"), DataRoot(tmp_path / "two")


def _fresh(tmp_path, name, *roots):
    """A service over its own store holding exactly `roots`."""
    conn = store.connect(tmp_path / f"{name}.sqlite")
    table = pricing.build_table(None)
    ingest_mod.ingest(conn, [r.path for r in roots], price_table=table)
    return QueryService(conn, "UTC", price_table=table)


def _runs(root, n, context, tag):
    """`n` one-request web-fetch subagents starting at `context` tokens; `tag` keeps ids apart."""
    for i in range(n):
        root.write_subagent_transcript("p", f"{tag}-s{i}", f"{tag}-{i}",
                                       [req(f"{tag}-{i}-a", "2026-10-20T10:00:00Z", input=context)],
                                       meta={"agentType": "web-fetch"})


def _shape(analysis):
    return [(m.model, m.threshold, m.source, m.sample_size, m.post_tokens_p75)
            for m in (*analysis.models, analysis.global_)]


# --- Compact threshold ---------------------------------------------------------------------

def test_compact_threshold_per_selection_matches_a_store_holding_only_those_roots(pair, service_for, tmp_path):
    one, two = pair
    _ramp_sessions(one, 20, post=10_000, prefix="a")
    _ramp_sessions(two, 20, post=60_000, prefix="b")
    only_one = _shape(service_for(one, two, selection=[one.path]).compact_thresholds())
    only_two = _shape(service_for(one, two, selection=[two.path]).compact_thresholds())
    both = _shape(service_for(one, two).compact_thresholds())
    assert only_one != only_two and only_one != both
    assert only_one == _shape(_fresh(tmp_path, "solo1", one).compact_thresholds())
    assert only_two == _shape(_fresh(tmp_path, "solo2", two).compact_thresholds())
    assert both == _shape(_fresh(tmp_path, "both", one, two).compact_thresholds())


# --- findings --------------------------------------------------------------------------------

def test_findings_cover_only_requests_of_the_selected_roots(pair, service_for):
    one, two = pair
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000))]
    _session(one, "p", "s1", listing)
    _session(two, "p", "s2", listing)
    f = _by_id(service_for(one, two, selection=[one.path]).findings())["unused-startup-item"]
    assert [s.session_id for s in f.sessions] == ["s1"]
    assert {r.message_id for r in f.requests} <= {"s1-1", "s1-2", "s1-3"}
    both = _by_id(service_for(one, two).findings())["unused-startup-item"]
    assert f.attributed < both.attributed and f.avoidable == pytest.approx(0.084)
    assert both.avoidable == pytest.approx(0.168)


def test_bare_subagent_context_is_learned_only_from_the_selected_roots(pair, service_for):
    one, two = pair
    _runs(one, 20, 3_800, "a")
    _runs(two, 20, 8_000, "b")
    _wide(one, sid="wide-1")
    _wide(two, [req("x-a", "2026-10-30T10:01:00Z", input=60_000),  # message ids are global: keep apart
                req("x-b", "2026-10-30T10:02:00Z", cache_read=60_000),
                req("x-c", "2026-10-30T10:03:00Z", cache_read=60_000)], sid="wide-2")
    f = _wide_finding(service_for(one, two, selection=[one.path]))
    assert "bare context 3.8K (web-fetch median, 20 runs)" in f.formula
    f = _wide_finding(service_for(one, two, selection=[two.path]))
    assert "bare context 8.0K (web-fetch median, 20 runs)" in f.formula
    assert f.avoidable_high == pytest.approx((60_000 - 8_000) * (WRITE + 2 * READ))


def test_a_selection_without_enough_runs_falls_back_to_the_default(pair, service_for):
    one, two = pair
    _runs(one, 20, 3_800, "a")
    _wide(two)
    f = _wide_finding(service_for(one, two, selection=[two.path]))
    assert "bare context 5.0K (fallback)" in f.formula


def test_unused_startup_item_counts_uses_only_in_the_selected_roots(pair, service_for):
    one, two = pair
    listing = [skill_listing_line("2026-10-30T09:59:00Z", _skill("tdd", 10_000))]
    use = tool_use_line("2026-10-30T10:06:00Z", "t1", "Skill", {"skill": "tdd"})
    _session(one, "p", "s1", listing)
    _session(two, "p", "s2", listing + [use])  # same project name, the other root's habit
    alone = _by_id(service_for(one, two, selection=[one.path]).findings())["unused-startup-item"]
    assert [s.session_id for s in alone.sessions] == ["s1"]
    assert _by_id(service_for(one, two).findings())["unused-startup-item"].requests == ()


# --- Concurrency and Turns -------------------------------------------------------------------

def test_concurrency_counts_only_sessions_of_the_selected_roots(pair, service_for):
    one, two = pair
    one.write_transcript("p", "s1", [req("a", D + "10:00:00Z")])
    two.write_transcript("p", "s2", [req("b", D + "10:01:00Z")])
    two.write_transcript("p", "s3", [req("c", D + "10:02:00Z")])

    def usage(sel):
        u = service_for(one, two, selection=sel).period_comparison("week", NOW).usage_current
        return u.avg_concurrency, u.peak_concurrency
    assert (usage(None), usage([one.path]), usage([two.path])) == ((3, 3), (1, 1), (2, 2))


def test_turns_count_only_the_selected_roots(pair, service_for):
    one, two = pair
    one.write_transcript("p", "s1", [req("a", D + "10:00:00Z")],
                         extra_lines=[prompt_line("u1", D + "09:59:00Z")])
    two.write_transcript("p", "s2", [req("b", D + "11:00:00Z")],
                         extra_lines=[prompt_line("u2", D + "10:59:00Z"), prompt_line("u3", D + "10:59:30Z")])

    def turns(sel):
        return service_for(one, two, selection=sel).period_comparison("week", NOW).usage_current.turns
    assert (turns(None), turns([one.path]), turns([two.path])) == (3, 1, 2)


# --- CLI -------------------------------------------------------------------------------------

def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env2(pair, configure):
    one, two = pair
    env = configure(one, two)
    (Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml").write_text(
        f'data_roots = [{{ path = "{one.path}", name = "home" }}, '
        f'{{ path = "{two.path}", name = "work" }}]\ntimezone = "UTC"\n')
    _ramp_sessions(one, 20, post=10_000, prefix="a")
    _ramp_sessions(two, 20, post=60_000, prefix="b")
    return env


def test_compact_takes_root_and_names_the_selection(env2):
    _, both, e_both = run(["compact"], env2)
    _, home, e_home = run(["compact", "--root", "home"], env2)
    _, work, e_work = run(["compact", "--root", "work"], env2)
    assert "Data roots: home, work" in e_both.splitlines()
    assert "Data roots: home" in e_home.splitlines() and "Data roots: work" in e_work.splitlines()
    assert "Data roots" not in both + home + work
    assert home.splitlines()[1:] != work.splitlines()[1:]


def test_drains_takes_root_and_names_the_selection(env2):
    _, out, err = run(["drains", "list", "--root", "work"], env2)
    assert "Data roots: work" in err.splitlines() and "Data roots" not in out
    assert out.split()[0] == "id"
    code, _, err = run(["drains", "list", "--root", "nope"], env2)
    assert code == 1 and "unknown Data root 'nope'" in err
