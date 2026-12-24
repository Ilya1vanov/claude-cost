"""The renamed `startup list` columns, and the old `--sort` keys and JSON fields kept beside them (#300)."""
import io
import json

import pytest

from conftest import NOW
from helpers import ingested_main, prompt_snapshot_line, req, skill_listing_line

LOADED = "2026-10-29T09:00:00Z"
RENAMED = {"main": "main_cost", "subagent": "subagent_cost", "loaded": "sessions_loaded",
           "used": "sessions_used"}
FIELDS = {"main_cost": "est_main_cost", "subagent_cost": "est_subagent_cost",
          "sessions_loaded": "sessions_loaded", "sessions_used": "sessions_used"}


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def env(root, configure):
    """Three skills whose main cost, subagent cost and Session counts each rank them differently."""
    def session(sid, skill, tokens, calls=(), agent=None):
        lines = [prompt_snapshot_line(LOADED, system=("s" * 2_000,)),
                 skill_listing_line(LOADED, {skill: "d" * 900})]
        reqs = [req(f"m-{sid}-{agent}", "2026-10-29T10:00:00Z", write_5m=tokens, tool_calls=calls)]
        if agent:
            root.write_subagent_transcript("p", sid, agent, reqs, extra_lines=lines)
        else:
            root.write_transcript("p", sid, reqs, extra_lines=lines)

    session("s1", "a:one", 90_000)
    for sid in ("s2", "s3", "s4"):
        session(sid, "b:two", 10_000)
    for sid in ("s5", "s6"):
        session(sid, "c:three", 20_000, calls=(("Skill", {"skill": "c:three"}),))
    session("s2", "a:one", 200_000, agent="a1")
    return configure(root)


@pytest.mark.parametrize("by", [(), ("--by", "plugin")], ids=["items", "plugins"])
@pytest.mark.parametrize("old, new", RENAMED.items())
def test_an_old_sort_key_orders_like_the_new_one_and_says_it_is_deprecated(env, by, old, new):
    argv = ["startup", "list", *by, "--sort"]
    for suffix in ("", ":asc"):
        code, out, err = run([*argv, new + suffix], env)
        assert code == 0 and "deprecated" not in err
        old_code, old_out, old_err = run([*argv, old + suffix], env)
        notice = f"claude-cost: sort key '{old}' is deprecated; use '{new}'"
        assert (old_code, old_out) == (0, out)
        assert old_err.splitlines().count(notice) == 1
        assert f"Sort: {new} {suffix[1:] or 'desc'}" in old_err.splitlines()
        data = json.loads(run([*argv, old + suffix, "--json"], env)[1])
        assert data["sort"] == [{"key": new, "direction": suffix[1:] or "desc"}]
        values = [r[FIELDS[new]] for r in data["plugins" if by else "items"]]
        known = [v for v in values if v is not None]
        assert known == sorted(known, reverse=not suffix) and len(set(known)) > 1


@pytest.mark.parametrize("old, new", RENAMED.items())
def test_an_old_and_a_new_key_for_one_column_are_the_same_key_twice(env, old, new):
    code, out, err = run(["startup", "list", "--sort", new, "--sort", f"{old}:asc"], env)
    assert (code, out) == (2, "")
    assert err == f"claude-cost: sort key '{new}' is given twice; give each key once\n"


def test_the_comma_error_suggests_the_new_keys(env):
    code, out, err = run(["startup", "list", "--sort", "loaded,used:asc"], env)
    assert (code, out) == (2, "")
    assert err.endswith("repeat the flag: --sort sessions_loaded --sort sessions_used:asc\n")


def test_an_empty_sort_key_is_still_unknown(env):
    code, out, err = run(["startup", "list", "--sort", ""], env)
    assert (code, out) == (2, "") and "unknown sort key ''" in err


@pytest.mark.parametrize("argv", [("list",), ("list", "--by", "plugin"), ("show", "c:three"),
                                  ("show", "system prompt")])
def test_json_has_the_new_fields_and_the_old_ones_with_the_same_values(env, argv):
    code, out, err = run(["startup", *argv, "--json"], env)
    assert code == 0, err
    data = json.loads(out)
    rows = [data] if argv[0] == "show" else data.get("plugins") or data["items"]
    for r in rows:
        assert (r["sessions_loaded"], r["sessions_used"]) == (r["loaded"], r["used"])
    assert "deprecated" not in err


def test_show_prints_the_new_names(env):
    code, out, err = run(["startup", "show", "c:three"], env)
    assert code == 0, err
    names = [line.split(":")[0] for line in out.splitlines()]
    assert names[4:8] == ["main cost", "subagent cost", "sessions loaded", "sessions used"]
