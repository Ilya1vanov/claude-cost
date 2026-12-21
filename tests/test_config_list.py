"""`config list`, the deprecated bare `config`, and `--json` on `config set` and `ingest` through `main`."""
import io
import json

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import req


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_config_list_prints_what_bare_config_prints(env, flag):
    code, out, err = run(["config", "list", *flag], env)
    bcode, bout, berr = run(["config", *flag], env)
    assert code == bcode == 0 and out == bout and out
    assert err == ""
    assert "`claude-cost config list`" in berr and "next major release" in berr


@pytest.mark.parametrize("argv", [["config", "list"], ["config", "get", "port"], ["config", "set", "port", "9321"],
                                  ["config", "path"]])
def test_other_config_forms_print_no_deprecation_note(env, argv):
    assert run(argv, env)[2] == ""


def test_config_json_goes_before_or_after_the_subcommand(env):
    run(["config", "set", "port", "9321"], env)
    for argv in (["config", "--json", "list"], ["config", "list", "--json"]):
        assert isinstance(json.loads(run(argv, env)[1]), list)
    assert json.loads(run(["config", "--json", "get", "port"], env)[1])["value"] == 9321


@pytest.mark.parametrize("argv", [["config", "set", "port", "9321", "--json"], ["config", "--json", "set", "port", "9321"]])
def test_config_set_json_prints_the_get_object(env, argv):
    code, out, _ = run(argv, env)
    assert code == 0 and json.loads(out) == {"name": "port", "value": 9321, "source": "config"}
    assert run(["config", "get", "port", "--json"], env)[1] == out


def test_config_set_without_json_is_unchanged(env):
    assert run(["config", "set", "port", "9321"], env)[1] == "port = 9321\n"


def test_ingest_json_prints_the_request_count(root, configure):
    root.write_transcript("p", "s", [req("m1", "2026-10-25T10:00:00Z")])
    env = configure(root)
    code, out, _ = run(["ingest", "--json"], env)
    assert code == 0 and json.loads(out) == {"requests": 1}
    assert run(["ingest"], env)[1] == "Ingested: 1 requests in the store\n"
