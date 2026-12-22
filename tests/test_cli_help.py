from __future__ import annotations

import io
import re
import shlex

import pytest

from claude_cost import cli
from claude_cost.releases import Release

from conftest import NOW
from helpers import (DataRoot, instructions_line, mcp_listing_line, reminder_line, req, skill_listing_line,
                     tool_use_line)

GROUPS = {"session", "project", "spotlight", "root", "startup", "extensions", "drains", "prices", "config"}  # parents that need a subcommand


class _Installer:
    def is_tool_install(self): return True
    def install(self, wheel_url): pass
    def uninstall(self): pass
    def migrate(self, env): pass


class _Dashboard:
    def stop(self, port): pass
    def start(self): pass


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")


def run(argv, env, **kw):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err, **kw)
    return code, out.getvalue(), err.getvalue()


def help_of(argv, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main([*argv, "--help"])
    assert e.value.code == 0
    return capsys.readouterr().out


def choices(help_text):
    m = re.search(r"\{([a-z\-,]+)\}", help_text)
    return m.group(1).split(",") if m else []


def leaf_commands(capsys):
    leaves = []
    for name in choices(help_of([], capsys)):
        subs = choices(help_of([name], capsys))
        if name not in GROUPS:
            leaves.append([name])
        leaves.extend([name, s] for s in subs)
    return leaves


def examples_of(text):
    assert "\nExamples:\n" in text
    lines = text.split("\nExamples:\n", 1)[1].strip().splitlines()
    return [line.strip() for line in lines if line.strip()]


def undocumented(text):
    lines = text.splitlines()
    names = []
    section = False
    for i, line in enumerate(lines):
        if re.match(r"^[A-Za-z ]+:$", line):
            section = line in ("positional arguments:", "options:")
            continue
        if section and re.match(r"^  \S", line):
            same_line = re.match(r"^  \S.*?\s{2,}\S", line)
            next_line = i + 1 < len(lines) and re.match(r"^ {10,}\S", lines[i + 1])
            if not (same_line or next_line):
                names.append(line.strip())
    return names


def test_every_leaf_subcommand_is_documented_and_its_examples_parse(env, capsys):
    leaves = leaf_commands(capsys)
    assert len(leaves) > 30
    for path in leaves:
        text = help_of(path, capsys)
        label = " ".join(path)
        description = text.split("\n\n")[1]
        assert description.strip() and not description.startswith(("options:", "positional")), label
        assert undocumented(text) == [], label
        examples = examples_of(text)
        assert 1 <= len(examples) <= 4, label
        for example in examples:
            argv = shlex.split(example)
            assert argv[0] == "claude-cost", example
            code, _, err = run(argv[1:], env, installer=_Installer(), dashboard=_Dashboard(),
                               run_server=lambda *a, **k: None, run_editor=lambda cmd: None,
                               open_browser=lambda url: None, is_terminal=lambda: False)
            assert "usage:" not in err, f"{example}: {err}"


SESSION = "0f8c2b1e-5d7a-4c39-9a41-2f6b8e1d7c05"
OTHERS = ("3b9d6a40-1c2e-4f57-8b0a-6d4e2c9f1a83", "7e5a1f92-8c44-4d1b-a3f6-0b2d9e7c5a18")
TODAY = NOW.replace(day=31)  # the examples' dates end on 2026-10-31
TS = "2026-10-29T10:00:00Z"


class _Result:
    returncode = 0


def world(tmp_path, monkeypatch, *, work_root: bool):
    """An ingested store holding everything the help examples name, with the cwd in Project `app`."""
    home = tmp_path / "home"
    app, lib = home / "code" / "app", home / "code" / "lib"
    app.mkdir(parents=True)
    lib.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(app)
    root = DataRoot(tmp_path / "claude")
    loaded = [skill_listing_line(TS, {"grilling": "d" * 3000}), mcp_listing_line(TS, {"gh": "i" * 3000}),
              instructions_line(TS, {"/abs/path/CLAUDE.md": "c" * 3000}),
              reminder_line(TS, "session_context", "r" * 3000), tool_use_line(TS, "t1", "mcp__gh__list")]
    for sid, cwd in ((SESSION, app), (OTHERS[0], app), (OTHERS[1], lib)):
        root.write_transcript(cwd.name, sid, [
            req(f"{sid}-1", TS, write_1h=20_000, attribution_skill="grilling"),
            req(f"{sid}-2", "2026-10-29T13:00:00Z", write_1h=150_000, attribution_skill="grilling"),
        ], extra_lines=loaded, cwd=str(cwd), title="PROJ-1 checkout")
    work = DataRoot(home / ".claude-work")
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    roots = [f'"{root.path}"'] + ([f'{{ path = "{work.path}", name = "work" }}'] if work_root else [])
    (config / "config.toml").write_text(
        f"data_roots = [{', '.join(roots)}]\ndesktop_session_stores = []\ntimezone = \"UTC\"\n"
        "spotlight_key_pattern = 'PROJ-[0-9]+'\n")
    env = {"HOME": str(home), "CLAUDE_COST_CONFIG_DIR": str(config),
           "CLAUDE_COST_DATA_DIR": str(tmp_path / "data")}
    for argv in (["ingest"], ["spotlight", "create", "Checkout"], ["spotlight", "create", "Payments"]):
        code, _, err = run(argv, env)
        assert code == 0, err
    return env


def test_every_help_example_runs_on_made_up_data(tmp_path, monkeypatch, capsys):
    paths = nouns_with_help(capsys) + leaf_commands(capsys)
    examples = dict.fromkeys(e for path in paths for e in examples_of(help_of(path, capsys)))
    assert len(examples) > 80
    failed = []
    for i, example in enumerate(examples):
        argv = shlex.split(example)[1:]
        env = world(tmp_path / str(i), monkeypatch, work_root=argv[:2] != ["root", "add"])
        out, err = io.StringIO(), io.StringIO()
        # Fakes stand in for everything that would change the machine or reach the network.
        code = cli.main(argv, env=env, now=TODAY, out=out, err=err, installer=_Installer(),
                        dashboard=_Dashboard(), run_server=lambda *a, **k: None,
                        run_editor=lambda cmd: _Result(), open_browser=lambda url: None,
                        focus_tab=lambda url: False, probe_server=lambda url: None,
                        releases=lambda: Release("9.0.0", "", "https://example.com/w.whl"),
                        ask=lambda prompt: "y", is_terminal=lambda: True)
        said = out.getvalue() + err.getvalue() + capsys.readouterr().out
        if code != 0 or "deprecat" in said.lower():
            failed.append(f"{example}: exit {code}: {err.getvalue()}")
    assert failed == []


def test_session_ids_in_help_are_full_ones(capsys):
    for path in nouns_with_help(capsys) + leaf_commands(capsys):
        short = re.findall(r"(?<![\w-])(?=[a-f]*\d)[0-9a-f]{8}(?![\w-])", help_of(path, capsys))
        assert short == [], path


def test_examples_cover_the_final_flags(capsys):
    shown = "\n".join(text.split("\nExamples:\n", 1)[1]
                      for text in (help_of(path, capsys) for path in leaf_commands(capsys)))
    for flag in ("--json", "--yes", "--dry-run", "--keep-data"):
        assert flag in shown


def test_json_flag_is_explained_everywhere(capsys):
    for path in leaf_commands(capsys):
        text = help_of(path, capsys)
        if "--json" in text:
            assert "print JSON on stdout instead of text" in text, path


# Examples the parse test below does not run; the test on made-up data above runs them with fakes.
NOT_RUN = {("update",), ("uninstall",), ("serve",)}


def nouns_with_help(capsys):
    top = help_of([], capsys)
    return [[]] + [[n] for n in choices(top) if choices(help_of([n], capsys))]


def test_top_level_and_every_noun_help_end_with_two_to_four_examples_that_parse(env, capsys):
    paths = nouns_with_help(capsys)
    assert ["spotlight"] in paths and ["root"] in paths and ["drains"] in paths and len(paths) > 6
    for path in paths:
        examples = examples_of(help_of(path, capsys))
        assert 2 <= len(examples) <= 4, path
        for example in examples:
            argv = shlex.split(example)
            assert argv[0] == "claude-cost", example
            if tuple(path) in NOT_RUN or "--yes" in argv:
                continue
            code, _, err = run(argv[1:], env, installer=_Installer(), dashboard=_Dashboard(),
                               run_server=lambda *a, **k: None, run_editor=lambda cmd: None,
                               open_browser=lambda url: None, is_terminal=lambda: False)
            assert "usage:" not in err and code != 2, f"{example}: {err}"


def test_top_level_help_keeps_the_multi_value_rule(capsys):
    assert "repeat the flag" in help_of([], capsys)


POSITIONALS = {"spotlight", "session", "project", "root", "key", "model", "new_name", "text", "path", "item", "value"}


def test_positionals_are_named_after_what_they_are(capsys):
    seen = set()
    for path in leaf_commands(capsys):
        usage = " ".join(help_of(path, capsys).split("\n\n")[0].split())
        if path[0] == "serve":  # `choices` mistakes the --browser values for subcommands
            continue
        tail = usage.split("claude-cost " + " ".join(path), 1)[1]
        nested = 1
        while nested:  # `[--sort KEY[:asc|:desc]]` has a bracket inside a bracket
            tail, nested = re.subn(r"\[[^\[\]]*\]", "", tail)
        names = set(re.findall(r"(?<![-\w\[=])([A-Za-z_]+)(?=[\s\].]|$)", tail))
        assert names <= POSITIONALS, (path, names)
        seen |= names
    assert {"spotlight", "session", "root", "key", "model", "new_name", "text", "path"} <= seen


def test_remove_and_delete_point_at_each_other(capsys):
    assert "delete" in help_of(["spotlight", "remove"], capsys)
    assert "remove" in help_of(["spotlight", "delete"], capsys)


def test_search_and_add_show_the_jq_xargs_pipe(capsys):
    for action in ("search", "add"):
        text = help_of(["spotlight", action], capsys)
        assert "search" in text and "--json" in text and "jq" in text and "xargs" in text and "spotlight add" in text, action
        assert "xargs -r claude-cost spotlight add" in text, action


@pytest.mark.parametrize("argv", [[], ["spotlight"], ["root"]])
def test_missing_subcommand_prints_full_help_on_stderr_and_exits_2(env, argv):
    code, out, err = run(argv, env)
    assert code == 2 and out == ""
    assert "usage: claude-cost" in err and "options:" in err
    assert "_action" not in err
    if argv:
        assert f"claude-cost {argv[0]}" in err
        assert "required" not in err


def test_capital_v_prints_the_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["-V"])
    assert e.value.code == 0
    assert capsys.readouterr().out.startswith("claude-cost ")


def test_top_reports_non_integer_and_zero(capsys):
    for value, message in (("abc", "invalid integer: 'abc'"), ("0", "must be at least 1")):
        with pytest.raises(SystemExit) as e:
            cli.main(["extensions", "list", "--top", value])
        assert e.value.code == 2
        assert message in capsys.readouterr().err


def test_every_yes_flag_has_the_same_help(capsys):
    seen = []
    for path in leaf_commands(capsys):
        text = help_of(path, capsys)
        if "--yes" in text:
            seen.append(path)
            assert re.search(r"--yes\s+don't ask for confirmation\n", text), path
    assert len(seen) >= 3
