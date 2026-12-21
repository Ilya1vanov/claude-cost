"""`claude-cost spotlight …` (ticket #58): happy paths, JSON shapes and one-line errors."""
import io
import json
import os
import re
import subprocess
import sys

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main, req

M = 1_000_000  # $20 on opus-5-5


@pytest.fixture
def cenv(root, configure):
    root.write_transcript("p", "aaaa1111", [req("m1", "2026-10-29T01:00:00Z", output=M)],
                          branch="proj-1", title="Ticket one")
    root.write_transcript("p", "bbbb2222", [req("m2", "2026-10-29T02:00:00Z", output=M)],
                          branch="proj-2", title="Ticket two")
    root.write_transcript("p", "cccc3333", [req("m3", "2026-10-29T03:00:00Z", output=M)],
                          prompt="keyless work", title="Keyless topic")
    env = configure(root)
    with open(os.path.join(env["CLAUDE_COST_CONFIG_DIR"], "config.toml"), "a") as f:
        f.write('spotlight_key_pattern = "PROJ-\\\\d+"\n')
    return env


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(["spotlight", *argv], env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def errors(err):
    """stderr without the first-run retention warning and the `list` filter lines."""
    return [l for l in err.splitlines() if not l.startswith(("warning:", "Period:", "Sort:", "Data roots:", "Last ingest:"))]


def ok(argv, env):
    code, out, err = run(argv, env)
    assert code == 0 and not [l for l in errors(err) if l.startswith("claude-cost:")]  # sentences go to stderr (#242)
    return out


def fails(argv, env, *words):
    code, out, err = run(argv, env)
    assert code != 0 and out == ""
    (line,) = errors(err)
    assert line.startswith("claude-cost: ")
    for w in words:
        assert w in line


def show(env, name):
    return json.loads(ok(["show", name, "--json"], env))


def names(env):
    return {r["name"] for r in json.loads(ok(["list", "--json"], env))}


def test_create_show_and_list(cenv):
    ok(["create", "Sprint 5", "--session", "cccc3333", "--include", "PROJ-1", "--include", "PROJ-2"], cenv)
    data = show(cenv, "Sprint 5")
    assert data["name"] == "Sprint 5" and data["kind"] == "picked"
    assert data["total"] == pytest.approx(60.0) and data["sessions"] == 3 and data["includes"] == 2
    assert data["picked"] == ["cccc3333"]
    assert [(i["name"], i["kind"], i["sessions"]) for i in data["included"]] == [
        ("PROJ-1", "auto", 1), ("PROJ-2", "auto", 1)]
    by = {s["id"]: s for s in data["members"]}
    assert set(by) == {"aaaa1111", "bbbb2222", "cccc3333"}
    assert by["aaaa1111"]["label"] == "Ticket one" and by["aaaa1111"]["cost"] == pytest.approx(20.0)
    assert by["aaaa1111"]["via"] == "PROJ-1" and by["cccc3333"]["picked"] is True
    assert {"id", "label", "cost", "requests", "joined_as", "picked", "key_matched", "via"} == set(by["cccc3333"])

    rows = {r["name"]: r for r in json.loads(ok(["list", "--json"], cenv))}
    assert set(rows) == {"Sprint 5", "PROJ-1", "PROJ-2"}
    assert {"id", "key", "name", "kind", "locked", "total", "requests", "sessions", "includes",
            "first_activity", "last_activity"} == set(rows["Sprint 5"])
    assert rows["Sprint 5"]["includes"] == 2 and rows["PROJ-1"]["kind"] == "auto"

    text = ok(["list"], cenv)
    assert "Sprint 5" in text and "$60.00" in text
    shown = ok(["show", "Sprint 5"], cenv)
    assert "Sprint 5" in shown and "Ticket one" in shown and "PROJ-2" in shown


def test_add_remove_include_exclude_delete(cenv):
    ok(["create", "S"], cenv)
    ok(["add", "S", "aaaa1111", "cccc3333"], cenv)
    assert show(cenv, "S")["picked"] == ["aaaa1111", "cccc3333"]
    ok(["remove", "S", "aaaa1111"], cenv)
    assert show(cenv, "S")["picked"] == ["cccc3333"]
    ok(["include", "S", "PROJ-1", "PROJ-2"], cenv)
    assert show(cenv, "S")["includes"] == 2
    ok(["exclude", "S", "PROJ-1"], cenv)
    assert [i["name"] for i in show(cenv, "S")["included"]] == ["PROJ-2"]
    ok(["delete", "S", "--yes"], cenv)
    assert "S" not in names(cenv)


def test_add_to_an_auto_spotlight(cenv):
    ok(["add", "PROJ-1", "cccc3333"], cenv)
    assert show(cenv, "PROJ-1")["sessions"] == 2


def test_search_uses_the_picker_ranking(cenv):
    found = json.loads(ok(["search", "ticket", "--json"], cenv))
    assert {r["id"] for r in found} == {"aaaa1111", "bbbb2222"}
    assert set(found[0]) == {"id", "label", "cost", "kind"}
    svc = cli._open(cli.load_config(cenv))
    assert [r["id"] for r in found] == [c.session_id for c in svc.search_sessions("ticket", "")]
    assert "aaaa1111" in ok(["search", "ticket"], cenv)
    assert json.loads(ok(["search", "zzzzzz", "--json"], cenv)) == []


def test_unknown_spotlights_are_one_line_errors(cenv):
    ok(["create", "S"], cenv)
    fails(["show", "Nope"], cenv, "Nope")
    for flags in ([], ["--dry-run"], ["--yes"], ["--yes", "--dry-run"]):
        fails(["delete", "Nope", *flags], cenv, "Nope")
    fails(["add", "Nope", "aaaa1111"], cenv, "Nope")
    fails(["remove", "Nope", "aaaa1111"], cenv, "Nope")
    fails(["include", "Nope", "PROJ-1"], cenv, "Nope")
    fails(["include", "S", "Nope"], cenv, "Nope")
    fails(["exclude", "Nope", "PROJ-1"], cenv, "Nope")
    fails(["create", "T", "--include", "Nope"], cenv, "Nope")
    assert "T" not in names(cenv)


def test_unknown_sessions_are_one_line_errors(cenv):
    ok(["create", "S"], cenv)
    fails(["add", "S", "aaaa1111", "ghost"], cenv, "ghost", "claude-cost ingest")
    assert show(cenv, "S")["picked"] == []  # nothing saved
    fails(["create", "T", "--session", "ghost"], cenv, "ghost", "claude-cost ingest")
    assert "T" not in names(cenv)


def test_a_session_written_after_the_last_ingest_is_unknown_until_the_next_ingest(root, cenv):
    ok(["create", "S"], cenv)
    root.write_transcript("p", "dddd4444", [req("m4", "2026-10-29T04:00:00Z", output=M)], title="New one")
    fails(["add", "S", "dddd4444"], cenv, "dddd4444", "claude-cost ingest")
    assert ingested_main(["ingest"], env=cenv, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0
    ok(["add", "S", "dddd4444"], cenv)
    assert show(cenv, "S")["picked"] == ["dddd4444"]


def test_invalid_nesting_and_duplicates_are_one_line_errors(cenv):
    ok(["create", "Sprint", "--include", "PROJ-1"], cenv)
    ok(["create", "Other"], cenv)
    fails(["include", "Other", "Sprint"], cenv, "cannot be included")
    fails(["include", "Sprint", "Sprint"], cenv, "itself")
    fails(["include", "PROJ-2", "PROJ-1"], cenv, "Auto-spotlight")
    ok(["create", "Sprint"], cenv)  # names need not be unique


def test_runs_as_a_subprocess(cenv):
    env = {**os.environ, **cenv}

    def sub(*argv):
        return subprocess.run([sys.executable, "-c", "from claude_cost.cli import main_entry; main_entry()",
                               "spotlight", *argv], env=env, capture_output=True, text=True)

    assert subprocess.run([sys.executable, "-c", "from claude_cost.cli import main_entry; main_entry()",
                           "ingest"], env=env, capture_output=True, text=True).returncode == 0
    assert sub("create", "S", "--session", "aaaa1111").returncode == 0
    r = sub("show", "S", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["picked"] == ["aaaa1111"]
    r = sub("show", "Nope")
    assert r.returncode != 0 and r.stdout == "" and len(errors(r.stderr)) == 1


def test_remove_dismisses_a_key_match_and_restore_brings_it_back(cenv):
    ok(["remove", "PROJ-1", "aaaa1111"], cenv)
    data = show(cenv, "PROJ-1")
    assert data["members"] == [] and data["sessions"] == 0
    assert [(d["id"], d["label"]) for d in data["dismissed"]] == [("aaaa1111", "Ticket one")]
    assert set(data["dismissed"][0]) == {"id", "label", "cost"}
    text = ok(["show", "PROJ-1"], cenv)
    assert "dismissed" in text and "aaaa1111" in text
    ok(["restore", "PROJ-1", "aaaa1111"], cenv)
    data = show(cenv, "PROJ-1")
    assert [m["id"] for m in data["members"]] == ["aaaa1111"] and data["dismissed"] == []
    ok(["restore", "PROJ-1", "aaaa1111"], cenv)  # nothing to undo
    fails(["restore", "Nope", "aaaa1111"], cenv, "Nope")


def test_totals_print_without_a_sign(cenv):
    ok(["create", "S", "--session", "cccc3333"], cenv)
    for argv in (["list"], ["show", "S"], ["search", "ticket"], ["suggestions"]):
        assert "+$" not in ok(argv, cenv)
    assert "  $20.00  " in ok(["list"], cenv)


def test_a_failed_multi_argument_command_changes_nothing(cenv):
    ok(["create", "S", "--session", "aaaa1111", "--session", "bbbb2222"], cenv)
    ok(["include", "S", "PROJ-1"], cenv)
    ok(["remove", "PROJ-1", "aaaa1111"], cenv)  # dismissed
    before = {n: show(cenv, n) for n in ("S", "PROJ-1", "PROJ-2")}

    fails(["include", "S", "PROJ-2", "nosuch"], cenv, "nosuch")
    fails(["exclude", "S", "PROJ-1", "nosuch"], cenv, "nosuch")
    fails(["restore", "PROJ-1", "aaaa1111", "ghost"], cenv, "ghost")
    assert {n: show(cenv, n) for n in before} == before


def test_create_prints_only_the_new_id_and_show_accepts_it(cenv):
    first = ok(["create", "Sprint"], cenv)
    second = ok(["create", "Sprint"], cenv)  # duplicate names stay allowed (ADR-0004)
    assert first.endswith("\n") and first.strip() and first.strip() == first[:-1]
    assert " " not in first.strip() and second != first
    shown = json.loads(ok(["show", first.strip(), "--json"], cenv))
    assert shown["name"] == "Sprint"


def delete(env, extra, *, terminal, reply="y"):
    out, err = io.StringIO(), io.StringIO()
    asked = []
    code = ingested_main(["spotlight", "delete", "S", *extra], env=env, now=NOW, out=out, err=err,
                    ask=lambda p: asked.append(p) or reply, is_terminal=lambda: terminal)
    return code, out.getvalue(), err.getvalue(), asked


def test_delete_on_a_terminal_asks_naming_the_spotlight(cenv):
    ok(["create", "S"], cenv)
    code, out, err, asked = delete(cenv, [], terminal=True, reply="y")
    assert code == 0 and "S" in asked[0] and "S" not in names(cenv)


@pytest.mark.parametrize("reply", ["n", ""])
def test_delete_declined_or_ended_changes_nothing(cenv, reply):
    ok(["create", "S"], cenv)
    code, out, err, _ = delete(cenv, [], terminal=True, reply=reply)
    assert code == 0 and "S" in names(cenv)


def test_delete_yes_skips_the_prompt(cenv):
    ok(["create", "S"], cenv)
    code, out, err, asked = delete(cenv, ["--yes"], terminal=True)
    assert (code, asked) == (0, []) and "S" not in names(cenv)


def test_delete_without_a_terminal_or_yes_exits_2(cenv):
    ok(["create", "S"], cenv)
    code, out, err, asked = delete(cenv, [], terminal=False)
    assert (code, out, asked) == (2, "", [])
    assert "--yes" in err and "--dry-run" in err and "S" in names(cenv)


@pytest.mark.parametrize("extra", [["--dry-run"], ["--dry-run", "--yes"]])
def test_delete_dry_run_prints_and_changes_nothing(cenv, extra):
    sid = ok(["create", "S"], cenv).strip()
    code, out, err, asked = delete(cenv, extra, terminal=False)
    assert (code, out, asked) == (0, f"would delete Spotlight S (id {sid})\n", [])
    assert "S" in names(cenv)


def _store_bytes(env):
    from claude_cost.config import load_config
    return load_config(env).store_path.read_bytes()


@pytest.mark.parametrize("extra, terminal, reply", [(["--dry-run"], False, "y"), ([], False, "y"),
                                                    ([], True, "n")])
def test_a_refused_delete_does_not_ingest_or_touch_the_store(cenv, root, extra, terminal, reply):
    ok(["create", "S"], cenv)
    root.write_transcript("p", "dddd4444", [req("m4", "2026-10-29T04:00:00Z", output=M)])  # ingest would write
    before = _store_bytes(cenv)
    delete(cenv, extra, terminal=terminal, reply=reply)
    assert _store_bytes(cenv) == before


def test_delete_with_no_store_yet_is_a_plain_unknown_spotlight_and_creates_none(cenv):
    from claude_cost.config import load_config
    code, out, err, _ = delete(cenv, ["--dry-run"], terminal=False)
    assert code == 1 and "no Spotlight named 'S'" in err and out == ""
    assert not load_config(cenv).store_path.exists()


# --- `spotlight list` as a table (#225) ---

def run_list(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["spotlight", "list", *argv], env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_list_is_an_aligned_table_sorted_by_total_descending(cenv):
    ok(["create", "Sprint 5", "--session", "cccc3333", "--include", "PROJ-1", "--include", "PROJ-2"], cenv)
    code, out, err = run_list([], cenv)
    lines = out.splitlines()
    assert code == 0
    assert lines[0].split() == ["id", "name", "key", "kind", "locked", "total", "sessions", "includes"]
    assert "Sprint 5" in lines[1] and "$60.00" in lines[1]
    totals = [float(re.search(r"\$([\d.]+)", l).group(1)) for l in lines[1:]]
    assert totals == sorted(totals, reverse=True)
    assert "Sort: total desc\n" in err and "Period: all time\n" in err and "Data roots:" in err


def test_list_sorts_by_a_column_and_rejects_an_unknown_key(cenv):
    ok(["create", "Alpha"], cenv)
    _, out, err = run_list(["--sort", "name"], cenv)
    names_ = [l.split()[1] for l in out.splitlines()[1:]]  # names here have no spaces
    assert names_ == sorted(names_) and "Sort: name asc\n" in err
    _, out, _ = run_list(["--sort", "name", "--order", "desc"], cenv)
    assert [l.split()[1] for l in out.splitlines()[1:]] == sorted(names_, reverse=True)
    code, out, err = run_list(["--sort", "bogus"], cenv)
    assert code == 2 and out == "" and "choose from id, name, key, kind, locked, total, sessions, includes" in err


def test_list_json_keeps_its_shape_and_prints_the_filter_lines(cenv):
    ok(["create", "Alpha"], cenv)
    code, out, err = run_list(["--json"], cenv)
    rows = json.loads(out)
    assert {"id", "key", "name", "kind", "locked", "total", "requests", "sessions", "includes",
            "first_activity", "last_activity"} == set(rows[0])
    assert "Sort: total desc\n" in err


# --- exit codes for names and safe repeats (#239) --------------------------------------------

def _two_named(env, name="Twin"):
    ok(["create", name, "--session", "aaaa1111"], env)
    ok(["create", name, "--session", "bbbb2222"], env)
    return sorted(r["id"] for r in json.loads(ok(["list", "--json"], env)) if r["name"] == name)


@pytest.mark.parametrize("argv", [
    ["show", "Twin"], ["rename", "Twin", "X"], ["delete", "Twin", "--yes"], ["add", "Twin", "cccc3333"],
    ["remove", "Twin", "aaaa1111"], ["include", "Twin", "PROJ-1"], ["exclude", "Twin", "PROJ-1"],
])
def test_an_ambiguous_name_exits_2_and_lists_the_ids(cenv, argv):
    ids = _two_named(cenv)
    code, out, err = run(argv, cenv)
    assert code == 2 and out == ""
    assert all(i in err for i in ids)


@pytest.mark.parametrize("argv", [
    ["show", "Nope"], ["lock", "Nope"], ["unlock", "Nope"], ["delete", "Nope", "--yes"],
    ["add", "Nope", "aaaa1111"], ["restore", "Nope", "aaaa1111"], ["dismiss-key", "Nope"],
])
def test_a_name_matching_nothing_exits_1(cenv, argv):
    assert run(argv, cenv)[0] == 1


def test_repeating_a_change_exits_0_with_the_same_stdout(cenv):
    ok(["create", "S", "--session", "cccc3333"], cenv)
    ok(["create", "T"], cenv)
    for argv in (["add", "S", "aaaa1111"], ["include", "S", "T"], ["exclude", "S", "T"],
                 ["lock", "PROJ-1"], ["unlock", "PROJ-1"], ["dismiss-key", "PROJ-2"],
                 ["restore-key", "PROJ-2"], ["remove", "PROJ-1", "aaaa1111"],
                 ["restore", "PROJ-1", "aaaa1111"]):
        first = run(argv, cenv)
        again = run(argv, cenv)
        assert first[0] == again[0] == 0, argv
        assert first[1] == again[1], argv


def test_restore_errors_stay_for_unknown_sessions_and_non_auto_spotlights(cenv):
    ok(["create", "S", "--session", "cccc3333"], cenv)
    assert run(["restore", "PROJ-1", "zzzz9999"], cenv)[0] == 1
    assert run(["restore", "S", "cccc3333"], cenv)[0] == 1
    assert run(["restore-key", "NOPE-1"], cenv)[0] == 1


def test_remove_rejects_an_unknown_session_and_changes_nothing(cenv):
    ok(["create", "S", "--session", "aaaa1111", "--session", "bbbb2222"], cenv)
    code, out, err = run(["remove", "S", "aaaa1111", "zzzz9999"], cenv)
    assert code == 1 and out == ""
    assert show(cenv, "S")["sessions"] == 2


def test_a_delete_repeated_exits_1(cenv):
    ok(["create", "S"], cenv)
    assert run(["delete", "S", "--yes"], cenv)[0] == 0
    assert run(["delete", "S", "--yes"], cenv)[0] == 1
