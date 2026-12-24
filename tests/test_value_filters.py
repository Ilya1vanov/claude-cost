"""Value filters: `--min-FIELD` and `--max-FIELD` on the numeric columns of `list` (#294).
NOW is 2026-10-30; 1M output tokens = $20, so 250k = $5."""
import io
import json

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main, req


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def rows(argv, env):
    code, out, err = run([*argv, "--json"], env)
    assert code == 0, err
    return json.loads(out)


def ids(argv, env):
    return [r["id"] for r in rows(["session", "list", *argv], env)]


def names(argv, env):
    return [r["name"] for r in rows(["project", "list", *argv], env)]


@pytest.fixture
def shop(root, configure):
    """Sessions: `big` $20 in 1 Request, `five` $5 in 3, `near` $4.996 in 1, `small` $1 in 1, all
    in this Period; `five` and `small` are in Project `lib`, the others in `app`."""
    def write(sid, project, *outputs):
        root.write_transcript(f"-w-{project}", sid, [
            req(f"{sid}-{i}", f"2026-10-29T1{i}:00:00Z", output=n) for i, n in enumerate(outputs)],
            cwd=f"/w/{project}")

    write("big", "app", 1_000_000)
    write("near", "app", 249_800)
    write("five", "lib", 100_000, 100_000, 50_000)
    write("small", "lib", 50_000)
    return configure(root)


@pytest.mark.parametrize("flags,expected", [
    (["--min-cost", "5"], ["big", "five"]),
    (["--max-cost", "5"], ["five", "near", "small"]),
    (["--min-cost", "4.996", "--max-cost", "5.00"], ["five", "near"]),
    (["--min-cost=5", "--max-requests", "1"], ["big"]),
    (["--min-requests", "3"], ["five"]),
    (["--max-share", "16.2"], ["five", "near", "small"]),
    (["--min-share", "60", "--max-share", "70"], ["big"]),
])
def test_session_list_keeps_the_rows_in_range_limits_included(shop, flags, expected):
    assert ids(flags, shop) == expected


@pytest.mark.parametrize("flags,expected", [
    (["--min-sessions", "2"], ["app", "lib"]),
    (["--min-cost", "6.01"], ["app"]),
    (["--max-requests", "3"], ["app"]),
    (["--max-sessions", "1"], []),
    (["--min-share", "50"], ["app"]),
])
def test_project_list_filters_its_columns(shop, flags, expected):
    assert names(flags, shop) == expected


def test_a_share_equal_to_the_limit_passes(root, configure):
    for sid, output in (("most", 930_000), ("seven", 70_000)):
        root.write_transcript("-w-app", sid, [req(sid, "2026-10-29T10:00:00Z", output=output)])
    env = configure(root)
    assert ids(["--max-share", "7"], env) == ["seven"]
    assert ids(["--min-share", "93"], env) == ["most"]


def test_filters_apply_before_sort_and_top_and_leave_share_alone(shop):
    all_shares = {r["id"]: r["share"] for r in rows(["session", "list"], shop)}
    code, out, err = run(["session", "list", "--max-cost", "5", "--sort", "cost:asc", "--top", "2", "--json"], shop)
    assert code == 0
    assert [(r["id"], r["share"]) for r in json.loads(out)] == [(i, all_shares[i]) for i in ("small", "near")]
    assert ("claude-cost: showing 2 of 3 Sessions that pass the value filters; "
            "use --top N for more or --all for every one") in err.splitlines()


@pytest.mark.parametrize("noun", ["session", "project"])
def test_without_filters_the_echo_says_none(shop, noun):
    code, _, err = run([noun, "list"], shop)
    assert code == 0 and "Value filters: none" in err.splitlines()


@pytest.mark.parametrize("flags,line", [
    (["--min-cost", "5"], "Value filters: cost min $5.00"),
    (["--min-cost", "0.004", "--max-cost", "7.5"], "Value filters: cost min $0.004 max $7.50"),
    (["--max-share", "5", "--min-requests", "03", "--min-share", "0.25"],
     "Value filters: requests min 3, share min 0.25% max 5%"),
])
def test_the_echo_gives_each_limit_with_its_unit_unrounded(shop, flags, line):
    _, _, err = run(["session", "list", *flags], shop)
    assert line in err.splitlines()


@pytest.mark.parametrize("noun,plural", [("session", "Sessions"), ("project", "Projects")])
def test_no_row_passing_exits_0_and_says_so(shop, noun, plural):
    total = 4 if noun == "session" else 2
    code, out, err = run([noun, "list", "--min-cost", "100", "--json"], shop)
    assert (code, json.loads(out)) == (0, [])
    assert (f"claude-cost: none of the {total} {plural} in 2026-10-24 to 2026-10-30 "
            "passes the value filters") in err.splitlines()
    assert "with Requests" not in err


def test_a_period_with_nothing_in_it_keeps_its_own_message(shop):
    code, _, err = run(["session", "list", "--since", "2026-10-30", "--min-cost", "1"], shop)
    assert code == 0
    assert "claude-cost: no Sessions with Requests in 2026-10-30 to 2026-10-30" in err
    assert "value filters\n" not in err and "none of the" not in err


@pytest.mark.parametrize("flags,expected", [
    (["--project", "lib"], ["five"]),
    (["--since", "2026-10-29T11:00"], ["five"]),
    (["--started-since", "2026-10-29T11:00"], []),
    (["--root", "claude"], ["big", "five", "near"]),
])
def test_filters_combine_with_the_period_session_filters_and_root(shop, flags, expected):
    assert ids(["--min-cost", "2", *flags], shop) == expected


FIELDS = {"session": ("cost", "requests", "share"), "project": ("sessions", "cost", "requests", "share")}
EVERY = [(noun, f"--{bound}-{field}") for noun, fields in FIELDS.items()
         for field in fields for bound in ("min", "max")]
FORMS = {"cost": "a dollar amount as a plain number, such as 5 or 0.50",
         "requests": "a whole number, such as 9",
         "sessions": "a whole number, such as 9",
         "share": "a percentage as a plain number, such as 5 for 5%"}


@pytest.mark.parametrize("noun,flag", EVERY)
def test_every_field_has_both_flags(shop, noun, flag):
    code, _, err = run([noun, "list", flag, "1"], shop)
    assert code == 0, err


def refused(argv, env):
    """Exit 2 before the store is read: a configured but never-ingested store stays absent."""
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err)
    assert (code, out.getvalue()) == (2, ""), err.getvalue()
    assert not (cli.load_config(env).store_path).exists()
    return err.getvalue()


@pytest.mark.parametrize("value", ["5%", "$5", "-5", "-5%", "-1.5k", "-.5", "-inf", "-%", "nan", "inf",
                                   "1e3", "1_000", "+5", " 5", "5k", ""])
@pytest.mark.parametrize("noun,flag", EVERY)
def test_a_bad_value_exits_2_with_the_accepted_form(shop, noun, flag, value):
    wanted = f"claude-cost: {flag} takes {FORMS[flag.split('-', 3)[3]]}; got {value!r}\n"
    assert refused([noun, "list", flag, value], shop) == wanted
    assert refused([noun, "list", f"{flag}={value}"], shop) == wanted


@pytest.mark.parametrize("flag", ["--min-requests", "--max-sessions"])
def test_a_count_is_a_whole_number(shop, flag):
    assert "takes a whole number, such as 9; got '1.5'" in refused(["project", "list", flag, "1.5"], shop)


def test_a_minimum_above_the_maximum_exits_2(shop):
    assert refused(["session", "list", "--min-requests", "10", "--max-requests", "9"], shop) == (
        "claude-cost: --min-requests 10 is above --max-requests 9, so no row can pass; "
        "lower the minimum or raise the maximum\n")


def test_a_flag_without_a_value_is_reported_as_missing_one(shop, capsys):
    with pytest.raises(SystemExit) as e:
        run(["session", "list", "--min-cost", "--json"], shop)
    assert e.value.code == 2 and "argument --min-cost: expected one argument" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--min-tokens", "--max-started", "--min-last-activity", "--max-sessions"])
def test_a_field_the_command_lacks_exits_2_and_lists_its_fields(shop, flag):
    assert refused(["session", "list", flag, "5"], shop) == (
        f"claude-cost: unknown flag {flag}; `claude-cost session list` filters on cost, requests, share "
        "(--min-FIELD and --max-FIELD)\n")


def test_a_shortened_value_flag_gets_the_suggestion(shop):
    assert refused(["session", "list", "--min-req", "5"], shop) == (
        "claude-cost: unknown flag --min-req; flags are not shortened: use --min-requests\n")


@pytest.mark.parametrize("argv", [
    ["session", "show", "big"], ["project", "show", "app"], ["startup", "show", "x"],
    ["extensions", "show", "x"], ["drains", "show", "cold-resume"], ["spotlight", "show", "x"],
    ["prices", "list"], ["today"], ["week"], ["compact"],
])
def test_other_commands_reject_value_filters(shop, argv, capsys):
    with pytest.raises(SystemExit) as e:
        run([*argv, "--min-cost", "5"], shop)
    assert e.value.code == 2 and "unrecognized arguments: --min-cost 5" in capsys.readouterr().err


@pytest.mark.parametrize("noun,counts", [("session", "requests: 9"), ("project", "sessions, requests: 9")])
def test_help_has_the_compact_block_and_an_example(noun, counts, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        cli.main([noun, "list", "--help"])
    text = capsys.readouterr().out
    usage = " ".join(text.split("\n\n")[0].split())
    assert "[--min-FIELD N] [--max-FIELD N]" in usage and "include-unknown" not in text
    assert ("value filters:\n"
            "  --min-FIELD N, --max-FIELD N\n"
            "      only rows from N up, or up to N, N included; a row must pass every filter\n") in text
    for line in (counts, "cost: dollars, 5 or 0.50", "share: a percentage, 5 for 5% (--json prints 0.05)"):
        assert f"\n      {line}\n" in text
    assert "--min-cost" not in text.split("\nExamples:\n")[0]
    assert "--min-" in text.split("\nExamples:\n")[1]
