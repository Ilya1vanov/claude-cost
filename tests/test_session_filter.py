"""`--session` on `startup` and `extensions`, and the narrowed query service under it (#257).
NOW is 2026-10-30; 1M output tokens = $20."""
import io
import json

import pytest

from claude_cost import cache, cli, store
from claude_cost import ingest as ingest_mod
from claude_cost.query import LearnedFigureError, QueryService
from claude_cost.session_filters import SessionFilters
from conftest import NOW
from helpers import DataRoot, ingested_main, req, skill_listing_line, tool_use_line

M = 1_000_000


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def js(argv, env):
    code, out, err = run([*argv, "--json"], env)
    assert code == 0, err
    return json.loads(out)


def costs(argv, env):
    return {(r["kind"], r["name"]): r["cost"] for r in js(argv, env)}


def items(argv, env):
    return {r["name"]: (r["est_cost"], r["loaded"], r["uses"])
            for r in js(argv, env)["items"] if r["kind"] == "skill"}


def listing(day, *names):
    return skill_listing_line(f"2026-10-{day}T00:30:00Z", {n: "d" * 200 for n in names})


@pytest.fixture
def data(root, desktop):
    """`main-1` is continued in `main-2`; it has a Subagent, a Side session `side` and a Fork `forked`.
    `other` runs an Explore Subagent too and the plugin skill `p:tdd`. `old` was last active before
    the default Period."""
    w = root.write_transcript
    w("-w-shop", "main-1", [req("m1", "2026-10-29T10:00:00Z", output=M, write_1h=1000)],
      cwd="/w/shop", extra_lines=[listing(29, "alpha")])
    w("-w-shop", "main-2", [req("m2", "2026-10-30T09:00:00Z", output=M, write_1h=1000)], cwd="/w/shop",
      extra_lines=[tool_use_line("2026-10-30T09:00:00Z", "t1", "Skill", {"skill": "tdd"})])
    root.write_subagent_transcript("-w-shop", "main-1", "a1", [req("m3", "2026-10-29T11:00:00Z", output=M)],
                                   meta={"agentType": "Explore"})
    w("-w-shop", "side", [req("m4", "2026-10-30T01:00:00Z", output=M // 2, write_1h=1000)], cwd="/w/shop",
      extra_lines=[listing(30, "beta")])
    w("-w-shop", "forked", [req("m5", "2026-10-30T02:00:00Z", output=M // 4)], cwd="/w/shop")
    w("-x-shop", "other", [req("m6", "2026-10-30T03:00:00Z", output=M, write_1h=1000, attribution_skill="p:tdd")],
      cwd="/x/shop", extra_lines=[listing(30, "gamma")])
    root.write_subagent_transcript("-x-shop", "other", "a2", [req("m7", "2026-10-30T04:00:00Z", output=M)],
                                   meta={"agentType": "Explore"})
    w("-w-shop", "old", [req("m8", "2026-09-01T08:30:00Z", output=M)], cwd="/w/shop")
    desktop.write_session("a", "main-2", priorCliSessionIds=["main-1"])
    desktop.write_session("b", "side", spawnedFrom={"sessionId": "local_a", "sideSession": True})
    desktop.write_session("c", "forked", forkedFromSessionId="local_a")
    return root


def with_desktop(env, desktop):
    with open(env["CLAUDE_COST_CONFIG_DIR"] + "/config.toml", "a") as f:
        f.write(f'desktop_session_stores = ["{desktop.path.parent.parent}"]\n')
    return env


@pytest.fixture
def shop(data, desktop, configure):
    return with_desktop(configure(data), desktop)


def test_either_transcript_id_gives_the_sessions_figures_with_its_subagents(shop):
    by_first = costs(["extensions", "list", "--session", "main-1"], shop)
    assert by_first == costs(["extensions", "list", "--session", "main-2"], shop)
    assert by_first == costs(["extensions", "list", "--session", "main-1", "--session", "main-2"], shop)
    assert by_first[("agent", "Explore")] == pytest.approx(20.0)  # its own run, not `other`'s
    explore = next(r for r in js(["extensions", "list", "--session", "main-1"], shop) if r["name"] == "Explore")
    assert explore["invocations"] == 1
    assert costs(["extensions", "list", "--session", "main-1", "--session", "other"],
                 shop)[("agent", "Explore")] == pytest.approx(40.0)


def test_side_sessions_and_forks_are_left_out(shop):
    assert set(items(["startup", "list", "--session", "main-2"], shop)) == {"alpha"}
    assert set(items(["startup", "list", "--session", "side"], shop)) == {"beta"}
    assert set(items(["startup", "list", "--session", "side", "--session", "other"], shop)) == {"beta", "gamma"}


def test_a_filtered_result_is_not_the_unfiltered_one_and_the_reverse(shop):
    everything = items(["startup", "list"], shop)
    one = items(["startup", "list", "--session", "other"], shop)
    assert set(everything) == {"alpha", "beta", "gamma"} and set(one) == {"gamma"}
    assert items(["startup", "list"], shop) == everything
    assert items(["startup", "list", "--session", "other"], shop) == one


def test_the_filter_is_echoed_and_in_json(shop):
    code, _, err = run(["startup", "list"], shop)
    assert code == 0 and err.splitlines()[1] == "Session: all"
    assert js(["startup", "list"], shop)["sessions"] is None
    code, _, err = run(["extensions", "list", "--session", "main-2", "--session", "other"], shop)
    assert "Session: main-1, other" in err.splitlines()
    assert js(["startup", "list", "--session", "main-2"], shop)["sessions"] == ["main-1"]


def test_show_and_by_are_narrowed_and_combine_with_kind(shop):
    one = js(["extensions", "show", "Explore", "--session", "main-1"], shop)
    assert one["cost"] == pytest.approx(20.0) and one["share"] < 1
    rows = js(["extensions", "show", "Explore", "--session", "other", "--by", "session"], shop)
    assert [r["session"] for r in rows] == ["other"]
    assert js(["startup", "show", "gamma", "--session", "other"], shop)["loaded"] == 1
    assert [r["project"] for r in js(["startup", "show", "gamma", "--session", "other", "--by", "project"], shop)] \
        == ["-x-shop"]
    assert set(costs(["extensions", "list", "--session", "main-1", "--kind", "agent"], shop)) == {("agent", "Explore")}


def test_a_skill_typed_bare_keeps_its_full_name(shop):
    # `tdd` was called bare in main-2; only `other` shows that it is the plugin's `p:tdd`
    assert ("skill", "p:tdd") in costs(["extensions", "list"], shop)
    assert ("skill", "p:tdd") in costs(["extensions", "list", "--session", "main-1"], shop)


def test_a_known_session_with_nothing_in_the_period_is_empty_and_says_when_it_was_active(shop):
    code, out, err = run(["startup", "list", "--session", "old"], shop)
    assert (code, out) == (0, "")
    assert "claude-cost: no Requests of Session old in 2026-10-24 to 2026-10-30; last active 2026-09-01 08:30" \
        in err.splitlines()
    assert "Period: 2026-10-24 to 2026-10-30 (last7)" in err.splitlines()  # the filter leaves the Period alone
    assert js(["extensions", "list", "--session", "old"], shop) == []
    code, _, err = run(["extensions", "list", "--session", "old", "--session", "other"], shop)
    assert code == 0 and "no Requests of Session old" in err and "Session other in" not in err


@pytest.mark.parametrize("argv", (["startup", "list"], ["extensions", "list"],
                                  ["startup", "show", "gamma"], ["extensions", "show", "Explore"]))
def test_an_unknown_id_exits_1_also_next_to_known_ones(shop, argv):
    code, out, err = run([*argv, "--session", "other", "--session", "nope", "--session", "nada"], shop)
    assert (code, out) == (1, "")
    assert "claude-cost: no Session with id 'nope' or 'nada'" in err and "claude-cost ingest" in err


def test_session_filter_stays_within_the_selected_data_roots(data, desktop, configure, tmp_path):
    second = DataRoot(tmp_path / "work")
    second.write_transcript("-w-lab", "lab", [req("l1", "2026-10-30T05:00:00Z", output=M, write_1h=1000)],
                            extra_lines=[listing(30, "delta")])
    env = with_desktop(configure(data, second), desktop)
    assert set(items(["startup", "list", "--session", "lab", "--root", "work"], env)) == {"delta"}
    assert set(items(["startup", "list", "--session", "other", "--root", "claude"], env)) == {"gamma"}
    code, _, err = run(["startup", "list", "--session", "lab", "--root", "claude"], env)
    assert code == 1 and "'lab'" in err


# --- the query service --------------------------------------------------------------------------

def meta(tmp_path):
    conn = store.connect(tmp_path / "store.sqlite")
    return dict(conn.execute("SELECT key, value FROM meta").fetchall())


@pytest.mark.parametrize("selected", (False, True))
def test_a_narrowed_service_refuses_learned_figures_and_stores_none(service_for, data, tmp_path, selected):
    wide = service_for(data, selection=[data.path] if selected else None)
    wide.findings()
    before = meta(tmp_path)
    narrowed = QueryService(store.connect(tmp_path / "store.sqlite"), "UTC",
                            roots=[data.path] if selected else None, filters=SessionFilters(("other",)))
    roots = (str(data.path),) if selected else None
    for read in (narrowed.compact_thresholds, narrowed.findings,
                 lambda: cache.median_first_context(narrowed._conn, roots),
                 lambda: cache.bare_subagent_context(narrowed._conn, roots)):
        with pytest.raises(LearnedFigureError):
            read()
    narrowed.top_extensions(narrowed_period(narrowed))
    assert meta(tmp_path) == before


def narrowed_period(svc):
    return svc.period_comparison("last7", NOW).current


@pytest.mark.parametrize("selected", (False, True))
def test_an_ingest_can_write_while_a_narrowed_service_is_open(service_for, data, tmp_path, selected):
    service_for(data).close()
    conn = store.connect(tmp_path / "store.sqlite")
    narrowed = QueryService(conn, "UTC", roots=[data.path] if selected else None,
                            filters=SessionFilters(("other",)))
    assert not conn.in_transaction
    period = narrowed_period(narrowed)
    narrowed.startup(period)
    before = narrowed.top_extensions(period)
    data.append_to_transcript("-x-shop", "other", [req("m9", "2026-10-30T06:00:00Z", output=M,
                                                       attribution_skill="p:tdd")])
    writer = store.connect(tmp_path / "store.sqlite")
    writer.execute("PRAGMA busy_timeout = 0")
    ingest_mod.ingest(writer, [data.path])
    assert not conn.in_transaction
    cost = lambda rows: next(r.cost for r in rows if r.name == "p:tdd")
    assert cost(narrowed.top_extensions(period)) > cost(before)


def test_project_names_do_not_change(service_for, data, tmp_path):
    # both Projects end in `shop`, so each name needs its parent folder, filtered or not
    names = service_for(data).project_names()
    narrowed = QueryService(store.connect(tmp_path / "store.sqlite"), "UTC", filters=SessionFilters(("other",)))
    assert names == {"-w-shop": "w/shop", "-x-shop": "x/shop"}
    assert narrowed.project_names() == names


def test_a_filter_matching_no_session_selects_nothing(service_for, data, tmp_path):
    service_for(data).close()
    empty = QueryService(store.connect(tmp_path / "store.sqlite"), "UTC", filters=SessionFilters(()))
    assert empty.top_extensions(narrowed_period(empty)) == ()


def test_session_combines_with_exact_times_and_all_time(shop):
    late = costs(["extensions", "list", "--session", "main-1", "--since", "2026-10-29T10:30"], shop)
    assert late[("agent", "Explore")] == pytest.approx(20.0)
    assert js(["startup", "list", "--session", "old", "--period", "all"], shop)["sessions"] == ["old"]
    code, _, err = run(["startup", "list", "--session", "main-1", "--since", "2026-10-30T11:00"], shop)
    assert code == 0
    assert "no Requests of Session main-1 in 2026-10-30T11:00:00+00:00 to " in err
