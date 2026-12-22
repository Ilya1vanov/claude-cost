"""The `startup` report reads Startup items pre-aggregated by segment (#233, ADR-0019), through
ingest and the query service (seam 1). Each scenario pins the figures the report gave when it priced
the stored parts on every load."""
import datetime

import pytest

from claude_cost import ingest, root_ops, store
from claude_cost.query import Period, QueryService

from helpers import compact_line, DataRoot, mcp_listing_line, prompt_snapshot_line, req, skill_listing_line

D29, D30 = datetime.date(2026, 10, 29), datetime.date(2026, 10, 30)
SNAPSHOT = prompt_snapshot_line("2026-10-29T09:00:00Z", system=("x" * 28_000,), tools=[
    {"name": "mcp__srv__t1", "description": "d" * 800}, {"name": "mcp__srv__t2", "description": "d" * 300},
    {"name": "Bash", "description": "b" * 500}])


def _cut(root):
    root.write_transcript("p", "s1", [
        req("a", "2026-10-29T10:00:00Z", write_1h=100_000),
        req("b", "2026-10-30T10:00:00Z", cache_read=100_000),
        req("c", "2026-10-30T10:05:00Z", cache_read=100_000),
    ], extra_lines=[SNAPSHOT, skill_listing_line("2026-10-29T09:59:00Z", {"big": "d" * 9_000})])


def _mcp_return(root):
    """srv is loaded with its tools in the snapshot, its instructions are listed, removed, dropped by a
    compaction and listed again."""
    body = {"srv": "i" * 28_000}
    root.write_transcript("p", "s1", [
        req("r1", "2026-10-30T10:00:00Z", write_1h=40_000),
        req("r2", "2026-10-30T10:05:00Z", cache_read=50_000),
        req("r3", "2026-10-30T10:10:00Z", cache_read=50_000),
        req("r4", "2026-10-30T10:15:00Z", cache_read=50_000),
        req("r5", "2026-10-31T10:20:00Z", cache_read=50_000),
    ], extra_lines=[SNAPSHOT.replace("2026-10-29T09:00:00Z", "2026-10-30T09:00:00Z"),
                    mcp_listing_line("2026-10-30T10:03:00Z", body),
                    mcp_listing_line("2026-10-30T10:07:00Z", {}, uuid="rm", removed=("srv",)),
                    compact_line("c1", "2026-10-30T10:08:00Z", 50_000, 10_000),
                    mcp_listing_line("2026-10-30T10:12:00Z", {"srv": "i" * 30_000}, uuid="back")])


def _fork(root):
    lines = [SNAPSHOT, skill_listing_line("2026-10-29T09:59:00Z", {"big": "d" * 9_000})]
    root.write_transcript("p", "parent", [req("m1", "2026-10-30T10:00:00Z", write_1h=100_000)], extra_lines=lines)
    root.write_transcript("p", "fork", [req("m1", "2026-10-30T10:00:00Z", write_1h=100_000, forked_from="parent"),
                                        req("f1", "2026-10-30T10:05:00Z", cache_read=100_000),
                                        req("f2", "2026-10-31T10:05:00Z", cache_read=100_000)], extra_lines=lines)


SCENARIOS = {"cut": (_cut, [(D29, D29), (D30, D30), (D29, D30)]),
             "mcp": (_mcp_return, [(D30, D30), (D30, datetime.date(2026, 10, 31)), (datetime.date(2026, 10, 31), datetime.date(2026, 10, 31))]),
             "fork": (_fork, [(D30, D30), (D29, datetime.date(2026, 10, 31))])}


def _summary(report):
    """Plain values: (kind, name, tokens, min, max, cost, main, Subagent, last, tools, instructions, Sessions)."""
    c = lambda v: round(v, 10)
    rows = [(r.kind, r.name, r.tokens, r.tokens_min, r.tokens_max, c(r.cost), c(r.main_cost), c(r.subagent_cost),
             r.last_loaded, tuple((p.name, p.tokens, c(p.cost)) for p in r.tools),
             (r.instructions.name, r.instructions.tokens, c(r.instructions.cost)) if r.instructions else None,
             r.loaded) for r in report.rows]
    return [rows, report.unaccounted, report.main_starts, report.subagent_starts]


# what the report said when it priced the stored parts on every load
EXPECTED = {'cut 29-29': [[('system', 'system prompt', 10000, 10000, 10000, 0.08, 0.08, 0.0, 1793268000.0, (), None, 1),
                ('skill', 'big', 3217, 3217, 3217, 0.0257342857, 0.0257342857, 0.0, 1793268000.0, (), None, 1),
                ('mcp', 'srv', 445, 445, 445, 0.00356, 0.00356, 0.0, 1793268000.0,
                 (('t1', 312, 0.0024942857), ('t2', 133, 0.0010657143)), None, 1),
                ('tool', 'Bash', 202, 202, 202, 0.0016142857, 0.0016142857, 0.0, 1793268000.0, (), None, 1)],
               (86136,), (13864,), ()],
 'cut 30-30': [[('system', 'system prompt', 10000, 10000, 10000, 0.004, 0.004, 0.0, 1793354700.0, (), None, 1),
                ('skill', 'big', 3217, 3217, 3217, 0.0012867143, 0.0012867143, 0.0, 1793354700.0, (), None, 1),
                ('mcp', 'srv', 445, 445, 445, 0.000178, 0.000178, 0.0, 1793354700.0,
                 (('t1', 312, 0.0001247143), ('t2', 133, 5.32857e-05)), None, 1),
                ('tool', 'Bash', 202, 202, 202, 8.07143e-05, 8.07143e-05, 0.0, 1793354700.0, (), None, 1)],
               (), (13864,), ()],
 'cut 29-30': [[('system', 'system prompt', 10000, 10000, 10000, 0.084, 0.084, 0.0, 1793354700.0, (), None, 1),
                ('skill', 'big', 3217, 3217, 3217, 0.027021, 0.027021, 0.0, 1793354700.0, (), None, 1),
                ('mcp', 'srv', 445, 445, 445, 0.003738, 0.003738, 0.0, 1793354700.0,
                 (('t1', 312, 0.002619), ('t2', 133, 0.001119)), None, 1),
                ('tool', 'Bash', 202, 202, 202, 0.001695, 0.001695, 0.0, 1793354700.0, (), None, 1)],
               (86136,), (13864,), ()],
 'mcp 30-30': [[('system', 'system prompt', 10000, 10000, 10000, 0.086, 0.086, 0.0, 1793355300.0, (), None, 1),
                ('mcp', 'srv', 11162, 11162, 11162, 0.0077928571, 0.0077928571, 0.0, 1793355300.0,
                 (('t1', 312, 0.0025566429), ('t2', 133, 0.0010923571)), ('instructions', 10717, 0.0041438571), 1),
                ('tool', 'Bash', 202, 202, 202, 0.0017353571, 0.0017353571, 0.0, 1793355300.0, (), None, 1)],
               (29353,), (21364,), ()],
 'mcp 30-31': [[('system', 'system prompt', 10000, 10000, 10000, 0.088, 0.088, 0.0, 1793442000.0, (), None, 1),
                ('mcp', 'srv', 11162, 11162, 11162, 0.0099362143, 0.0099362143, 0.0, 1793442000.0,
                 (('t1', 312, 0.0025566429), ('t2', 133, 0.0010923571)), ('instructions', 10717, 0.0062872143), 1),
                ('tool', 'Bash', 202, 202, 202, 0.0017757143, 0.0017757143, 0.0, 1793442000.0, (), None, 1)],
               (29353,), (21364,), ()],
 'mcp 31-31': [[('mcp', 'srv', 10717, 10717, 10717, 0.0021433571, 0.0021433571, 0.0, 1793442000.0, (),
                 ('instructions', 10717, 0.0021433571), 1),
                ('system', 'system prompt', 10000, 10000, 10000, 0.002, 0.002, 0.0, 1793442000.0, (), None, 1),
                ('tool', 'Bash', 202, 202, 202, 4.03571e-05, 4.03571e-05, 0.0, 1793442000.0, (), None, 1)],
               (), (20919,), ()],
 'fork 30-30': [[('system', 'system prompt', 10000, 10000, 10000, 0.082, 0.082, 0.0, 1793354700.0, (), None, 2),
                 ('skill', 'big', 3217, 3217, 3217, 0.0263776429, 0.0263776429, 0.0, 1793354700.0, (), None, 2),
                 ('mcp', 'srv', 445, 445, 445, 0.003649, 0.003649, 0.0, 1793354700.0,
                  (('t1', 312, 0.0025566429), ('t2', 133, 0.0010923571)), None, 2),
                 ('tool', 'Bash', 202, 202, 202, 0.0016546429, 0.0016546429, 0.0, 1793354700.0, (), None, 2)],
                (86136,), (13864, 13864), ()],
 'fork 29-31': [[('system', 'system prompt', 10000, 10000, 10000, 0.084, 0.084, 0.0, 1793441100.0, (), None, 2),
                 ('skill', 'big', 3217, 3217, 3217, 0.027021, 0.027021, 0.0, 1793441100.0, (), None, 2),
                 ('mcp', 'srv', 445, 445, 445, 0.003738, 0.003738, 0.0, 1793441100.0,
                  (('t1', 312, 0.002619), ('t2', 133, 0.001119)), None, 2),
                 ('tool', 'Bash', 202, 202, 202, 0.001695, 0.001695, 0.0, 1793441100.0, (), None, 2)],
                (86136,), (13864, 13864), ()]}


def _report(svc, key):
    first, last = key.split(" ")[1].split("-")
    return svc.startup(Period(datetime.date(2026, 10, int(first)), datetime.date(2026, 10, int(last))))


@pytest.mark.parametrize("name", SCENARIOS)
def test_each_period_gives_the_figures_of_pricing_the_stored_parts(name, root, service_for):
    SCENARIOS[name][0](root)
    svc = service_for(root)
    for key in (k for k in EXPECTED if k.startswith(name + " ")):
        assert _summary(_report(svc, key)) == EXPECTED[key], key  # costs are rounded to 10 places


def test_the_report_does_not_need_the_stored_parts(root, service_for):
    _mcp_return(root)
    svc = service_for(root)
    before = [_summary(_report(svc, k)) for k in EXPECTED if k.startswith("mcp ")]
    svc._conn.execute("DELETE FROM startup_items")  # what load time used to price
    assert [_summary(_report(svc, k)) for k in EXPECTED if k.startswith("mcp ")] == before


def _fresh(root, tmp_path, name):
    """The report of a store that read the Data root once, from nothing."""
    conn = store.connect(tmp_path / f"{name}.sqlite")
    ingest.ingest(conn, [root.path])
    return QueryService(conn, "UTC").startup(Period(D29, datetime.date(2026, 10, 31)))


def test_subagent_metadata_written_after_its_transcript_is_picked_up_by_the_next_ingest(root, tmp_path):
    lines = [prompt_snapshot_line("2026-10-30T09:59:00Z", system=("x" * 2_800,))]
    root.write_subagent_transcript("p", "s1", "a1", [req("m1", "2026-10-30T10:00:00Z", write_5m=12_000)],
                                   extra_lines=lines)
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [root.path])
    week = Period(D29, datetime.date(2026, 10, 31))
    assert len(QueryService(conn, "UTC").startup(week).unaccounted) == 1  # no metadata: not known to be a fork
    root.write_subagent_transcript("p", "s1", "a1", [req("m1", "2026-10-30T10:00:00Z", write_5m=12_000)],
                                   meta={"agentType": "fork"}, extra_lines=lines)
    path = root.path / "projects" / "p" / "s1" / "subagents" / "agent-a1.jsonl"
    path.write_text(path.read_text())  # same bytes: the transcript has nothing new to read
    ingest.ingest(conn, [root.path])
    assert QueryService(conn, "UTC").startup(week).unaccounted == _fresh(root, tmp_path, "fresh").unaccounted == ()


def test_removing_a_root_gives_the_figures_of_a_store_that_never_read_it(tmp_path):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    lines = [prompt_snapshot_line("2026-10-30T09:59:00Z", system=("x" * 2_800,)),
             skill_listing_line("2026-10-30T09:59:30Z", {"big": "d" * 9_000})]
    a.write_transcript("p", "s1", [req("a1", "2026-10-30T10:00:00Z", write_1h=100_000)], extra_lines=lines)
    b.write_transcript("p", "s1", [req("a1", "2026-10-30T10:00:00Z", write_1h=100_000, forked_from="x"),
                                   req("b1", "2026-10-30T10:05:00Z", cache_read=100_000)], extra_lines=lines)
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [a.path, b.path])
    root_ops.delete_root_data(conn, b.path)
    week = Period(D29, datetime.date(2026, 10, 31))
    assert _summary(QueryService(conn, "UTC").startup(week)) == _summary(_fresh(a, tmp_path, "only-a"))


def test_a_selection_gives_the_figures_of_a_store_that_holds_only_its_roots(tmp_path):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    lines = [prompt_snapshot_line("2026-10-30T09:59:00Z", system=("x" * 2_800,)),
             skill_listing_line("2026-10-30T09:59:30Z", {"big": "d" * 9_000})]
    a.write_transcript("p", "s1", [req("a1", "2026-10-30T10:00:00Z", write_1h=100_000, model="claude-haiku-5-5"),
                                   req("a2", "2026-10-30T10:10:00Z", cache_read=100_000)], extra_lines=lines)
    b.write_transcript("p", "s1", [req("b1", "2026-10-30T09:50:00Z", cache_read=90_000),
                                   req("b2", "2026-10-30T10:15:00Z", cache_read=100_000)], extra_lines=lines)
    conn = store.connect(tmp_path / "store.sqlite")
    ingest.ingest(conn, [a.path, b.path])
    week = Period(D29, datetime.date(2026, 10, 31))
    for only, name in ((a, "a"), (b, "b")):
        conn = store.connect(tmp_path / "store.sqlite")
        selected = QueryService(conn, "UTC", roots=[only.path]).startup(week)
        assert _summary(selected) == _summary(_fresh(only, tmp_path, "only-" + name))
