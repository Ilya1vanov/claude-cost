"""The name of a deferred tool has a rate of its own, per tokenizer (#262, ADR-0016). Each reader of
the segment tables (report, Drain, Explore) prices it by the Request's tokenizer."""
import datetime
import json
import sqlite3

import pytest

from claude_cost import ingest, startup, store, tokens
from claude_cost.query import Period, QueryService

from helpers import (DataRoot, deferred_tools_line, instructions_line, prompt_snapshot_line, req,
                     skill_listing_line)

D29, D30 = datetime.date(2026, 10, 29), datetime.date(2026, 10, 30)
OLDER, NEWER = "claude-haiku-4-5", "claude-opus-5-5"
NAME = "mcp__srv__" + "n" * 7_135  # 7_145 characters: 4_203 tokens newer, 2_802 older
T = "2026-10-30T10:{:02d}:00Z"


def _listing(ts, lines: dict[str, str], uuid="dt"):
    """A `deferred_tools_delta` whose lines carry descriptions."""
    att = {"type": "deferred_tools_delta", "addedNames": list(lines),
           "addedLines": [n + d for n, d in lines.items()], "removedNames": []}
    return json.dumps({"type": "attachment", "uuid": f"{uuid}-{ts}", "timestamp": ts, "attachment": att})


def _rows(report):
    return {(r.kind, r.name): r for r in report.rows}


def _sliced(svc, lo, hi):
    """Explore's price of every Request of [lo, hi), unfiltered."""
    columns = ", ".join(startup._COSTS)
    found = {r["message_id"]: {c: r[c] for c in startup._COSTS} for r in svc._conn.execute(
        f"SELECT message_id, {columns} FROM requests WHERE ts_epoch >= ? AND ts_epoch < ?", (lo, hi))}
    return startup.price_slice(svc._conn, found)


def _agree(svc, period):
    """The three readers' cost per item over the Period; they must be the same."""
    lo, hi = svc._bounds(period)
    report = {k: r.cost for k, r in _rows(svc.startup(period)).items()}
    charged = startup.charge_items(svc._conn, lo, hi, lambda p, k, n: True)
    drained = {(kind, name): c.cost for (_, kind, name), c in charged.items.items()}
    sliced = {k: cost for k, (cost, _) in _sliced(svc, lo, hi).items.items()}
    usable = {k: v for k, v in report.items() if k[0] in ("tool", "mcp", "skill", "agent")}
    assert drained == pytest.approx(usable)
    assert sliced == pytest.approx(report)
    return report, charged


def test_a_name_takes_the_name_rate_of_the_requests_tokenizer_and_its_line_the_startup_rate(root, service_for):
    root.write_transcript("p", "new", [req("a", T.format(1), model=NEWER, write_1h=100_000)],
                          extra_lines=[_listing(T.format(0), {"LongToolName": ": " + "d" * 278})])
    root.write_transcript("p", "old", [req("b", T.format(1), model=OLDER, write_1h=100_000)],
                          extra_lines=[_listing(T.format(0), {"OtherToolName": ""})])
    rows = _rows(service_for(root).startup(Period(D30, D30)))
    assert rows["tool", "LongToolName"].tokens == round(12 / 1.7 + 280 / 2.8)
    assert rows["tool", "OtherToolName"].tokens == round(13 / 2.55)


def test_an_mcp_tool_with_a_description_adds_its_name_and_line_up(root, service_for):
    root.write_transcript("p", "s1", [req("a", T.format(1), write_1h=100_000)],
                          extra_lines=[_listing(T.format(0), {"mcp__srv__go": ": " + "d" * 1_398})])
    report = service_for(root).startup(Period(D30, D30))
    row = _rows(report)["mcp", "srv"]
    assert row.tokens == row.tools[0].tokens == round(12 / 1.7 + 1_400 / 2.8)
    assert report.main_starts == (row.tokens,)


def test_a_tool_defined_in_full_counts_neither_its_name_nor_its_line(root, service_for):
    snapshot = prompt_snapshot_line(T.format(0), tools=[{"name": "Bash", "description": "d" * 500}])
    root.write_transcript("p", "s1", [req("a", T.format(1), write_1h=100_000)],
                          extra_lines=[snapshot, _listing(T.format(0), {"Bash": ": " + "d" * 500})])
    row = _rows(service_for(root).startup(Period(D30, D30)))["tool", "Bash"]
    chars = len('{"name":"Bash","description":"","input_schema":{"type":"object"}}') + 500
    assert row.tokens == round(chars / 2.8)


def test_every_reader_agrees_when_a_stream_changes_tokenizer_and_a_period_cuts_it(root, service_for):
    root.write_transcript("p", "s1", [
        req("a", "2026-10-29T10:00:00Z", model=OLDER, write_1h=100_000),
        req("b", "2026-10-30T10:00:00Z", model=NEWER, cache_read=100_000),
        req("c", "2026-10-30T10:05:00Z", model=OLDER, cache_read=100_000),
    ], extra_lines=[deferred_tools_line("2026-10-29T09:59:00Z", (NAME,)),
                    skill_listing_line("2026-10-29T09:59:00Z", {"big": "d" * 9_000}),
                    instructions_line("2026-10-29T09:59:30Z", {"/repo/a.md": "x" * 4_000})])
    svc = service_for(root)
    read = {m: r for m, r in svc._conn.execute(
        "SELECT message_id, cost_cache_read / cache_read_tokens FROM requests WHERE cache_read_tokens > 0")}
    for period in (Period(D29, D29), Period(D30, D30), Period(D29, D30)):
        _agree(svc, period)
    report, charged = _agree(svc, Period(D30, D30))
    assert report["mcp", "srv"] == pytest.approx(len(NAME) / 1.7 * read["b"] + len(NAME) / 2.55 * read["c"])
    assert charged.requests["b"].tokens > charged.requests["c"].tokens


def test_a_stream_whose_rest_is_names_only_is_charged(root, service_for):
    root.write_transcript("p", "s1", [req("a", T.format(1), write_1h=100_000)],
                          extra_lines=[deferred_tools_line(T.format(0), (NAME,))])
    svc = service_for(root)
    report, _ = _agree(svc, Period(D30, D30))
    assert report["mcp", "srv"] == pytest.approx(len(NAME) / 1.7 * 8e-6)
    assert svc.startup(Period(D30, D30)).unaccounted == (100_000 - round(len(NAME) / 1.7),)


def test_the_context_cap_and_the_cache_split_count_names_at_their_rate(root, service_for):
    """Name and skill are one stretch after the front: what the cache read does not cover is shared by
    tokens, and a Request whose context is smaller than the estimate is scaled down by the same."""
    root.write_transcript("p", "s1", [req("a", T.format(1), cache_read=1_000, write_1h=1_000)],
                          extra_lines=[deferred_tools_line(T.format(0), ("x" * 3_400,)),
                                       skill_listing_line(T.format(0), {"big": "d" * 5_600})])
    report, charged = _agree(service_for(root), Period(D30, D30))
    name, skill = report["tool", "x" * 3_400], report["skill", "big"]
    assert name / skill == pytest.approx((3_400 / 1.7) / (len("- big: " + "d" * 5_600) / 2.8))
    assert charged.requests["a"].tokens == pytest.approx(2_000)  # the context, not the 4_003 estimated


def test_the_surcharge_is_split_between_a_name_and_a_skill_by_token_share(root, service_for):
    root.write_transcript("p", "s1", [req("a", T.format(1), write_1h=100_000)],
                          extra_lines=[deferred_tools_line(T.format(0), ("x" * 3_400,)),
                                       skill_listing_line(T.format(0), {"big": "d" * 5_593})])
    svc = service_for(root)
    charged = startup.charge_items(svc._conn, float("-inf"), float("inf"), lambda p, k, n: True,
                                   lambda mid, tokens, cost: 6.0)
    by_name = {name: c.surcharge for (_, _, name), c in charged.items.items()}
    assert by_name == pytest.approx({"x" * 3_400: 3.0, "big": 3.0})  # 2_000 tokens each


def test_a_name_under_two_data_roots_is_priced_under_each_selection(tmp_path, service_for):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    for r in (a, b):
        r.write_transcript("p", "s1", [req("a", T.format(1), write_1h=100_000)],
                           extra_lines=[deferred_tools_line(T.format(0), (NAME,))])
    for roots in (None, [a.path]):
        report, _ = _agree(service_for(a, b, selection=roots), Period(D30, D30))
        assert report["mcp", "srv"] == pytest.approx(len(NAME) / 1.7 * 8e-6)


@pytest.mark.parametrize("version", [13, 15])
def test_an_update_prices_stored_names_at_the_new_rate_with_no_transcript(root, tmp_path, version):
    path = root.write_transcript("p", "s1", [req("a", T.format(1), write_1h=100_000)],
                                 extra_lines=[deferred_tools_line(T.format(0), (NAME,))])
    db = tmp_path / "store.sqlite"
    conn = store.connect(db)
    ingest.ingest(conn, [root.path])
    QueryService(conn, "UTC").startup(Period(D30, D30))  # a computed result
    conn.close()
    path.unlink()
    raw = sqlite3.connect(db)  # the shape before: what was priced at the old rate, and kept
    if version < 14:
        raw.executescript("DROP TABLE computed_results; DROP TABLE computed_results_stamp;"
                          "DROP TABLE startup_segments; DROP TABLE startup_segment_items;"
                          "DROP TABLE startup_streams; DROP TABLE startup_item_ids;"
                          "DROP TABLE startup_request_rates;")
    else:
        for column in ("chars_names", "name_chars_per_token", "rate_names", "sum_names"):
            raw.execute(f"ALTER TABLE startup_request_rates DROP COLUMN {column}")
        raw.execute("UPDATE startup_segments SET zone = 'rest'")
        assert raw.execute("SELECT COUNT(*) FROM computed_results").fetchone()[0] == 1
    raw.execute(f"PRAGMA user_version = {version}")
    raw.commit()
    raw.close()
    conn = store.connect(db)  # no ingest: reads never ingest
    row = _rows(QueryService(conn, "UTC").startup(Period(D30, D30)))["mcp", "srv"]
    assert (row.tokens, row.cost) == (round(len(NAME) / 1.7), pytest.approx(len(NAME) / 1.7 * 8e-6))
    assert not ingest.pending_reread(conn)


@pytest.mark.parametrize("rates", ["NEWER_RATES", "OLDER_RATES"])
def test_the_fingerprint_covers_both_name_rates(monkeypatch, rates):
    before = tokens.fingerprint()
    monkeypatch.setitem(getattr(tokens, rates), "name", 9.0)
    assert tokens.fingerprint() != before
