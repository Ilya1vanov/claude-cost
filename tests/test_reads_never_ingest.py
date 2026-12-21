"""Seam: CLI reads never ingest, print `Last ingest` on stderr, and refuse a store that isn't ready (#231, ADR-0018)."""
import io
import json
import sqlite3

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import DataRoot, req

NO_DATA = "claude-cost: no data yet; run: claude-cost ingest"
REREAD = "claude-cost: the store needs one re-read after the update; run: claude-cost ingest"
READS = [["today"], ["week"], ["drains"], ["compact"], ["extensions"], ["startup"], ["prices"],
         ["spotlight", "list"], ["spotlight", "list", "--dismissed"],
         ["spotlight", "suggestions"], ["spotlight", "search", "s1"],
         ["extensions", "list"], ["startup", "list"], ["drains", "list"], ["prices", "list"]]
SHOWS = [["extensions", "show", "x"], ["startup", "show", "x"], ["drains", "show", "x"], ["prices", "show", "x"]]


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def notes(err):
    """stderr lines minus a bare command's deprecation note."""
    return [l for l in err.splitlines() if "deprecated" not in l]


def store_file(env):
    return cli.load_config(env).store_path


@pytest.fixture
def cenv(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-10-30T01:00:00Z", output=1_000_000)])
    return configure(root)


def test_a_transcript_appended_after_ingest_is_not_counted_until_the_next_ingest(root, cenv):
    assert run(["ingest"], cenv)[0] == 0
    root.write_transcript("p", "s2", [req("m2", "2026-10-30T02:00:00Z", output=1_000_000)])
    assert json.loads(run(["today", "--json"], cenv)[1])["requests"] == 1
    assert run(["ingest"], cenv)[0] == 0
    assert json.loads(run(["today", "--json"], cenv)[1])["requests"] == 2


@pytest.mark.parametrize("argv", READS)
def test_every_read_prints_last_ingest_on_stderr_in_the_configured_timezone(cenv, argv):
    cfg = store_file(cenv).parent.parent / "config" / "config.toml"
    cfg.write_text(cfg.read_text().replace('timezone = "UTC"', 'timezone = "Asia/Tokyo"'))
    run(["ingest"], cenv)
    code, out, err = run(argv, cenv)
    assert code == 0
    assert "Last ingest: 2026-10-30 21:00" in err.splitlines()
    assert "Last ingest" not in out


def test_json_stdout_is_the_same_with_or_without_the_stderr_line(cenv):
    run(["ingest"], cenv)
    code, out, err = run(["today", "--json"], cenv)
    assert json.loads(out)["requests"] == 1 and err.count("Last ingest:") == 1


@pytest.mark.parametrize("argv", [["ingest"], ["config"], ["root", "list"]])
def test_other_commands_do_not_print_last_ingest(cenv, argv):
    run(["ingest"], cenv)
    assert "Last ingest" not in run(argv, cenv)[2]


@pytest.mark.parametrize("argv", READS + SHOWS)
def test_a_never_ingested_store_is_no_data_yet_and_is_not_created(cenv, argv):
    code, out, err = run(argv, cenv)
    assert (code, out, notes(err)) == (1, "", [NO_DATA])
    assert not store_file(cenv).exists()


def test_an_empty_store_file_is_no_data_yet(cenv):
    store_file(cenv).parent.mkdir(parents=True)
    sqlite3.connect(store_file(cenv)).close()
    code, out, err = run(["today"], cenv)
    assert (code, out, err.splitlines()) == (1, "", [NO_DATA])


@pytest.mark.parametrize("argv", READS + SHOWS)
def test_a_pending_reread_exits_1_naming_ingest(cenv, argv):
    run(["ingest"], cenv)
    raw = sqlite3.connect(store_file(cenv))
    raw.execute("DELETE FROM meta WHERE key = 'tool_calls'")
    raw.commit()
    raw.close()
    code, out, err = run(argv, cenv)
    assert (code, out, notes(err)) == (1, "", [REREAD])
    assert run(["ingest"], cenv)[0] == 0
    assert run(argv, cenv)[0] in (0, 1) and REREAD not in run(argv, cenv)[2]  # `show x` finds no item


def test_show_prints_last_ingest_too(cenv):
    run(["ingest"], cenv)
    assert run(["spotlight", "create", "Sprint"], cenv)[0] == 0
    code, out, err = run(["spotlight", "show", "Sprint", "--json"], cenv)
    assert code == 0 and "Last ingest: 2026-10-30 12:00" in err.splitlines()


def test_root_add_as_the_first_ingest_reads_every_data_root(root, cenv, tmp_path):
    side = DataRoot(tmp_path / "side")
    side.write_transcript("p", "s2", [req("m2", "2026-10-30T02:00:00Z", output=1_000_000)])
    assert run(["root", "add", str(side.path)], cenv)[0] == 0
    code, out, err = run(["today", "--json"], cenv)
    assert (code, json.loads(out)["requests"]) == (0, 2), err


def test_a_first_ingest_of_one_data_root_leaves_nothing_to_read_again(root, configure, tmp_path):
    """A fresh store holds nothing read by an older version, whichever roots it read (#213)."""
    side = DataRoot(tmp_path / "side")
    root.write_transcript("p", "s1", [req("m1", "2026-10-30T01:00:00Z", output=1_000_000)])
    side.write_transcript("p", "s2", [req("m2", "2026-10-30T02:00:00Z", output=1_000_000)])
    env = configure(root, side)
    for argv, requests in ((["ingest", "--root", str(root.path)], 1), (["ingest"], 2)):
        assert run(argv, env)[0] == 0
        code, out, err = run(["today", "--json"], env)
        assert (code, json.loads(out)["requests"]) == (0, requests), err
