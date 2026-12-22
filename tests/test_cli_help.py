from __future__ import annotations

import io
import re
import shlex

import pytest

from claude_cost import cli

from conftest import NOW

GROUPS = {"session", "project", "spotlight", "root"}  # parents that need a subcommand; `config` also runs bare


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


LATER = NOW.replace(month=12)  # after the dates the examples use


# Examples that would change the machine or reach the network: not run here. Examples with `--yes`
# (update, uninstall, root remove, spotlight delete) are skipped too.
NOT_RUN = {("update",), ("uninstall",), ("serve",)}


def test_no_help_example_is_a_usage_error(env, capsys):
    ran = 0
    for path in leaf_commands(capsys):
        for example in examples_of(help_of(path, capsys)):
            argv = shlex.split(example)[1:]
            if tuple(path) in NOT_RUN or "--yes" in argv:
                continue
            err = io.StringIO()
            code = cli.main(argv, env=env, now=LATER, out=io.StringIO(), err=err, installer=_Installer(),
                            dashboard=_Dashboard(), run_server=lambda *a, **k: None, run_editor=lambda cmd: None,
                            open_browser=lambda url: None, is_terminal=lambda: False)
            assert code != 2, f"{example}: {err.getvalue()}"
            ran += 1
    assert ran > 40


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


def test_bare_config_still_shows_every_setting(env):
    code, out, _ = run(["config"], env)
    assert code == 0 and "source:" in out


def test_capital_v_prints_the_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["-V"])
    assert e.value.code == 0
    assert capsys.readouterr().out.startswith("claude-cost ")


def test_top_reports_non_integer_and_zero(capsys):
    for value, message in (("abc", "invalid integer: 'abc'"), ("0", "must be at least 1")):
        with pytest.raises(SystemExit) as e:
            cli.main(["extensions", "--top", value])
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
