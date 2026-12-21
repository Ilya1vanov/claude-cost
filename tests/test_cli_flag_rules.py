"""#241: multi-value flags repeat (only `--kind` also splits on commas) and no flag is silently ignored."""
import io

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main
from test_findings import _cold_session


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env(root, configure):
    _cold_session(root)
    return configure(root)


def kinds_line(err):
    return next(l for l in err.splitlines() if l.startswith("Kinds:"))


FORMS = [["--kind", "skill", "--kind", "mcp"], ["--kind", "skill,mcp"],
         ["--kind", "skill", "--kind", "mcp,skill"], ["--kind", "skill,mcp", "--kind", "mcp"]]


@pytest.mark.parametrize("flags", FORMS)
@pytest.mark.parametrize("prefix,expected", [
    (["extensions", "list"], "Kinds: skill,mcp"),
    (["extensions"], "Kinds: skill,mcp"),
    (["startup", "list"], "Kinds: tool,system"),
    (["startup"], "Kinds: tool,system"),
])
def test_repeated_commaed_and_mixed_kinds_give_the_same_result(env, prefix, expected, flags):
    if prefix[0] == "startup":
        flags = [f.replace("skill", "tool").replace("mcp", "system") for f in flags]
    code, _, err = run(prefix + flags, env)
    assert code == 0, err
    if prefix[-1] == "list":
        assert kinds_line(err) == expected


@pytest.mark.parametrize("prefix", [["extensions", "list"], ["extensions"], ["startup", "list"], ["startup"]])
def test_kinds_before_and_after_the_subcommand_add_up(env, prefix):
    kind = "tool" if prefix[0] == "startup" else "skill"
    other = "system" if prefix[0] == "startup" else "mcp"
    argv = [prefix[0], "--kind", kind] + prefix[1:] + (["--kind", other] if len(prefix) > 1 else [])
    code, _, err = run(argv, env)
    assert code == 0, err
    if len(prefix) > 1:
        assert kinds_line(err) == f"Kinds: {kind},{other}"


@pytest.mark.parametrize("argv", [
    ["extensions", "list", "--kind", "skill", "--kind", "nope"],
    ["extensions", "list", "--kind", "skill,nope"],
    ["extensions", "--kind", "nope", "list"],
    ["startup", "list", "--kind", "tool", "--kind", "nope"],
    ["startup", "--kind", "nope"],
])
def test_an_unknown_kind_in_any_repeat_exits_2_and_lists_the_valid_kinds(env, argv, capsys):
    with pytest.raises(SystemExit) as e:
        run(argv, env)
    captured = capsys.readouterr()
    assert e.value.code == 2 and captured.out == ""
    assert "unknown kind 'nope'" in captured.err
    assert ("choose from skill, agent, mcp" if argv[0] == "extensions" else "choose from system, tool, mcp") in captured.err


def test_a_data_root_name_with_a_comma_works_in_root(env, tmp_path):
    from helpers import DataRoot, req
    other = DataRoot(tmp_path / "other")
    other.write_transcript("p", "dddd4444", [req("m9", "2026-10-29T02:00:00Z", output=5)])
    assert run(["root", "add", str(other.path), "--name", "a,b"], env)[0] == 0
    code, _, err = run(["today", "--root", "a,b"], env)
    assert code == 0 and "Data roots: a,b" in err


def test_a_spotlight_name_with_a_comma_works_in_include(env):
    assert run(["spotlight", "create", "A,B"], env)[0] == 0
    code, out, err = run(["spotlight", "create", "C", "--include", "A,B"], env)
    assert code == 0, err


@pytest.mark.parametrize("flag", [["--sort", "name"], ["--order", "asc"], ["--root", "claude"]])
def test_dismissed_refuses_flags_it_would_ignore(env, flag):
    code, out, err = run(["spotlight", "list", "--dismissed"] + flag, env)
    assert code == 2 and out == ""
    assert f"drop {flag[0]}" in err


def test_dismissed_alone_still_works(env):
    assert run(["spotlight", "list", "--dismissed"], env)[0] == 0


def test_top_level_help_states_the_multi_value_rule_once(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert text.count("repeat the flag") == 1 and "--kind" in text


def test_every_root_help_says_use_only_this_data_root(capsys):
    seen = 0
    for path in (["today"], ["week"], ["drains"], ["compact"], ["extensions"], ["extensions", "list"],
                 ["extensions", "show"], ["startup", "list"], ["spotlight", "list"], ["ingest"]):
        with pytest.raises(SystemExit):
            cli.main(path + ["--help"])
        text = " ".join(capsys.readouterr().out.split())
        if "--root" in text:
            assert "use only this Data root" in text, path
            seen += 1
    assert seen >= 8
