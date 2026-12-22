"""Seam: `claude-cost startup show mcp/<server>` and the query service: the uses and last use of each
tool of an MCP server, and the dash where calls without a tool name leave it unknown (#265)."""
import io
import json
import sqlite3

import pytest

from claude_cost import cli, computed_results, ingest, store
from conftest import NOW
from helpers import deferred_tools_line, ingested_main, mcp_listing_line, req

USED, IDLE = "mcp__gh__issues", "mcp__gh__prs"
LISTED = [mcp_listing_line("2026-10-01T09:00:00Z", {"gh": "i"}),
          deferred_tools_line("2026-10-01T09:00:00Z", (USED, IDLE))]


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def _session(root, sid, day, *calls, project="p"):
    """A Session on `day` of October that loaded the server and made `calls`."""
    return root.write_transcript(
        project, sid, [req(f"{sid}-{day}", f"2026-10-{day:02}T10:00:00Z", write_5m=12_000,
                           tool_calls=tuple((c, {}) for c in calls))], extra_lines=LISTED)


def _tools(env, *argv):
    code, out, err = run(["startup", "show", "mcp/gh", "--json", *argv], env)
    assert code == 0, err
    return {t["name"]: (t["uses"], t["last_used"]) for t in json.loads(out)["tools"]}


def _forget_names(env, *stems):
    """Leave the calls of these transcripts without a tool name, as for ones that are gone."""
    conn = store.connect(cli.load_config(env).store_path)
    with conn:
        for stem in stems:
            conn.execute("UPDATE tool_uses SET tool = NULL WHERE stem = ?", (stem,))
        computed_results.clear(conn)
    conn.close()


def test_each_tool_shows_its_uses_in_the_period_and_its_last_use_ever(root, configure):
    _session(root, "old", 2, USED, USED)
    _session(root, "new", 29, USED)
    env = configure(root)
    assert _tools(env) == {"issues": (1, "2026-10-29"), "prs": (0, None)}
    assert _tools(env, "--period", "all") == {"issues": (3, "2026-10-29"), "prs": (0, None)}
    # the Period narrows the uses alone
    assert _tools(env, "--since", "2026-10-02", "--until", "2026-10-02")["issues"] == (2, "2026-10-29")


def test_text_has_uses_and_last_use_columns_with_dashes_where_there_is_none(root, configure):
    _session(root, "s1", 29, USED)
    code, out, _ = run(["startup", "show", "mcp/gh"], configure(root))
    table = [line.split() for line in out.split("\n\n")[1].splitlines()]
    assert code == 0 and table[0] == ["part", "tokens", "cost", "uses", "last", "used"]
    assert [row[0:1] + row[3:] for row in table[1:]] == [
        ["instructions", "—", "—"], ["issues", "1", "2026-10-29"], ["prs", "0", "—"]]


@pytest.mark.parametrize("day, argv, expected", [
    # unnamed calls in the Period: any of them may be a use of a tool with none known
    (29, (), {"issues": (None, None), "prs": (None, None)}),
    # unnamed calls before the Period, and no known use ever: still unknown
    (2, (), {"issues": (None, None), "prs": (None, None)}),
], ids=["inside", "outside"])
def test_a_tool_with_no_known_use_is_unknown_when_its_server_has_unnamed_calls(root, configure, day, argv, expected):
    _session(root, "gone", day, USED)
    _session(root, "kept", 28)
    env = configure(root)
    run(["startup", "list"], env)
    _forget_names(env, "gone")
    assert _tools(env, *argv) == expected
    assert "—" in run(["startup", "show", "mcp/gh"], env)[1]


@pytest.mark.parametrize("unnamed_day, uses", [(2, 0), (29, None)], ids=["before the Period", "inside it"])
def test_an_older_known_use_gives_zero_only_without_unnamed_calls_in_the_period(root, configure, unnamed_day, uses):
    _session(root, "named", 3, USED)
    _session(root, "gone", unnamed_day, IDLE)
    _session(root, "kept", 28)
    env = configure(root)
    run(["startup", "list"], env)
    _forget_names(env, "gone")
    assert _tools(env)["issues"] == (uses, "2026-10-03")


def test_session_filters_narrow_the_uses_and_the_last_use_and_the_unnamed_calls(root, configure):
    _session(root, "s1", 27, USED)
    _session(root, "s2", 29, USED, IDLE, project="other")
    _session(root, "gone", 28, USED)
    env = configure(root)
    run(["startup", "list"], env)
    _forget_names(env, "gone")
    assert _tools(env) == {"issues": (2, "2026-10-29"), "prs": (1, "2026-10-29")}
    for argv in (("--session", "s1"), ("--project", "p", "--started-since", "2026-10-27")):
        assert _tools(env, *argv)["issues"] == (1, "2026-10-27")
    assert _tools(env, "--session", "s1")["prs"] == (0, None)  # the unnamed call is left out too
    assert _tools(env, "--project", "p")["prs"] == (None, None)  # here it is counted
    assert _tools(env, "--project", "other") == {"issues": (1, "2026-10-29"), "prs": (1, "2026-10-29")}


def _old_store(env):
    """The store as version 17 left it: no tool names, and the transcripts read before this change."""
    path = cli.load_config(env).store_path
    raw = sqlite3.connect(path)
    raw.executescript("ALTER TABLE tool_uses DROP COLUMN tool; PRAGMA user_version = 17;"
                      "UPDATE meta SET value = '1' WHERE key = 'transcripts_read';")
    raw.commit()
    raw.close()
    return path


def test_an_update_names_the_calls_whose_transcript_still_exists_and_counts_none_twice(root, configure):
    _session(root, "kept", 27, USED)
    gone = _session(root, "gone", 28, IDLE)
    env = configure(root)
    assert run(["ingest"], env)[0] == 0
    path = _old_store(env)
    gone.unlink()
    conn = store.connect(path)
    assert ingest.pending_reread(conn)
    for rebuild in (False, False, True):
        ingest.ingest(conn, [root.path], rebuild=rebuild)
        assert [tuple(r) for r in conn.execute("SELECT stem, tool FROM tool_uses ORDER BY stem")] == [
            ("gone", None), ("kept", "issues")]
    conn.close()
    assert _tools(env) == {"issues": (1, "2026-10-27"), "prs": (None, None)}
    item = json.loads(run(["startup", "show", "mcp/gh", "--json"], env)[1])
    assert item["uses"] == 2 and "uses" not in item["instructions"]


def test_an_update_names_a_call_from_the_copy_that_is_left(root, configure):
    original = _session(root, "s1", 27, USED)
    root.write_transcript("p", "s2", [req("s1-27", "2026-10-27T10:00:00Z", write_5m=12_000, session_id="s1",
                                          forked_from="s1", tool_calls=((USED, {}),))], extra_lines=LISTED)
    env = configure(root)
    assert run(["ingest"], env)[0] == 0
    path = _old_store(env)
    original.unlink()
    conn = store.connect(path)
    ingest.ingest(conn, [root.path])
    assert [tuple(r) for r in conn.execute("SELECT stem, tool FROM tool_uses")] == [("s1", "issues")]
