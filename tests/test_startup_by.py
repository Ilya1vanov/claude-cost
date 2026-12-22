"""`startup show <item> --by <dim>` (#266): one item's Startup context cost, split by a dimension.

The reference is the definition of a row: the item's cost in an Explore query narrowed to the
row's value, the same figure the Explore page shows."""
import datetime
import io
import json

import pytest

from claude_cost import store
from claude_cost.explore import ITEM_BREAKDOWNS, ExploreSpec
from claude_cost.query import Period, QueryService
from claude_cost.session_filters import Project, SessionFilters

from conftest import NOW
from helpers import (DataRoot, agent_listing_line, compact_line, deferred_tools_line, ingested_main, instructions_line,
                     mcp_listing_line, prompt_snapshot_line, reminder_line, req, skill_listing_line,
                     web_search_result_line, web_search_use_line)

WEEK = Period(datetime.date(2026, 10, 28), datetime.date(2026, 10, 30))
OPUS, HAIKU = "claude-opus-5-5", "claude-haiku-4-5"


def _at(day: int, minute: int) -> str:
    return f"2026-10-{day}T10:{minute:02d}:00Z"


def _context(ts: str) -> list[str]:
    """One item of every kind."""
    return [
        prompt_snapshot_line(ts, system=("x" * 9_000,), uuid="full", tools=[
            {"name": "Read", "description": "r" * 700},
            {"name": "mcp__gh__a", "description": "d" * 500, "server": "gh"}]),
        deferred_tools_line(ts, ("WebFetch", "mcp__gh__" + "b" * 90)),
        mcp_listing_line(ts, {"gh": "i" * 400}),
        skill_listing_line(ts, {"review": "r" * 300, "plug:fix": "f" * 200}),
        agent_listing_line(ts, {"review": "a" * 250}),
        instructions_line(ts, {"/repo/CLAUDE.md": "c" * 2_000}),
        reminder_line(ts, "session_context", "s" * 600)]


def seed(tmp_path) -> tuple[DataRoot, DataRoot]:
    """Two Data roots, two Projects, three days, two Sessions, a Subagent, a model change within a
    Stream, a server removed and back before a compaction, and Requests without a branch or surface."""
    one, two = DataRoot(tmp_path / "one"), DataRoot(tmp_path / "two")
    first = [req("m1", _at(28, 1), write_5m=30_000, output=400, git_branch="main", entrypoint="cli"),
             req("m2", _at(28, 9), cache_read=30_000, input=70, output=90, git_branch="main", entrypoint="cli")]
    one.write_transcript("p", "s1", first + [
        req("m3", _at(29, 1), model=HAIKU, write_1h=33_000, output=50),
        req("m4", _at(29, 8), model=HAIKU, cache_read=33_000, input=900, output=20, git_branch="dev"),
        req("m5", _at(30, 1), cache_read=2_000, write_5m=25_000, output=10, entrypoint="claude-desktop")],
        extra_lines=[*_context(_at(28, 0)),
                     web_search_use_line(_at(29, 8), "ws", "m4"), web_search_result_line(_at(29, 9), "ws", 2),
                     mcp_listing_line(_at(29, 3), {}, uuid="off", removed=("gh",)),
                     mcp_listing_line(_at(29, 5), {"gh": "i" * 700}, uuid="back"),
                     reminder_line(_at(29, 6), "session_context", "t" * 300, uuid="late"),
                     compact_line("cb", _at(30, 0), 30_000, 9_000),
                     mcp_listing_line(_at(30, 0), {"gh": "i" * 400}, uuid="after")])
    one.write_subagent_transcript("p", "s1", "a1", [
        req("a1", _at(28, 3), model=HAIKU, write_5m=28_000, output=40),
        req("a2", _at(28, 4), model=HAIKU, cache_read=28_000, input=30, output=40)],
        meta={"agentType": "review"}, extra_lines=_context(_at(28, 2)))
    # one Session whose Requests are filed under two Projects, and in both Data roots
    two.write_transcript("p", "s2", [req("n1", _at(29, 2), model=HAIKU, write_5m=31_000, output=30)],
                         extra_lines=_context(_at(29, 0)))
    one.write_transcript("q", "s2", [req("n2", _at(30, 2), cache_read=31_000, input=10, output=30)])
    one.write_transcript("q", "s3", [req("o1", _at(30, 3), input=500, output=30)])  # no Startup records
    return one, two


FILTERS = {"none": SessionFilters(),
           "session": SessionFilters(sessions=("s1",)),
           "project": SessionFilters(projects=(Project("q", "q"),)),
           "started": SessionFilters(started_since=datetime.date(2026, 10, 29))}


@pytest.fixture
def services(tmp_path, service_for):
    """A service per Session filter, and one with a Data root selection, over one ingest."""
    one, two = seed(tmp_path)
    plain = service_for(one, two)
    connect = lambda: store.connect(tmp_path / "store.sqlite")
    found = {name: QueryService(connect(), "UTC", filters=filters) for name, filters in FILTERS.items()}
    found["root"] = QueryService(connect(), "UTC", roots=[one.path])
    return plain, found


def _items(svc):
    return [(r.kind, r.name) for r in svc.startup(WEEK).rows]


def _expected(svc, item, dim: str, roots):
    """(value, cost, Requests, share) of each row, from one narrowed Explore query per value."""
    filters = {"date": (f"{WEEK.start}..{WEEK.end}",)}
    if roots is not None:
        filters["data_root"] = tuple(str(r) for r in roots)
    found = []
    for slice_ in svc.explore(ExploreSpec(dim, filters)).rows:
        narrowed = svc.explore(ExploreSpec("startup_item", {**filters, dim: (slice_.value,)}))
        found += [(slice_.value, r.cost, r.requests) for r in narrowed.rows if r.value == f"{item[0]}:{item[1]}"]
    if dim != "date":
        found.sort(key=lambda r: (-r[1], r[0]))
    total = sum(r[1] for r in found)
    return [(v, c, n, c / total if total else 0.0) for v, c, n in found]


def test_the_fixture_has_every_kind_and_the_none_values(services):
    plain, _ = services
    assert {k for k, _ in _items(plain)} == {"system", "tool", "mcp", "skill", "agent", "instructions", "reminders"}
    values = {r.value for dim in ("git_branch", "surface") for r in plain.explore(ExploreSpec(dim)).rows}
    assert "(none)" in values
    # s2 is one Stream filed under two Data roots and two Projects
    system = ("system", "system prompt")
    split = lambda svc, by: {r.value: r.requests for r in svc.item_breakdown(WEEK, system, by, noun="startup")}
    assert len(split(plain, "root")) == 2
    assert {"p", "q"} <= set(split(plain, "project"))
    assert split(services[1]["project"], "session") == {"s2": 1}


@pytest.mark.parametrize("narrowed", [*FILTERS, "root"])
@pytest.mark.parametrize("by", list(ITEM_BREAKDOWNS))
def test_cost_requests_and_share_of_every_item_match_a_query_per_value(services, narrowed, by):
    plain, found = services
    svc = found[narrowed]
    roots = [svc._roots[0]] if narrowed == "root" else None
    rows_seen = 0
    for item in _items(plain):
        got = svc.item_breakdown(WEEK, item, by, noun="startup")
        want = _expected(svc, item, ITEM_BREAKDOWNS[by], roots)
        assert [(r.value, r.requests) for r in got] == [(v, n) for v, _, n, _ in want], item
        assert [r.cost for r in got] == pytest.approx([c for _, c, _, _ in want], rel=1e-9), item
        assert [r.share for r in got] == pytest.approx([s for *_, s in want], rel=1e-9), item
        rows_seen += len(got)
    assert rows_seen


def test_the_number_of_queries_does_not_depend_on_the_number_of_rows(tmp_path, service_for):
    def statements(sessions: int) -> int:
        root = DataRoot(tmp_path / f"root{sessions}")
        for n in range(sessions):
            root.write_transcript("p", f"s{sessions}-{n}", [req(f"{sessions}-{n}-m", _at(29, 1), write_5m=30_000)],
                                  extra_lines=_context(_at(29, 0)))
        svc = service_for(root)
        seen = []
        svc._conn.set_trace_callback(seen.append)
        rows = svc.item_breakdown(WEEK, ("skill", "review"), "session", noun="startup")
        svc._conn.set_trace_callback(None)
        assert len(rows) >= sessions
        return len(seen)

    assert statements(1) == statements(4)


@pytest.mark.parametrize("narrowed,by", [("root", "root"), ("session", "session"), ("project", "project")])
def test_a_split_with_one_row_has_the_tokens_of_the_startup_report(services, narrowed, by):
    """A server that returned before a compaction, and a Stream filed under two Data roots, included."""
    svc = services[1][narrowed]
    for row in svc.startup(WEEK).rows:
        (got,) = svc.item_breakdown(WEEK, (row.kind, row.name), by, noun="startup")
        assert got.est_tokens == row.tokens, (row.kind, row.name)


def test_show_by_prints_each_rows_tokens(root, configure):
    """A description cut short in one Project shows as fewer tokens there."""
    for project, length in (("long", 5_600), ("short", 2_800)):
        root.write_transcript(project, project, [req(project, _at(29, 1), write_5m=30_000)],
                              extra_lines=[skill_listing_line(_at(29, 0), {"review": "r" * length})])
    env = configure(root)

    def run(*argv):
        out = io.StringIO()
        assert ingested_main(["startup", "show", "review", *argv], env=env, now=NOW, out=out,
                             err=io.StringIO()) == 0
        return out.getvalue()

    header, *rows = [line.split() for line in run("--by", "project").splitlines()]
    assert header == ["project", "tokens", "cost", "requests", "share"]
    assert [r[:2] for r in rows] == [["long", "~2.0k"], ["short", "~1.0k"]]
    found = json.loads(run("--by", "project", "--json"))
    assert [set(r) for r in found] == [{"project", "key", "est_tokens", "cost", "requests", "share"}] * 2
    assert [r["est_tokens"] for r in found] == [2004, 1004]


def test_the_reminders_types_are_rounded_together_as_in_the_report(tmp_path, root, service_for):
    for n, length in enumerate(range(280, 294)):  # some length makes two rounded halves miss the whole
        root.write_transcript("p", f"s{n}", [req(f"m{n}", _at(29, 1), write_5m=30_000)], extra_lines=[
            reminder_line(_at(29, 0), "session_context", "a" * length),
            reminder_line(_at(29, 0), "plan_mode", "b" * length)])
    svc = service_for(root)
    (row,) = svc.startup(WEEK).rows
    split = svc.item_breakdown(WEEK, ("reminders", "reminders"), "session", noun="startup")
    by_session = {r.value: r.est_tokens for r in split}
    for n in range(14):
        only = QueryService(store.connect(tmp_path / "store.sqlite"), "UTC", filters=SessionFilters(sessions=(f"s{n}",)))
        assert by_session[f"s{n}"] == only.startup(WEEK).rows[0].tokens, n
    assert row.kind == "reminders"


def test_a_tool_loaded_in_full_and_by_name_has_the_tokens_of_the_startup_report(root, service_for):
    """A removed definition stays in the prompt, so a name that returns is a second copy: an MCP
    tool and a built-in one take the larger of the two forms, not their sum."""
    mcp, builtin = "mcp__gh__" + "a" * 900, "B" * 900
    root.write_transcript("p", "s1", [req("m1", _at(29, 1), write_5m=30_000), req("m2", _at(29, 5), cache_read=30_000)],
                          extra_lines=[
        prompt_snapshot_line(_at(29, 0), tools=[{"name": mcp, "description": "d" * 2_000, "server": "gh"},
                                                {"name": builtin, "description": "d" * 2_000}]),
        deferred_tools_line(_at(29, 2), (), removed=(mcp, builtin), uuid="off"),
        deferred_tools_line(_at(29, 3), (mcp, builtin), uuid="back")])
    svc = service_for(root)
    rows = svc.startup(WEEK).rows
    assert {r.kind for r in rows} == {"mcp", "tool"}
    for row in rows:
        (got,) = svc.item_breakdown(WEEK, (row.kind, row.name), "session", noun="startup")
        assert got.est_tokens == row.tokens, row.kind
