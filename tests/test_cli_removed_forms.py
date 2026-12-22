"""1.0 (#270): one way to write each command. A removed form exits 2 and names its replacement."""
import argparse
import io
import re

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main

FIVE = ("startup", "extensions", "drains", "prices", "config")


@pytest.fixture(autouse=True)
def narrow_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")


def run(argv, env, main=cli.main):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def refused(argv, env, tmp_path):
    """The stderr of a command that must exit 2 before the config or the store is touched."""
    code, out, err = run(argv, env)
    assert (code, out) == (2, ""), err
    assert list(tmp_path.rglob("*.sqlite")) == [] and list(tmp_path.rglob("config.toml")) == []
    return err


@pytest.mark.parametrize("argv", [[n] for n in FIVE] + [
    ["startup", "--top", "3"], ["extensions", "--kind", "skill"], ["drains", "--since", "7d"],
    ["prices", "--json"], ["config", "--json"], ["startup", "--sin", "7d"]])
def test_bare_noun_prints_its_help_and_names_the_replacement_last(env, tmp_path, argv):
    err = refused(argv, env, tmp_path)
    assert f"usage: claude-cost {argv[0]}" in err
    last = err.rstrip("\n").splitlines()[-1]
    assert f"`claude-cost {argv[0]} list`" in last
    assert ("`claude-cost drains show <id>`" in last) == (argv[0] == "drains")


@pytest.mark.parametrize("noun", ["session", "project"])
def test_session_and_project_alone_print_their_help(env, tmp_path, noun):
    assert f"usage: claude-cost {noun}" in refused([noun], env, tmp_path)


@pytest.mark.parametrize("argv, replacement", [
    (["startup", "--top", "3", "list"], "claude-cost startup list --top 3"),
    (["extensions", "--kind", "skill", "list"], "claude-cost extensions list --kind skill"),
    (["drains", "--since", "7d", "show", "cold-resume"], "claude-cost drains show --since 7d cold-resume"),
    (["drains", "--root", "nope", "list"], "claude-cost drains list --root nope"),
    (["prices", "--json", "list"], "claude-cost prices list --json"),
    (["config", "--json", "get", "port"], "claude-cost config get --json port"),
    (["root", "--json", "list"], "claude-cost root list --json"),
    (["spotlight", "--json", "list"], "claude-cost spotlight list --json"),
    (["session", "--top", "3", "list"], "claude-cost session list --top 3"),
    (["project", "--since", "7d", "show", "app"], "claude-cost project show --since 7d app"),
    (["startup", "--project", "show", "list"], "claude-cost startup list --project show"),
    (["startup", "--project", "-home-me-app", "list"], "claude-cost startup list --project -home-me-app"),
    (["drains", "--json", "show", "unused-listing"], "claude-cost drains show --json unused-startup-item"),
])
def test_flags_before_the_subcommand_say_to_put_them_after_it(env, tmp_path, argv, replacement):
    err = refused(argv, env, tmp_path)
    assert err == f"claude-cost: put flags after the subcommand: `{replacement}`\n"


@pytest.mark.parametrize("argv, command, flag", [
    (["extensions", "--kind", "skill", "show", "x"], "extensions show", "--kind"),
    (["startup", "--top", "3", "show", "x"], "startup show", "--top"),
    (["startup", "--all", "show", "x"], "startup show", "--all"),
    (["config", "--json", "path"], "config path", "--json"),
    (["config", "--json", "edit"], "config edit", "--json"),
])
def test_an_early_flag_the_subcommand_does_not_take_is_in_no_suggested_command(env, tmp_path, argv, command, flag):
    err = refused(argv, env, tmp_path)
    assert err == (f"claude-cost: put flags after the subcommand; `claude-cost {command}` "
                   f"takes no {flag}\n")


@pytest.mark.parametrize("argv, command", [
    (["extensions", "--by", "model", "list"], "extensions list"),
    (["drains", "--json", "show"], "drains show"),
    (["session", "--top", "x", "list"], "session list"),
    (["startup", "--include-none", "list"], "startup list"),
    (["drains", "--include-none", "show", "cold-resume"], "drains show"),
])
def test_an_early_flag_suggests_no_command_that_would_not_run(env, tmp_path, argv, command):
    err = refused(argv, env, tmp_path)
    assert err == f"claude-cost: put flags after the subcommand; see `claude-cost {command} --help`\n"


@pytest.mark.parametrize("argv", [["startup", "--root", "list"], ["drains", "--session=x", "--root", "show"],
                                  ["root", "--json"], ["session", "--top", "3"]])
def test_a_flags_value_is_not_the_subcommand(env, tmp_path, argv):
    err = refused(argv, env, tmp_path)
    assert f"usage: claude-cost {argv[0]}" in err and "put flags" not in err
    assert ("needs a subcommand" in err) == (argv[0] in FIVE)


def test_an_early_flag_is_dropped_for_the_help_of_every_noun(env, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["session", "--top", "3", "list", "--help"], env=env)
    assert stop.value.code == 0 and "usage: claude-cost session list" in capsys.readouterr().out


@pytest.mark.parametrize("noun", FIVE)
def test_a_bare_noun_after_a_double_dash_names_the_replacement_last(env, tmp_path, noun):
    err = refused(["--", noun], env, tmp_path)
    assert f"`claude-cost {noun} list`" in err.rstrip("\n").splitlines()[-1]


def test_a_double_dash_is_not_suggested_as_a_flag(env, tmp_path):
    code, out, err = run(["startup", "--", "list"], env, main=ingested_main)
    assert "takes no --" not in err and "`claude-cost startup list --`" not in err


def test_an_early_shortened_flag_names_the_full_one(env, tmp_path):
    err = refused(["startup", "--sin", "7d", "list"], env, tmp_path)
    assert err == "claude-cost: unknown flag --sin; flags are not shortened: use --since\n"


@pytest.mark.parametrize("argv", [["skills"], ["skills", "--top", "5", "--json"], ["skills", "--help"],
                                  ["skills", "-h"]])
def test_skills_names_extensions_list(env, tmp_path, argv):
    err = refused(argv, env, tmp_path)
    assert err.count("\n") == 1 and "`claude-cost extensions list --kind skill`" in err


@pytest.mark.parametrize("argv, flags", [
    (["startup", "list", "--sin", "7d"], ["--since"]),
    (["drains", "list", "--sin=7d"], ["--since"]),
    (["extensions", "show", "x", "--incl"], ["--include-none"]),
    (["spotlight", "delete", "x", "--ye"], ["--yes"]),
    (["config", "get", "port", "--js"], ["--json"]),
    (["prices", "show", "--js"], ["--json"]),
    (["today", "--roo", "a"], ["--root"]),
    (["--vers"], ["--version"]),
    (["session", "list", "--s", "7d"], ["--since", "--sort", "--started-since"]),
])
def test_a_shortened_flag_names_every_full_one(env, tmp_path, argv, flags):
    err = refused(argv, env, tmp_path)
    assert err.count("\n") == 1 and err.startswith("claude-cost: ")
    assert err.rstrip("\n").split(": use ", 1)[1].split(" or ") == flags, err


def test_no_parser_accepts_shortened_flags(monkeypatch):
    built = []
    monkeypatch.setattr(cli._Parser, "parse_args",
                        lambda self, *a, **k: built.append(self) or (_ for _ in ()).throw(SystemExit(0)))
    with pytest.raises(SystemExit):
        cli.main(["today"], env={})
    todo, seen = built, 0
    while todo:
        parser = todo.pop()
        seen += 1
        assert parser.allow_abbrev is False, parser.prog
        todo += [p for a in parser._actions if isinstance(a, argparse._SubParsersAction)
                 for p in a.choices.values()]
    assert seen > 30


@pytest.mark.parametrize("argv", [["startup", "--help"], ["startup", "--top", "3", "--help"],
                                  ["startup", "--top", "3", "list", "-h"], ["startup", "list", "--sin", "7d", "-h"]])
def test_help_still_exits_0_on_stdout(env, capsys, argv):
    try:
        code, out, err = run(argv, env)
    except SystemExit as e:
        code, out, err = e.code, "", ""
    printed = capsys.readouterr()
    assert code == 0 and (out or printed.out) and not err and not printed.err


@pytest.mark.parametrize("noun", [*FIVE, "session", "project", "spotlight", "root"])
def test_noun_help_lists_each_subcommand_on_one_line(capsys, noun):
    with pytest.raises(SystemExit):
        cli.main([noun, "--help"])
    text = capsys.readouterr().out
    assert "deprecated" not in text.lower()
    block = text.split("\n  {", 1)[1].split("\n\n", 1)[0].split("\n")
    names = block[0].rstrip("}").split(",")
    assert [line.split()[0] for line in block[1:]] == names, text
    assert re.search(r"usage: claude-cost \w+ \[-h\]", text), text  # the noun takes no flags of its own


def test_no_command_prints_a_deprecation_note(env, root):
    for argv in (["config", "list"], ["prices", "list"], ["drains", "list"], ["startup", "list"],
                 ["extensions", "list"]):
        code, _, err = run(argv, env, main=ingested_main)
        assert code == 0 and "deprecated" not in err, argv


@pytest.mark.parametrize("noun", [*FIVE, "session", "project", "spotlight", "root"])
def test_a_noun_after_a_double_dash_still_needs_its_subcommand(env, noun):
    code, out, err = run(["--", noun], env)
    assert (code, out) == (2, "") and f"usage: claude-cost {noun}" in err


LISTS = ["extensions", "startup", "drains", "session", "project", "prices", "spotlight"]
ORDER_REMOVED = ("claude-cost: `--order` was removed; write the direction on the key: "
                 "`--sort KEY:asc` or `--sort KEY:desc`\n")


@pytest.mark.parametrize("noun", LISTS)
@pytest.mark.parametrize("flags", [["--order", "desc"], ["--order=desc"], ["--order"], ["--ord", "asc"],
                                   ["--sort", "name", "--order", "asc"], ["--order=asc", "--sort", "name:asc"],
                                   ["--sort", "bogus", "--order", "sideways"]])
def test_order_on_every_list_names_the_direction_suffix(env, tmp_path, noun, flags):
    assert refused([noun, "list", *flags], env, tmp_path) == ORDER_REMOVED


@pytest.mark.parametrize("argv", [["spotlight", "list", "--dismissed", "--order", "asc"],
                                  ["startup", "--order", "asc", "list"], ["drains", "--order=desc", "list"],
                                  ["extensions", "--ord", "asc", "list"]])
def test_order_in_other_places_a_list_took_it(env, tmp_path, argv):
    assert refused(argv, env, tmp_path) == ORDER_REMOVED


@pytest.mark.parametrize("noun", LISTS)
def test_list_help_has_no_order(env, capsys, noun):
    with pytest.raises(SystemExit) as stop:
        cli.main([noun, "list", "--order", "asc", "--help"], env=env)
    assert stop.value.code == 0 and "--order" not in capsys.readouterr().out


@pytest.mark.parametrize("argv, command", [
    (["drains", "show", "unused-listing"], "claude-cost drains show unused-startup-item"),
    (["drains", "show", "unused-listing", "--period", "all", "--json"],
     "claude-cost drains show unused-startup-item --period all --json"),
    (["drains", "show", "--root", "my work", "--by", "model", "unused-listing"],
     "claude-cost drains show --root 'my work' --by model unused-startup-item"),
    (["drains", "show", "--project", "unused-listing", "unused-listing", "--project", "-home-me-app"],
     "claude-cost drains show --project unused-listing unused-startup-item --project -home-me-app"),
    (["drains", "--project", "unused-listing", "show", "unused-listing"],
     "claude-cost drains show --project unused-listing unused-startup-item"),
    # the user's own command would be refused for its --include-none, so it is not suggested
    (["drains", "show", "unused-listing", "--include-none"], "claude-cost drains show unused-startup-item"),
])
def test_the_old_finding_id_suggests_the_users_command_with_the_new_id(env, tmp_path, argv, command):
    err = refused(argv, env, tmp_path)
    assert err.rstrip("\n").endswith(f"`{command}`") or err.rstrip("\n").endswith(f"run: {command}"), err
