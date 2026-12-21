"""`root add / rename / remove` and `ingest --root`: Data roots managed from the CLI (#169)."""
from __future__ import annotations

import io
import json
import tomllib
from pathlib import Path

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main, DataRoot, req

M = 1_000_000  # $20 on opus-5-5


def run(argv, env, **kw):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err, **kw)
    return code, out.getvalue(), [l for l in err.getvalue().splitlines() if not l.startswith(("warning:", "Last ingest:"))]


def ok(argv, env):
    code, out, err = run(argv, env)
    assert code == 0 and not [l for l in err if l.startswith("claude-cost:")]  # sentences go to stderr (#242)
    return out


def fails(argv, env, *words):
    code, out, err = run(argv, env)
    assert code != 0 and out == ""
    (line,) = err
    assert line.startswith("claude-cost: ")
    for w in words:
        assert w in line


def names(env):
    return [r["name"] for r in json.loads(ok(["root", "list", "--json"], env))]


def stored(env):
    """Requests in the store, as `ingest` reports them."""
    return int(ok(["ingest"], env).split()[1])


def spotlight_total(env, name):
    return json.loads(ok(["spotlight", "show", name, "--json"], env))["total"]


@pytest.fixture
def two(tmp_path, configure):
    """A configured root `a` with one session, and an unconfigured root `b` with another."""
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "aaaa1111", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    b.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)])
    return a, b, configure(a)


# --- root add ---------------------------------------------------------------------------------

def test_add_writes_the_config_and_ingests_the_new_root(two):
    a, b, env = two
    ok(["ingest"], env)
    ok(["root", "add", str(b.path), "--name", "side"], env)
    assert names(env) == ["a", "side"]
    cfg = tomllib.loads((Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml").read_text())
    assert cfg["data_roots"] == [str(a.path), {"path": str(b.path), "name": "side"}]
    assert cfg["timezone"] == "UTC"  # the rest of the file is kept
    assert stored(env) == 2  # already read by `add`


def test_add_keeps_the_default_root_when_the_config_names_none(env, tmp_path):
    home = Path(env["HOME"])
    DataRoot(home / ".claude")
    b = DataRoot(tmp_path / "b")
    ok(["root", "add", str(b.path)], env)
    assert [r["path"] for r in json.loads(ok(["root", "list", "--json"], env))] == [str(home / ".claude"), str(b.path)]


def test_add_with_a_desktop_store_records_it(two, tmp_path):
    a, b, env = two
    ok(["root", "add", str(b.path), "--desktop-store", str(tmp_path / "d")], env)
    assert json.loads(ok(["root", "list", "--json"], env))[1]["desktop_session_store"] == str(tmp_path / "d")


def test_add_without_a_name_uses_the_default_name_rule(two):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    assert names(env) == ["a", "b"]


def test_add_refuses_a_path_without_a_projects_folder(two, tmp_path):
    a, b, env = two
    (tmp_path / "empty").mkdir()
    fails(["root", "add", str(tmp_path / "empty")], env, "projects")
    fails(["root", "add", str(tmp_path / "missing")], env, "projects")
    assert names(env) == ["a"]


def test_add_of_an_existing_root_reads_it_again(two):
    a, b, env = two
    first = run(["root", "add", str(a.path)], env)
    again = run(["root", "add", str(a.path)], env)
    assert first[:2] == again[:2] == (0, first[1]) and again[1] == "a\n"
    assert names(env) == ["a"]


def test_add_of_an_existing_root_with_another_name_or_store_is_refused(two):
    a, b, env = two
    fails(["root", "add", str(a.path), "--name", "other"], env, "already")
    fails(["root", "add", str(a.path), "--desktop-store", str(a.path / "ds")], env, "already")
    assert names(env) == ["a"]
    assert run(["root", "add", str(a.path), "--name", "a"], env)[0] == 0


def test_add_refuses_a_name_that_is_taken(two):
    a, b, env = two
    fails(["root", "add", str(b.path), "--name", "a"], env, "name", "a")
    assert names(env) == ["a"]


# --- root rename ------------------------------------------------------------------------------

def test_rename_changes_only_the_name_and_keeps_the_data(two):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    ok(["ingest"], env)  # a partial first ingest leaves the store pending its full one
    ok(["spotlight", "create", "S", "--session", "bbbb2222"], env)
    ok(["root", "rename", "b", "second"], env)
    assert names(env) == ["a", "second"]
    assert spotlight_total(env, "S") == 20.0 and stored(env) == 2


def test_rename_to_a_taken_name_is_refused(two):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    fails(["root", "rename", "b", "a"], env, "name", "a")
    assert names(env) == ["a", "b"]


def test_rename_to_an_empty_name_is_refused(two):
    a, b, env = two
    fails(["root", "rename", "a", ""], env, "name")
    assert names(env) == ["a"]


def test_roots_are_given_by_name_or_path_and_unknown_ones_list_the_choices(two):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    ok(["root", "rename", str(a.path), "first"], env)  # by path
    ok(["root", "rename", "first", "one"], env)  # by name
    assert names(env) == ["one", "b"]
    fails(["root", "rename", "nope", "x"], env, "nope", "one", "b", str(b.path))


# --- root remove ------------------------------------------------------------------------------

def test_remove_drops_the_root_and_its_requests_but_keeps_spotlight_picks(two):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    ok(["ingest"], env)  # a partial first ingest leaves the store pending its full one
    ok(["spotlight", "create", "S", "--session", "aaaa1111", "--session", "bbbb2222"], env)
    assert spotlight_total(env, "S") == 40.0
    ok(["root", "remove", "b", "--yes"], env)
    assert names(env) == ["a"]
    assert spotlight_total(env, "S") == 20.0  # the pick of the removed root counts $0
    assert stored(env) == 1
    ok(["root", "add", str(b.path)], env)  # re-adding brings its sessions back
    assert spotlight_total(env, "S") == 40.0 and stored(env) == 2


def test_remove_deletes_the_roots_ingest_state_so_a_re_add_reads_it_afresh(two):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    ok(["root", "remove", str(b.path), "--yes"], env)
    b.append_to_transcript("p", "bbbb2222", [req("m3", "2026-10-29T03:00:00Z", output=M)])
    ok(["root", "add", str(b.path)], env)
    assert stored(env) == 3


def test_remove_keeps_a_request_that_another_root_also_holds(tmp_path, configure):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    for r in (a, b):  # the same request in a transcript under each root
        r.write_transcript("p", "cccc3333", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    env = configure(a, b)
    assert stored(env) == 1
    for victim in ("a", "b"):
        ok(["root", "remove", victim, "--yes"], env)
        assert stored(env) == 1
        ok(["root", "add", str(tmp_path / victim)], env)


def _three(two):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    return b, env


def test_remove_on_a_terminal_asks_naming_the_root_and_request_count(two):
    b, env = _three(two)
    prompts = []
    code, out, err = run(["root", "remove", "b"], env, is_terminal=lambda: True,
                         ask=lambda p: prompts.append(p) or "y")
    assert code == 0 and len(err) == 1 and err[0].startswith("Removed Data root b")
    (prompt,) = prompts
    assert "b" in prompt and "1 requests" in prompt
    assert names(env) == ["a"] and stored(env) == 1


@pytest.mark.parametrize("reply", ["n", ""])
def test_remove_answered_no_changes_nothing_and_exits_0(two, reply):
    b, env = _three(two)
    code, out, err = run(["root", "remove", "b"], env, is_terminal=lambda: True, ask=lambda p: reply)
    assert code == 0 and "nothing" in (out + "".join(err)).lower()
    assert names(env) == ["a", "b"] and stored(env) == 2


def test_remove_with_ended_input_changes_nothing_and_exits_0(two):
    b, env = _three(two)

    def eof(prompt):
        raise EOFError
    assert run(["root", "remove", "b"], env, is_terminal=lambda: True, ask=eof)[0] == 0
    assert names(env) == ["a", "b"]


def test_remove_yes_does_not_ask(two):
    b, env = _three(two)

    def never(prompt):
        raise AssertionError("asked")
    code, _, err = run(["root", "remove", "b", "--yes"], env, is_terminal=lambda: True, ask=never)
    assert code == 0 and names(env) == ["a"]


def test_remove_without_a_terminal_or_yes_changes_nothing_and_exits_2(two):
    b, env = _three(two)
    code, out, err = run(["root", "remove", "b"], env, is_terminal=lambda: False)
    assert code == 2 and out == ""
    (line,) = err
    assert line.startswith("claude-cost: ") and "--yes" in line and "--dry-run" in line
    assert names(env) == ["a", "b"] and stored(env) == 2


@pytest.mark.parametrize("extra", [[], ["--yes"]])
def test_remove_dry_run_reports_and_changes_nothing(two, extra):
    b, env = _three(two)
    code, out, err = run(["root", "remove", "b", "--dry-run", *extra], env, is_terminal=lambda: False)
    assert (code, err) == (0, [])
    assert out == f"would remove Data root b ({b.path}) and 1 requests\n"
    assert names(env) == ["a", "b"] and stored(env) == 2


def test_the_count_leaves_out_a_request_another_root_also_holds(tmp_path, configure):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    for r in (a, b):
        r.write_transcript("p", "cccc3333", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    b.write_transcript("p", "dddd4444", [req("m2", "2026-10-29T02:00:00Z", output=M)])
    env = configure(a, b)
    ok(["ingest"], env)
    assert ok(["root", "remove", "a", "--dry-run"], env).endswith(" and 0 requests\n")  # only the shared one
    assert ok(["root", "remove", "b", "--dry-run"], env).endswith(" and 1 requests\n")  # its own m2


@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--yes"], ["--dry-run", "--yes"]])
def test_remove_of_an_unknown_root_exits_1_with_any_flags(two, flags):
    b, env = _three(two)
    code, out, err = run(["root", "remove", "nope", *flags], env, is_terminal=lambda: False)
    assert code == 1 and out == "" and "nope" in err[0]


def test_removing_the_last_root_is_refused(two):
    a, b, env = two
    fails(["root", "remove", "a", "--yes"], env, "last")
    assert names(env) == ["a"] and stored(env) == 1


@pytest.mark.parametrize("argv", [["root", "rename", "nope", "x"], ["root", "remove", "nope"],
                                  ["ingest", "--root", "nope"], ["today", "--root", "nope"]])
def test_an_unknown_root_reference_exits_1(two, argv):
    assert run(argv, two[2])[0] == 1


def test_other_root_refusals_exit_1(two):
    a, b, env = two
    assert run(["root", "remove", "a", "--yes"], env)[0] == 1  # the last root


def test_remove_of_an_unknown_root_is_refused(two):
    a, b, env = two
    fails(["root", "remove", "nope", "--yes"], env, "nope", "a")


# --- ingest --root ----------------------------------------------------------------------------

def test_ingest_root_reads_only_the_given_roots(tmp_path, configure):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "aaaa1111", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    b.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)])
    env = configure(a, b)
    assert "1 requests" in ok(["ingest", "--root", "b"], env)
    assert "2 requests" in ok(["ingest", "--root", "a", "--root", str(b.path)], env)
    fails(["ingest", "--root", "nope"], env, "nope")


# --- review fixes -----------------------------------------------------------------------------

def test_a_relative_path_names_the_root_it_resolves_to(two, monkeypatch):
    a, b, env = two
    ok(["root", "add", str(b.path)], env)
    monkeypatch.chdir(a.path.parent)
    ok(["root", "rename", "./b", "side"], env)
    ok(["root", "rename", "../" + a.path.parent.name + "/a/../a", "first"], env)
    assert names(env) == ["first", "side"]


def test_duplicate_root_names_are_refused_when_the_setting_is_written():
    from claude_cost import config as config_mod
    entries = [{"path": "/x", "name": "n"}, {"path": "/y", "name": "n"}]
    with pytest.raises(config_mod.ConfigError, match="'n'"):
        config_mod.SETTINGS["data_roots"].coerce(entries)


STEM_TABLES = ("turns", "tool_uses", "startup_items", "compactions", "session_meta", "session_links",
               "skill_commands")


def stem_rows(env, stem):
    """Rows keyed by a transcript stem in every stem-keyed table of the store."""
    from claude_cost import store
    conn = store.connect(cli.load_config(env).store_path)
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE stem = ?", (stem,)).fetchone()[0]
                for t in STEM_TABLES}
    finally:
        conn.close()


def test_remove_deletes_the_stem_keyed_rows_of_the_root_and_a_re_add_restores_them(tmp_path, configure):
    from helpers import (compact_line, prompt_line, skill_body_line, skill_listing_line, slash_command_line,
                         tool_use_line)
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    a.write_transcript("p", "aaaa1111", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    b.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)],
                       title="t", prompt="hello", extra_lines=[
                           prompt_line("u1", "2026-10-29T01:59:00Z"),
                           compact_line("c1", "2026-10-29T02:30:00Z", 100, 10),
                           skill_listing_line("2026-10-29T01:58:00Z", {"s": "d"}),
                           tool_use_line("2026-10-29T02:01:00Z", "tu1", "Skill", {"skill": "s"}),
                           slash_command_line("k1", "2026-10-29T01:57:00Z", "/s"),
                           skill_body_line("kb1", "2026-10-29T01:57:00Z", "k1")])
    env = configure(a)
    ok(["ingest"], env)
    ok(["root", "add", str(b.path)], env)
    before = stem_rows(env, "bbbb2222")
    assert all(n > 0 for n in before.values()), before
    ok(["root", "remove", "b", "--yes"], env)
    assert not any(stem_rows(env, "bbbb2222").values())
    assert stem_rows(env, "aaaa1111")["session_links"] == 1  # the kept root's rows stay
    ok(["root", "add", str(b.path)], env)
    assert stem_rows(env, "bbbb2222") == before


def test_a_failed_store_delete_leaves_the_config_unchanged(two, monkeypatch):
    import sqlite3
    from claude_cost import root_ops
    a, b, env = two
    ok(["root", "add", str(b.path)], env)

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(root_ops, "delete_root_data", boom)
    code, _, err = run(["root", "remove", "b", "--yes"], env)
    assert code == 1 and "database is locked" in " ".join(err)
    assert names(env) == ["a", "b"]


def test_remove_recounts_the_web_searches_of_a_request_another_root_holds(tmp_path, configure):
    from helpers import web_search_result_line, web_search_use_line
    from claude_cost import store
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    ts, ts2 = "2026-10-29T01:00:00Z", "2026-10-29T01:00:05Z"
    a.write_transcript("p", "cccc3333", [req("m1", ts, output=M)], extra_lines=[
        web_search_use_line(ts, "tu1", "m1"), web_search_result_line(ts2, "tu1", 2)])
    b.write_transcript("p", "cccc3333", [req("m1", ts, output=M)])  # the same Request, without the search lines
    env = configure(a, b)
    ok(["ingest"], env)

    def searches():
        conn = store.connect(cli.load_config(env).store_path)
        try:
            return [r[0] for r in conn.execute("SELECT web_searches FROM request_copies ORDER BY path")]
        finally:
            conn.close()

    assert searches() == [2, 2]  # the fee is counted across every copy
    ok(["root", "remove", "a", "--yes"], env)
    assert searches() == [0]  # the search calls went with the root that read them


def test_cli_add_keeps_the_root_when_reading_it_fails(two, monkeypatch):
    a, b, env = two
    ok(["ingest"], env)

    def boom(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(cli, "_ingest", boom)
    code, out, err = run(["root", "add", str(b.path)], env)
    assert code == 1 and "added, but reading it failed: disk full" in err[-1] and "ingest" in err[-1]
    monkeypatch.undo()
    assert names(env) == ["a", "b"]
    assert stored(env) == 2  # `ingest` retries it


def test_add_writes_the_default_name_so_it_never_moves(tmp_path, configure):
    one, two_ = DataRoot(tmp_path / "x" / "claude"), DataRoot(tmp_path / "y" / "claude")
    one.write_transcript("p", "dddd4444", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    two_.write_transcript("p", "eeee5555", [req("m2", "2026-10-29T02:00:00Z", output=M)])
    env = configure(one)
    ok(["root", "add", str(two_.path)], env)
    cfg = tomllib.loads((Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml").read_text())
    assert cfg["data_roots"] == [str(one.path), {"path": str(two_.path), "name": "claude-2"}]
    ok(["root", "rename", "claude", "first"], env)  # the first root's name frees up "claude"
    assert names(env) == ["first", "claude-2"]  # the second keeps its name


def _store_path(env):
    from claude_cost.config import load_config
    return load_config(env).store_path


@pytest.mark.parametrize("flags, terminal, reply", [(["--dry-run"], False, "y"), ([], False, "y"), ([], True, "n")])
def test_a_refused_remove_leaves_the_store_untouched(two, flags, terminal, reply):
    b, env = _three(two)
    b.append_to_transcript("p", "bbbb2222", [req("m9", "2026-10-29T05:00:00Z", output=M)])  # ingest would write
    before = _store_path(env).read_bytes()
    run(["root", "remove", "b", *flags], env, is_terminal=lambda: terminal, ask=lambda p: reply)
    assert _store_path(env).read_bytes() == before


def test_a_dry_run_before_any_ingest_creates_no_store(tmp_path, configure):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    b.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)])
    env = configure(a, b)
    assert ok(["root", "remove", "b", "--dry-run"], env).endswith(" and 0 requests\n")
    assert not _store_path(env).exists()


def _request_rows(env):
    import sqlite3
    conn = sqlite3.connect(_store_path(env))
    try:
        return conn.execute("SELECT COUNT(*) FROM requests WHERE message_id NOT LIKE '%#advisor-%'").fetchone()[0]
    finally:
        conn.close()


def test_the_previewed_count_is_what_remove_deletes_including_a_request_held_under_two_roots(tmp_path, configure):
    a, b, c = (DataRoot(tmp_path / n) for n in "abc")
    for r in (a, b):  # m1 under two roots
        r.write_transcript("p", "cccc3333", [req("m1", "2026-10-29T01:00:00Z", output=M)])
    b.write_transcript("p", "dddd4444", [req("m2", "2026-10-29T02:00:00Z", output=M),
                                         req("m3", "2026-10-29T03:00:00Z", output=M)])
    c.write_transcript("p", "dddd4444", [req("m3", "2026-10-29T03:00:00Z", output=M)])  # m3 under b and c
    env = configure(a, b, c)
    ok(["ingest"], env)
    for victim in ("b", "a"):
        before = _request_rows(env)
        preview = int(ok(["root", "remove", victim, "--dry-run"], env).split(" and ")[1].split()[0])
        ok(["root", "remove", victim, "--yes"], env)
        assert before - _request_rows(env) == preview


def _store(env):
    return Path(env["CLAUDE_COST_DATA_DIR"]) / "store.sqlite"


def test_remove_with_a_relative_store_path_still_previews_and_removes(two, monkeypatch):
    b, env = _three(two)
    d = Path(env["CLAUDE_COST_DATA_DIR"])
    monkeypatch.chdir(d.parent)
    rel = {**env, "CLAUDE_COST_DATA_DIR": d.name}
    assert ok(["root", "remove", "b", "--dry-run"], rel).endswith(" and 1 requests\n")
    ok(["root", "remove", "b", "--yes"], rel)
    assert names(env) == ["a"]


def test_the_count_includes_the_advisor_calls_that_go_with_a_request(two):
    import sqlite3
    b, env = _three(two)
    stored(env)
    c = sqlite3.connect(_store(env))
    c.execute("INSERT INTO requests SELECT 'm2#advisor-1', " + ", ".join(
        r[1] for r in c.execute("PRAGMA table_info(requests)").fetchall()[1:]) + " FROM requests WHERE message_id = 'm2'")
    c.commit()
    c.close()
    assert ok(["root", "remove", "b", "--dry-run"], env).endswith(" and 2 requests\n")


def _downgrade(env):
    """Make the store look unversioned and missing a table, as an older release left it."""
    import sqlite3
    c = sqlite3.connect(_store(env))
    c.execute("DROP TABLE spotlight_pins")
    c.execute("PRAGMA user_version = 0")
    c.commit()
    c.close()


def test_the_count_on_an_older_store_is_exact_and_the_store_is_untouched(two):
    b, env = _three(two)
    stored(env)
    ok(["spotlight", "create", "x", "--session", "bbbb2222"], env)
    c = __import__("sqlite3").connect(_store(env))
    before = c.execute("PRAGMA user_version").fetchone()[0]
    c.close()
    _downgrade(env)
    out = ok(["root", "remove", "b", "--dry-run"], env)
    assert out.endswith(" and 1 requests\n")
    c = __import__("sqlite3").connect(_store(env))
    assert c.execute("PRAGMA user_version").fetchone()[0] == 0 < before
    c.close()


def test_an_unreadable_store_shows_an_unknown_count_never_zero(two):
    b, env = _three(two)
    stored(env)
    _store(env).write_bytes(b"not a database" * 100)
    out = ok(["root", "remove", "b", "--dry-run"], env)
    assert "unknown number of requests" in out


def test_spotlight_delete_migrates_an_older_store(two):
    b, env = _three(two)
    stored(env)
    ok(["spotlight", "create", "x", "--session", "aaaa1111"], env)
    _downgrade(env)
    code, out, err = run(["spotlight", "delete", "x", "--yes"], env)
    assert code == 0 and len(err) == 1 and err[0].startswith("Deleted Spotlight x")
