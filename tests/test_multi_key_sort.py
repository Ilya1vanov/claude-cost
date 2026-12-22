"""`--sort KEY[:asc|:desc]`, up to three times, on every `list` (#247)."""
import io
import json
import os

import pytest

from conftest import NOW
from helpers import deferred_tools_line, ingested_main, instructions_line, prompt_snapshot_line, req

M = 1_000_000  # output tokens: $20 on the test model
T = "2026-10-29T10:0{}:00Z"


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def names(argv, env):
    code, out, err = run(argv, env)
    assert code == 0, err
    return [line.split()[1] for line in out.splitlines()[1:]]


@pytest.fixture
def agents(root, configure):
    """Five agents tied on requests and cost so that each later key has something to decide.
    name: requests, cost. alpha 1 $20; bravo 1 $40; echo 1 $40; delta 2 $40; charlie 2 $60."""
    root.write_transcript("p", "s1", [req("m0", T.format(0), output=M)])
    runs = {"alpha": [M], "bravo": [2 * M], "charlie": [M, 2 * M], "delta": [M, M], "echo": [2 * M]}
    for n, (agent, outputs) in enumerate(runs.items(), 1):
        root.write_subagent_transcript(
            "p", "s1", agent, [req(f"{agent}{i}", T.format(n), output=o) for i, o in enumerate(outputs)],
            meta={"agentType": agent})
    return configure(root)


LIST = ["extensions", "list", "--period", "week"]


def test_a_second_key_orders_the_ties_of_the_first(agents):
    assert names([*LIST, "--sort", "requests:asc", "--sort", "cost:asc", "--sort", "name:desc"], agents) == [
        "alpha", "echo", "bravo", "delta", "charlie"]
    assert names([*LIST, "--sort", "requests:asc", "--sort", "cost:asc"], agents) == [
        "alpha", "bravo", "echo", "delta", "charlie"]  # a full tie keeps query order


def test_a_key_without_a_direction_takes_the_columns_natural_one(agents):
    assert names([*LIST, "--sort", "requests:asc", "--sort", "cost", "--sort", "name"], agents) == [
        "bravo", "echo", "alpha", "charlie", "delta"]


def test_top_cuts_after_sorting_by_every_key(agents):
    argv = [*LIST, "--sort", "requests:asc", "--sort", "cost:asc", "--sort", "name:desc", "--top", "2"]
    assert names(argv, agents) == ["alpha", "echo"]


def test_stderr_shows_every_key_and_direction(agents):
    _, _, err = run([*LIST, "--sort", "requests:asc", "--sort", "cost"], agents)
    assert "Sort: requests asc, cost desc" in err.splitlines()
    _, _, err = run([*LIST, "--sort", "cost"], agents)
    assert "Sort: cost desc" in err.splitlines()


@pytest.mark.parametrize("key,direction", [("requests", "asc"), ("name", "desc"), ("cost", "asc")])
def test_order_on_a_single_key_is_the_same_as_the_suffix(agents, key, direction):
    old = run([*LIST, "--sort", key, "--order", direction], agents)
    new = run([*LIST, "--sort", f"{key}:{direction}"], agents)
    assert old[0] == new[0] == 0 and old[1] == new[1]
    assert f"Sort: {key} {direction}" in old[2].splitlines() and f"Sort: {key} {direction}" in new[2].splitlines()


@pytest.fixture
def startups(root, configure):
    """Two unused tools, and three items whose use cannot be seen (uses is missing)."""
    root.write_transcript("p", "s1", [req("m1", T.format(1), write_5m=12_000)], extra_lines=[
        prompt_snapshot_line(T.format(0), system=("x" * 28_000,)),
        instructions_line(T.format(0), {"/repo/a": "x" * 280, "/repo/b": "x" * 560}),
        deferred_tools_line(T.format(0), ("Glob", "WebFetch"))])
    return configure(root)


def items(argv, env):
    code, out, err = run(["startup", "list", "--json", *argv], env)
    assert code == 0, err
    return [i["name"] for i in json.loads(out)["items"]]


@pytest.mark.parametrize("first", ["uses", "uses:asc"])
def test_rows_missing_a_key_go_last_and_the_next_key_orders_them(startups, first):
    assert items(["--sort", first, "--sort", "name:desc"], startups) == [
        "WebFetch", "Glob", "system prompt", "/repo/b", "/repo/a"]


@pytest.mark.parametrize("second", ["uses:asc", "uses:desc"])
def test_a_missing_second_key_goes_last_in_either_direction(startups, second):
    assert items(["--sort", "loaded", "--sort", second, "--sort", "name:desc"], startups) == [
        "WebFetch", "Glob", "system prompt", "/repo/b", "/repo/a"]


def test_json_sort_and_order_describe_the_first_key(startups):
    _, out, _ = run(["startup", "list", "--json", "--sort", "last_loaded:asc", "--sort", "tokens"], startups)
    data = json.loads(out)
    assert (data["sort"], data["order"]) == ("last_loaded", "asc")


USAGE_ERRORS = [
    (["--sort", "name,cost"], "--sort takes one key, got 'name,cost'; repeat the flag: --sort name --sort cost"),
    (["--sort", "name:asc,bogus"], "repeat the flag: --sort name:asc --sort bogus"),
    (["--sort", "bogus"], "unknown sort key 'bogus'; choose from "),
    (["--sort", "name", "--sort", "bogus:asc"], "unknown sort key 'bogus'; choose from "),
    (["--sort", "name:up"], "unknown sort direction 'up' in 'name:up'; choose from asc, desc"),
    (["--sort", "name:"], "unknown sort direction '' in 'name:'; choose from asc, desc"),
    (["--sort", "kind", "--sort", "name", "--sort", "kind", "--sort", "name"],
     "--sort takes at most 3 keys, got 4"),
    (["--sort", "name", "--sort", "name:desc"], "sort key 'name' is given twice"),
    (["--order", "asc"], "--order works only with a single --sort that has no direction"),
    (["--sort", "name:asc", "--order", "asc"], "write the direction on the key: --sort name:asc"),
    (["--sort", "kind", "--sort", "name", "--order", "asc"], "--order works only with a single --sort"),
]
LISTS = ["extensions", "startup", "drains", "prices", "spotlight", "session", "project"]
BOTH_HAVE_KIND_AND_NAME = ["extensions", "startup", "spotlight"]


def refused(noun, argv, env, message):
    code, out, err = run([noun, "list", *argv], env)
    assert (code, out) == (2, "")
    assert message in err and err.startswith("claude-cost: ") and err.count("\n") == 1  # no filter lines yet


@pytest.mark.parametrize("noun", BOTH_HAVE_KIND_AND_NAME)
@pytest.mark.parametrize("argv,message", USAGE_ERRORS)
def test_usage_errors_exit_2_before_anything_is_read(agents, noun, argv, message):
    refused(noun, argv, agents, message)


@pytest.mark.parametrize("noun", LISTS)
def test_every_list_refuses_a_bare_order(agents, noun):
    refused(noun, ["--order", "desc"], agents, "--order works only with a single --sort")


def test_one_column_under_two_names_is_given_twice(agents):
    refused("extensions", ["--sort", "avg/invocation", "--sort", "avg_per_invocation:asc"], agents, "given twice")


def listed(noun, argv, env):
    code, out, err = run([noun, "list", "--json", *argv], env)
    assert code == 0, err
    assert any(l.startswith("Sort: ") and ", " in l for l in err.splitlines())
    data = json.loads(out)
    return data["prices"] if noun == "prices" else data


def test_drains_list_sorts_by_two_keys(agents):
    assert [f["id"] for f in listed("drains", ["--sort", "kind:desc", "--sort", "id:desc"], agents)] == [
        "wide-subagent", "fork-subagent", "fable-usage", "unused-startup-item", "oversized-context", "cold-resume"]


def test_prices_list_sorts_by_two_keys(agents):
    rows = [(r["output"], r["model"]) for r in listed("prices", ["--sort", "output", "--sort", "model:desc"], agents)]
    assert len({output for output, _ in rows}) < len({model for _, model in rows})  # models tie on output
    assert rows == sorted(rows, reverse=True)


@pytest.fixture
def activity(root, configure):
    """Four Sessions, each in a Project of its own, with ties for each key to decide.
    requests, cost: s1 1 $20; s2 1 $40; s3 1 $40; s4 2 $40."""
    for n, (outputs, key) in enumerate([([M], "pa"), ([2 * M], "pb"), ([2 * M], "pc"), ([M, M], "pd")], 1):
        root.write_transcript(key, f"s{n}", [req(f"m{n}-{i}", T.format(n), output=o) for i, o in enumerate(outputs)])
    return configure(root)


@pytest.mark.parametrize("noun,column,field,expected", [
    ("session", "id", "id", ["s1", "s3", "s2", "s4"]),
    ("project", "name", "key", ["pa", "pc", "pb", "pd"]),
])
def test_session_and_project_lists_sort_by_three_keys(activity, noun, column, field, expected):
    argv = ["--sort", "requests:asc", "--sort", "cost:asc", "--sort", f"{column}:desc"]
    assert [r[field] for r in listed(noun, argv, activity)] == expected


@pytest.fixture
def spotlights(root, configure):
    """PROJ-1 and PROJ-2 total $20 each; "Sprint 5" includes a $60 Session."""
    for n, (session, output, branch) in enumerate(
            [("aaaa1111", M, "proj-1"), ("bbbb2222", M, "proj-2"), ("cccc3333", 3 * M, "main")]):
        root.write_transcript("p", session, [req(f"m{n}", T.format(n), output=output)], branch=branch)
    env = configure(root)
    with open(os.path.join(env["CLAUDE_COST_CONFIG_DIR"], "config.toml"), "a") as f:
        f.write('spotlight_key_pattern = "PROJ-\\\\d+"\n')
    code, _, err = run(["spotlight", "create", "Sprint 5", "--session", "cccc3333"], env)
    assert code == 0, err
    return env


def test_spotlight_list_sorts_by_two_keys(spotlights):
    assert [s["name"] for s in listed("spotlight", ["--sort", "total:asc", "--sort", "name:desc"], spotlights)] == [
        "PROJ-2", "PROJ-1", "Sprint 5"]


@pytest.mark.parametrize("order", ["asc", "desc"])
def test_drains_bare_order_offers_no_equivalent_command(agents, order):
    refused("drains", ["--order", order], agents,
            f"drop --order to keep detector order, or choose a key: --sort KEY:{order} (id, kind, ")


@pytest.mark.parametrize("argv,hint", [
    (["--order", "asc"], "--sort cost:asc"),  # the default column, which the older form ordered
    (["--sort", "kind", "--sort", "name:asc", "--order", "desc"], "--sort kind:desc --sort name:asc"),
])
def test_the_order_error_gives_the_call_to_write_instead(agents, argv, hint):
    refused("extensions", argv, agents, f"write the direction on the key: {hint}\n")


@pytest.mark.parametrize("timezone,expected", [
    ("UTC", ["/repo/big", "/repo/small"]),          # one day: cost decides
    ("Etc/GMT-14", ["/repo/small", "/repo/big"]),   # midnight falls between the two loads
])
def test_last_loaded_sorts_by_the_day_shown_so_the_next_key_orders_one_day(root, configure, timezone, expected):
    for session, at, name, size in [("s1", "09:00", "big", 28_000), ("s2", "10:00", "small", 280)]:
        stamp = f"2026-10-29T{at}:00Z"
        root.write_transcript("p", session, [req(f"m-{name}", stamp, write_5m=12_000)],
                              extra_lines=[instructions_line(stamp, {f"/repo/{name}": "x" * size})])
    env = configure(root)
    with open(os.path.join(env["CLAUDE_COST_CONFIG_DIR"], "config.toml")) as f:
        config = f.read()
    with open(os.path.join(env["CLAUDE_COST_CONFIG_DIR"], "config.toml"), "w") as f:
        f.write(config.replace('"UTC"', f'"{timezone}"'))
    argv = ["--kind", "instructions", "--sort", "last_loaded", "--sort", "cost:desc"]
    assert items(argv, env) == expected
    assert names(["startup", "list", *argv], env) == expected


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_a_blank_price_note_is_missing_and_goes_last(agents, direction):
    notes = [r["tier_note"] for r in json.loads(run(
        ["prices", "list", "--json", "--sort", f"note:{direction}"], agents)[1])["prices"]]
    filled = [n for n in notes if n]
    assert filled and len(filled) < len(notes)
    assert notes == sorted(filled, reverse=direction == "desc") + [""] * (len(notes) - len(filled))


@pytest.mark.parametrize("argv,hint", [
    (["--sort", "cost,asc"], "--sort cost:asc"),
    (["--sort", "cost, name"], "--sort cost --sort name"),
    (["--sort", "cost, desc ,name,asc"], "--sort cost:desc --sort name:asc"),
    (["--sort", "kind", "--sort", "cost,name"], "--sort kind --sort cost --sort name"),
    (["--sort", "cost,name", "--sort", "cost"], "--sort cost --sort name"),
    (["--sort", "cost:asc,desc"], "--sort cost:asc"),  # a direction with no key to take it is dropped
    (["--sort", "asc,cost"], "--sort cost"),
    (["--sort", "cost,name", "--sort", "asc"], "--sort cost --sort name"),
])
def test_the_comma_error_gives_a_call_that_works(agents, argv, hint):
    refused("extensions", argv, agents, f"repeat the flag: {hint}\n")
    assert run(["extensions", "list", *hint.split()], agents)[0] == 0


@pytest.mark.parametrize("argv", [["--sort", "kind,name,cost,share"],
                                  ["--sort", "kind,name", "--sort", "cost", "--sort", "share"]])
def test_the_comma_error_suggests_at_most_three_keys(agents, argv):
    refused("extensions", argv, agents, "repeat the flag, at most 3 keys: --sort kind --sort name --sort cost\n")


def test_a_comma_with_no_key_suggests_the_form(agents):
    refused("extensions", ["--sort", " , "], agents, "repeat the flag: --sort KEY\n")


@pytest.mark.parametrize("argv,offers", [
    (["--sort", "cost:asc", "--order", "desc"], "--sort cost:asc or --sort cost:desc"),
    (["--sort", "kind:asc", "--sort", "name", "--order", "desc"],
     "--sort kind:asc --sort name or --sort kind:desc --sort name"),
])
def test_an_order_against_the_keys_direction_names_the_conflict_and_offers_both(agents, argv, offers):
    refused("extensions", argv, agents, f"says asc and --order says desc; use one: {offers}\n")


@pytest.mark.parametrize("noun,key", [*((noun, "") for noun in LISTS), ("drains", "detector order")])
def test_a_key_that_names_no_column_is_refused(agents, noun, key):
    refused(noun, ["--sort", key], agents, f"unknown sort key {key!r}")


@pytest.mark.parametrize("noun", LISTS)
def test_order_help_says_deprecated_and_names_the_replacement(env, capsys, noun):
    with pytest.raises(SystemExit):
        ingested_main([noun, "list", "--help"], env=env, now=NOW)
    text = " ".join(capsys.readouterr().out.split())
    assert "--order {asc,desc} deprecated: use --sort KEY:asc|desc" in text
