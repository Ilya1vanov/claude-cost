"""`config list` and `--json` on `config set` and `ingest` through `main`."""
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


@pytest.mark.parametrize("argv", [["config", "list"], ["config", "get", "port"], ["config", "set", "port", "9321"],
                                  ["config", "path"]])
def test_config_forms_print_nothing_on_stderr(env, argv):
    assert run(argv, env)[2] == ""


def test_config_list_and_get_take_json(env):
    run(["config", "set", "port", "9321"], env)
    assert isinstance(json.loads(run(["config", "list", "--json"], env)[1]), list)
    assert json.loads(run(["config", "get", "port", "--json"], env)[1])["value"] == 9321


def test_config_set_json_prints_the_get_object(env):
    code, out, _ = run(["config", "set", "port", "9321", "--json"], env)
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
