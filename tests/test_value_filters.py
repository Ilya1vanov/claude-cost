"""Value filters: `--min-FIELD` and `--max-FIELD` on the numeric columns of `list` (#294).
NOW is 2026-10-30; 1M output tokens = $20, so 250k = $5."""
import io
import json
from decimal import Decimal

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import DataRoot, ingested_main, prompt_snapshot_line, req, skill_listing_line
from test_findings import _cold_session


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


@pytest.fixture
def dimes(root, configure):
    """$1.00 in all: `three` is 3 Requests of $0.10, whose float sum is above 0.30, and `rest` $0.70."""
    for sid, outputs in (("three", (5_000, 5_000, 5_000)), ("rest", (35_000,))):
        root.write_transcript("-w-app", sid, [
            req(f"{sid}-{i}", f"2026-10-29T1{i}:00:00Z", output=n) for i, n in enumerate(outputs)])
    return configure(root)


@pytest.mark.parametrize("flags", [["--max-cost", "0.30"], ["--min-cost", "0.30", "--max-cost", "0.30"],
                                   ["--max-share", "30"], ["--min-share", "30", "--max-share", "30"]])
def test_a_summed_figure_equal_to_a_typed_limit_passes(dimes, flags):
    assert ids(flags, dimes) == ["three"]


def test_a_sum_just_below_a_typed_minimum_passes(root, configure):
    """$0.70 + $0.10 is below 0.80 as floats."""
    root.write_transcript("-w-app", "s", [req("a", "2026-10-29T10:00:00Z", output=35_000),
                                          req("b", "2026-10-29T11:00:00Z", output=5_000)])
    assert ids(["--min-cost", "0.80"], configure(root)) == ["s"]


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
])
def test_filters_combine_with_the_period_and_session_filters(shop, flags, expected):
    assert ids(["--min-cost", "2", *flags], shop) == expected


def test_filters_combine_with_root(shop, root, configure, tmp_path):
    other = DataRoot(tmp_path / "work")
    other.write_transcript("-w-lab", "far", [req("far-0", "2026-10-29T10:00:00Z", output=150_000)], cwd="/w/lab")
    other.write_transcript("-w-lab", "tiny", [req("tiny-0", "2026-10-29T10:00:00Z", output=1_000)], cwd="/w/lab")
    env = configure(root, other)
    assert ids(["--min-cost", "2"], env) == ["big", "five", "near", "far"]
    assert ids(["--min-cost", "2", "--root", "work"], env) == ["far"]
    assert ids(["--min-cost", "2", "--root", "claude"], env) == ["big", "five", "near"]


FIELDS = {"session": ("cost", "requests", "share", "main-peak-context"), "project": ("sessions", "cost", "requests", "share"),
          "extensions": ("cost", "requests", "share", "invocations", "avg-per-invocation"),
          "drains": ("attributed", "avoidable", "requests", "sessions"),
          "spotlight": ("total", "sessions", "includes"),
          "startup": ("tokens", "cost", "main-cost", "subagent-cost", "sessions-loaded", "sessions-used", "uses",
                      "items")}
NEEDS = {"items": ["--by", "plugin"]}  # what a field's flags need beside them
TOKENS_FORM = "a whole number, or a number with k or M, such as 1500, 1.5k or 1M"
MONEY_FORM = "a dollar amount as a plain number, such as 5 or 0.50"
EVERY = [(noun, f"--{bound}-{field}") for noun, fields in FIELDS.items()
         for field in fields for bound in ("min", "max")]
FORMS = {"cost": MONEY_FORM, "avg-per-invocation": MONEY_FORM, "attributed": MONEY_FORM, "avoidable": MONEY_FORM,
         "total": MONEY_FORM, "invocations": "a whole number, such as 9", "includes": "a whole number, such as 9",
         "requests": "a whole number, such as 9",
         "sessions": "a whole number, such as 9",
         "share": "a percentage as a plain number, such as 5 for 5%",
         "tokens": TOKENS_FORM, "main-peak-context": TOKENS_FORM, "main-cost": MONEY_FORM, "subagent-cost": MONEY_FORM,
         "sessions-loaded": "a whole number, such as 9", "sessions-used": "a whole number, such as 9",
         "uses": "a whole number, such as 9", "items": "a whole number, such as 9"}


@pytest.mark.parametrize("noun,flag", EVERY)
def test_every_field_has_both_flags(shop, noun, flag):
    code, _, err = run([noun, "list", flag, "1", *NEEDS.get(flag.split("-", 3)[3], [])], shop)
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
    field = flag.split("-", 3)[3]
    if field in ("tokens", "main-peak-context") and value == "5k":
        return  # a token count takes `k`
    wanted = f"claude-cost: {flag} takes {FORMS[field]}; got {value!r}\n"
    beside = NEEDS.get(field, [])
    assert refused([noun, "list", flag, value, *beside], shop) == wanted
    assert refused([noun, "list", f"{flag}={value}", *beside], shop) == wanted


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


@pytest.mark.parametrize("flag,value", [("--min-cost", "--5"), ("--max-share", "--5%"),
                                        ("--min-requests", "--.5"), ("--max-cost", "--$5"),
                                        ("--min-main-peak-context", "---5")])
def test_a_value_with_two_dashes_gets_the_accepted_form(shop, flag, value):
    field = flag.split("-", 3)[3]
    assert refused(["session", "list", flag, value], shop) == (
        f"claude-cost: {flag} takes {FORMS[field]}; got {value!r}\n")


@pytest.mark.parametrize("flag", ["--min-tokens", "--max-started", "--min-last-activity", "--max-sessions"])
def test_a_field_the_command_lacks_exits_2_and_lists_its_fields(shop, flag):
    assert refused(["session", "list", flag, "5"], shop) == (
        f"claude-cost: unknown flag {flag}; `claude-cost session list` filters on cost, requests, share, "
        "main-peak-context (--min-FIELD and --max-FIELD)\n")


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


HELP = {"session": ("requests: 9", "cost: dollars, 5 or 0.50", "share: a percentage, 5 for 5% (--json prints 0.05)",
                    "main-peak-context: 1500, 1.5k or 1M"),
        "project": ("sessions, requests: 9", "cost: dollars, 5 or 0.50",
                    "share: a percentage, 5 for 5% (--json prints 0.05)"),
        "extensions": ("cost, avg-per-invocation: dollars, 5 or 0.50", "requests, invocations: 9",
                       "share: a percentage, 5 for 5% (--json prints 0.05)"),
        "drains": ("attributed, avoidable: dollars, 5 or 0.50", "requests, sessions: 9"),
        "spotlight": ("total: dollars, 5 or 0.50", "sessions, includes: 9"),
        "startup": ("tokens: 1500, 1.5k or 1M", "cost, main-cost, subagent-cost: dollars, 5 or 0.50",
                    "sessions-loaded, sessions-used, uses: 9 (never used: --max-sessions-used 0)",
                    "items: 9, only with --by plugin")}


@pytest.mark.parametrize("noun", HELP)
def test_help_has_the_compact_block_and_an_example(noun, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        cli.main([noun, "list", "--help"])
    text = capsys.readouterr().out
    usage = " ".join(text.split("\n\n")[0].split())
    assert "[--min-FIELD N] [--max-FIELD N]" in usage
    assert ("include-unknown" in text) == (noun in ("session", "extensions", "drains", "startup"))
    assert ("value filters:\n"
            "  --min-FIELD N, --max-FIELD N\n"
            "      only rows from N up, or up to N, N included; a row must pass every filter\n") in text
    for line in HELP[noun]:
        assert f"\n      {line}\n" in text
    assert f"--min-{FIELDS[noun][0]}" not in text.split("\nExamples:\n")[0]
    examples = text.split("\nExamples:\n")[1]
    assert ("--min-" in examples or "--max-" in examples) and len(examples.strip().splitlines()) <= 4


@pytest.fixture
def tools(root, configure):
    """Extensions: skill `big` $80 in 1 invocation, agent `Explore` $10 in 1, and skill `idle` $20
    with no invocation, so no average."""
    root.write_transcript("-w-app", "s1", [
        req("m1", "2026-10-29T10:00:00Z", output=4_000_000, skills=("big",), attribution_skill="big"),
        req("m2", "2026-10-29T11:00:00Z", output=1_000_000, attribution_skill="idle")])
    root.write_subagent_transcript("-w-app", "s1", "a1", [req("m3", "2026-10-29T12:00:00Z", output=500_000)],
                                   meta={"agentType": "Explore"})
    return configure(root)


@pytest.fixture
def findings_env(root, configure):
    """`cold-resume` has $1.04 avoidable; the Subagent findings of a forked Subagent have no figure."""
    _cold_session(root)
    root.write_subagent_transcript("p", "s1", "fork1", [req("f-a", "2026-10-30T10:04:00Z", input=60_000)],
                                   meta={"agentType": "fork", "isFork": True})
    return configure(root)


def listed(noun, argv, env, key):
    return [r[key] for r in rows([noun, "list", *argv], env)]


def test_extensions_list_filters_its_columns(tools):
    assert listed("extensions", ["--min-cost", "20"], tools, "name") == ["big", "idle"]
    assert listed("extensions", ["--max-invocations", "0"], tools, "name") == ["idle"]
    assert listed("extensions", ["--max-avg-per-invocation", "10"], tools, "name") == ["Explore"]
    assert listed("extensions", ["--min-share", "50", "--kind", "skill"], tools, "name") == ["big"]


def test_drains_list_filters_its_columns_and_keeps_its_note(findings_env):
    assert listed("drains", ["--min-attributed", "1", "--max-sessions", "1"], findings_env, "id") == ["cold-resume"]
    _, _, err = run(["drains", "list", "--max-requests", "0"], findings_env)
    assert "Value filters: requests max 0" in err.splitlines()


def test_spotlight_list_filters_its_columns(shop):
    for name, session in (("Large", "big"), ("Small", "small")):
        assert run(["spotlight", "create", name, "--session", session], shop)[0] == 0
    assert listed("spotlight", ["--min-total", "5"], shop, "name") == ["Large"]
    assert listed("spotlight", ["--max-sessions", "1", "--max-includes", "0", "--sort", "total:asc"],
                  shop, "name") == ["Small", "Large"]
    _, _, err = run(["spotlight", "list", "--min-total", "100"], shop)
    assert "claude-cost: none of the 2 Spotlights in all time passes the value filters" in err.splitlines()


@pytest.mark.parametrize("noun,plural", [("extensions", "Extensions"), ("drains", "Drains and Opportunities")])
def test_each_noun_has_its_own_none_passes_message(findings_env, tools, noun, plural):
    env = tools if noun == "extensions" else findings_env
    total = len(rows([noun, "list"], env))
    code, out, err = run([noun, "list", "--min-requests", "1000", "--json"], env)
    assert (code, json.loads(out)) == (0, [])
    assert any(line.startswith(f"claude-cost: none of the {total} {plural} in ") and
               line.endswith(" passes the value filters") for line in err.splitlines()), err


@pytest.mark.parametrize("argv", [["--min-total", "1"], ["--max-includes", "0"], ["--min-sessions", ""]])
def test_dismissed_keys_take_no_value_filters(shop, argv):
    assert refused(["spotlight", "list", "--dismissed", *argv], shop) == (
        f"claude-cost: --dismissed lists Dismissed keys, which {argv[0]} does not apply to; drop {argv[0]}\n")


def test_locked_has_no_flags(shop):
    assert "unknown flag --min-locked" in refused(["spotlight", "list", "--min-locked", "1"], shop)


def lines(argv, env):
    code, _, err = run(argv, env)
    assert code == 0, err
    return err.splitlines()


AVG_NOTE = ("Not shown: 1 row with unknown avg/invocation "
            "(add --include-unknown-avg-per-invocation to include it)")


@pytest.mark.parametrize("flags,expected", [
    (["--min-avg-per-invocation", "0"], ["big", "Explore"]),
    (["--max-avg-per-invocation", "100"], ["big", "Explore"]),
])
def test_an_unknown_value_passes_neither_limit_and_is_counted(tools, flags, expected):
    assert listed("extensions", flags, tools, "name") == expected
    assert AVG_NOTE in lines(["extensions", "list", *flags], tools)
    assert AVG_NOTE in lines(["extensions", "list", *flags, "--top", "1", "--json"], tools)


def test_include_unknown_lets_the_row_pass_that_field_only(tools):
    flags = ["--max-avg-per-invocation", "10", "--include-unknown-avg-per-invocation"]
    assert listed("extensions", flags, tools, "name") == ["idle", "Explore"]
    err = lines(["extensions", "list", *flags], tools)
    assert "Value filters: avg_per_invocation max $10.00 (unknown included)" in err
    assert not any(line.startswith("Not shown:") for line in err)
    assert listed("extensions", [*flags, "--min-cost", "15"], tools, "name") == ["idle"]
    assert listed("extensions", [*flags, "--min-cost", "50"], tools, "name") == []


def test_a_row_that_also_fails_a_known_value_is_not_counted(tools):
    err = lines(["extensions", "list", "--min-avg-per-invocation", "1", "--min-cost", "50"], tools)
    assert not any(line.startswith("Not shown:") for line in err)


def test_the_unknown_count_and_the_none_passes_message_both_print(tools):
    err = lines(["extensions", "list", "--min-avg-per-invocation", "1000"], tools)
    assert AVG_NOTE in err
    assert any(line.startswith("claude-cost: none of the 3 Extensions in ") for line in err)


UNKNOWN = [("extensions", "avg-per-invocation"), ("drains", "avoidable"), ("startup", "uses"),
           ("startup", "sessions-used"), ("session", "main-peak-context")]


@pytest.mark.parametrize("noun,field", UNKNOWN)
@pytest.mark.parametrize("elsewhere", [False, True])
def test_include_unknown_without_a_limit_on_its_field_exits_2(shop, noun, field, elsewhere):
    others = [f"--min-{FIELDS[noun][0]}", "1"] if elsewhere else []
    assert refused([noun, "list", f"--include-unknown-{field}", *others], shop) == (
        f"claude-cost: --include-unknown-{field} needs --min-{field} or --max-{field}; add one or drop it\n")


@pytest.mark.parametrize("noun,field", [(noun, field) for noun, fields in FIELDS.items() for field in fields
                                        if (noun, field) not in UNKNOWN])
def test_a_field_that_is_always_known_has_no_include_flag(shop, noun, field):
    assert f"claude-cost: unknown flag --include-unknown-{field}; " in refused(
        [noun, "list", f"--include-unknown-{field}"], shop)


def test_a_shortened_include_unknown_flag_gets_the_suggestion(shop):
    assert refused(["drains", "list", "--include-unknown-av"], shop) == (
        "claude-cost: unknown flag --include-unknown-av; flags are not shortened: use --include-unknown-avoidable\n")


def test_avoidable_is_compared_by_its_lower_bound_and_the_echo_says_so(findings_env):
    everything = rows(["drains", "list"], findings_env)
    unknown = [r["id"] for r in everything if r["avoidable_low"] is None]
    assert len(unknown) > 1
    note = (f"Not shown: {len(unknown)} rows with unknown avoidable "
            "(add --include-unknown-avoidable to include them)")
    for flags in (["--min-avoidable", "1"], ["--max-avoidable", "1000"]):
        assert not set(unknown) & set(listed("drains", flags, findings_env, "id"))
        assert note in lines(["drains", "list", *flags], findings_env)
    assert "Value filters: avoidable min $1.00 (lower bound)" in lines(
        ["drains", "list", "--min-avoidable", "1"], findings_env)
    included = ["--min-avoidable", "1", "--include-unknown-avoidable"]
    assert set(listed("drains", included, findings_env, "id")) == {"cold-resume", *unknown}
    assert "Value filters: avoidable min $1.00 (lower bound) (unknown included)" in lines(
        ["drains", "list", *included], findings_env)


@pytest.mark.parametrize("noun,field", UNKNOWN)
def test_help_and_usage_show_include_unknown(noun, field, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        cli.main([noun, "list", "--help"])
    text = capsys.readouterr().out
    assert "[--include-unknown-FIELD]" in " ".join(text.split("\n\n")[0].split())
    limited = "uses or sessions-used" if noun == "startup" else field
    assert f"\n  --include-unknown-FIELD\n      with a limit on {limited}: keep rows where it is unknown\n" in text
    assert ("      avoidable: its lower bound is compared, $0 for some rows,\n"
            "        so any minimum above 0 leaves them out\n" in text) == (noun == "drains")


LOADED = "2026-10-29T09:00:00Z"


@pytest.fixture
def startup_env(root, configure):
    """Startup items of one Session: skill `p:called`, invoked once; skill `p:ran`, that the Session
    ran under without invoking it (0 uses, 1 Session); skill `q:idle`, never used; and the system
    prompt, whose use cannot be seen and which is in no Plugin."""
    listing = skill_listing_line(LOADED, {n: "d" * 900 for n in ("p:called", "p:ran", "q:idle")})
    root.write_transcript("p", "s1", [
        req("m1", "2026-10-29T10:00:00Z", write_5m=30_000, tool_calls=(("Skill", {"skill": "p:called"}),)),
        req("m2", "2026-10-29T10:30:00Z", output=1, attribution_skill="p:ran")],
        extra_lines=[prompt_snapshot_line(LOADED, system=("s" * 2_000,)), listing])
    return configure(root)


def startup(argv, env):
    code, out, err = run(["startup", "list", "--json", *argv], env)
    assert code == 0, err
    return json.loads(out), err.splitlines()


def items(argv, env):
    return sorted(r["name"] for r in startup(argv, env)[0]["items"])


def plugins(argv, env):
    doc, err = startup(["--by", "plugin", *argv], env)
    return sorted(r["plugin"] for r in doc["plugins"]), err


def test_never_used_is_no_session_not_no_use(startup_env):
    assert items(["--max-uses", "0"], startup_env) == ["p:ran", "q:idle"]
    assert items(["--max-sessions-used", "0"], startup_env) == ["q:idle"]
    assert items(["--min-sessions-loaded", "1", "--min-uses", "1"], startup_env) == ["p:called"]


def test_startup_counts_the_passing_rows_and_keeps_its_totals(startup_env):
    everything, _ = startup([], startup_env)
    doc, err = startup(["--max-uses", "9", "--top", "2"], startup_env)
    assert (doc["items_total"], len(doc["items"])) == (3, 2)
    assert doc["totals"] == everything["totals"]
    assert ("claude-cost: showing 2 of 3 startup items that pass the value filters; "
            "use --top N for more or --all for every one") in err


def test_startup_gives_the_unaccounted_tokens_when_no_row_passes(startup_env):
    code, out, err = run(["startup", "list", "--min-tokens", "1M"], startup_env)
    assert (code, out) == (0, "")
    assert ("claude-cost: none of the 4 startup items in 2026-10-24 to 2026-10-30 "
            "passes the value filters") in err.splitlines()
    assert err.splitlines()[-1].startswith("claude-cost: unaccounted tokens ")


@pytest.mark.parametrize("typed,plain", [("0.3k", "300"), (".0003M", "300"), ("1M", "1000000"),
                                         ("1.5k", "1500"), ("0300", "300")])
def test_a_token_limit_takes_k_and_m(startup_env, typed, plain):
    doc, err = startup(["--min-tokens", typed], startup_env)
    assert f"Value filters: tokens min {plain}" in err
    assert doc["value_filters"] == [{"key": "tokens", "min": int(plain), "max": None, "include_unknown": False}]
    assert doc["items"] == startup(["--min-tokens", plain], startup_env)[0]["items"]


def test_a_token_limit_is_included(startup_env):
    tokens = {r["name"]: r["est_tokens"] for r in startup([], startup_env)[0]["items"]}
    size = str(tokens["q:idle"])
    assert "q:idle" in items(["--min-tokens", size, "--max-tokens", size], startup_env)


@pytest.mark.parametrize("value", ["1.5", "1K", "1m", "1.5 k", "k", "-1.5k", "1kk"])
def test_other_token_forms_exit_2(startup_env, value):
    assert refused(["startup", "list", "--max-tokens", value], startup_env) == (
        f"claude-cost: --max-tokens takes {TOKENS_FORM}; got {value!r}\n")


BOTH_UNKNOWN = ("Not shown: 1 row with unknown uses and sessions used "
                "(add both --include-unknown-uses and --include-unknown-sessions-used)")


def test_an_item_unknown_in_both_use_fields_is_counted_once(startup_env):
    limits = ["--max-uses", "9", "--max-sessions-used", "9"]
    assert BOTH_UNKNOWN in startup(limits, startup_env)[1]
    one = [*limits, "--include-unknown-uses"]
    doc, err = startup(one, startup_env)
    assert ("Not shown: 1 row with unknown sessions used "
            "(add --include-unknown-sessions-used to include it)") in err
    assert "system prompt" not in [r["name"] for r in doc["items"]]
    both = [*one, "--include-unknown-sessions-used"]
    assert "system prompt" in items(both, startup_env)
    doc, err = startup(both, startup_env)
    assert not any(line.startswith("Not shown:") for line in err)
    assert "Value filters: sessions_used max 9 (unknown included), uses max 9 (unknown included)" in err
    assert doc["value_filters"] == [
        {"key": "sessions_used", "min": None, "max": 9, "include_unknown": True},
        {"key": "uses", "min": None, "max": 9, "include_unknown": True}]


@pytest.mark.parametrize("by", [[], ["--by", "plugin"]])
def test_startup_json_without_value_filters_has_an_empty_list(startup_env, by):
    doc, err = startup(by, startup_env)
    assert doc["value_filters"] == [] and "Value filters: none" in err


@pytest.mark.parametrize("flags", [["--min-items", "1"], ["--max-items=1"], ["--min-items", "1", "--max-uses", "1"]])
def test_items_needs_by_plugin(startup_env, flags):
    flag = flags[0].split("=")[0]
    assert refused(["startup", "list", *flags], startup_env) == (
        f"claude-cost: {flag} needs --by plugin, which has one row per Plugin; add it or drop {flag}\n")


def test_by_plugin_compares_the_plugins_own_row(startup_env):
    assert plugins(["--min-items", "2"], startup_env)[0] == ["p"]
    assert plugins(["--min-uses", "1"], startup_env)[0] == ["p"]
    assert plugins(["--max-sessions-used", "0"], startup_env)[0] == ["q"]
    doc, err = startup(["--by", "plugin", "--max-items", "1", "--max-uses", "0"], startup_env)
    assert (doc["plugins_total"], [r["plugin"] for r in doc["plugins"]]) == (1, ["q"])
    assert doc["totals"] == startup(["--by", "plugin"], startup_env)[0]["totals"]


def test_by_plugin_counts_the_passing_rows(startup_env):
    doc, err = startup(["--by", "plugin", "--min-items", "1", "--top", "1"], startup_env)
    assert doc["plugins_total"] == 2
    assert ("claude-cost: showing 1 of 2 Plugins that pass the value filters; "
            "use --top N for more or --all for every one") in err


EVERY_NONE = "claude-cost: every row is (none); --include-none prints it"
ONLY_NONE = "claude-cost: only the (none) row passes the value filters; --include-none prints it"


@pytest.mark.parametrize("include", [[], ["--include-none"]])
def test_a_none_row_that_fails_the_filters_is_not_mentioned(startup_env, include):
    rows, err = plugins(["--min-items", "2", *include], startup_env)
    assert rows == ["p"]
    assert not any("(none)" in line for line in err)


def test_a_none_row_that_alone_passes_is_still_left_out(startup_env):
    flags = ["--max-uses", "9", "--include-unknown-uses", "--min-tokens", "700"]
    rows, err = plugins(flags, startup_env)
    assert rows == []
    assert ONLY_NONE in err and any(line.startswith("Not shown: (none) ") for line in err)
    assert EVERY_NONE not in err and not any("none of the" in line for line in err)
    rows, err = plugins([*flags, "--include-none"], startup_env)
    assert rows == ["(none)"] and ONLY_NONE not in err
    # with no Plugin at all, the filters are not why
    rows, err = plugins(["--kind", "system", "--min-items", "1"], startup_env)
    assert rows == [] and EVERY_NONE in err and ONLY_NONE not in err


def test_no_plugin_passing_counts_the_plugins(startup_env):
    rows, err = plugins(["--min-uses", "100"], startup_env)
    assert rows == []
    assert ("claude-cost: none of the 2 Plugins in 2026-10-24 to 2026-10-30 passes the value filters") in err


def test_an_unknown_none_row_is_not_counted_while_it_is_left_out(startup_env):
    assert not any(line.startswith("Not shown: 1 row") for line in plugins(["--max-uses", "9"], startup_env)[1])
    assert any(line.startswith("Not shown: 1 row with unknown uses ")
               for line in plugins(["--max-uses", "9", "--include-none"], startup_env)[1])


JSON_KEY = {("startup", "tokens"): "est_tokens", ("startup", "cost"): "est_cost",
            ("startup", "main-cost"): "est_main_cost", ("startup", "subagent-cost"): "est_subagent_cost",
            ("drains", "avoidable"): "avoidable_low"}


@pytest.mark.parametrize("noun,field", [(noun, field) for noun, fields in FIELDS.items() for field in fields])
def test_a_row_at_exactly_both_limits_is_listed(noun, field, request):
    env = request.getfixturevalue({"extensions": "tools", "drains": "findings_env",
                                   "startup": "startup_env"}.get(noun, "shop"))
    if noun == "spotlight":
        assert run(["spotlight", "create", "Large", "--session", "big"], env)[0] == 0
    beside = NEEDS.get(field, [])
    listing = {"startup": "plugins" if beside else "items"}.get(noun)

    def listed_rows(flags):
        doc = rows([noun, "list", *beside, *flags], env)
        return doc[listing] if listing else doc

    key = JSON_KEY.get((noun, field), field.replace("-", "_"))
    row = next(r for r in listed_rows([]) if r[key] is not None)
    limit = Decimal(repr(row[key])) * (100 if field == "share" else 1)
    assert row in listed_rows([f"--min-{field}", f"{limit:f}", f"--max-{field}", f"{limit:f}"])


@pytest.mark.parametrize("by", [[], ["--by", "plugin"]])
def test_a_field_startup_lacks_says_what_items_needs(startup_env, by):
    assert refused(["startup", "list", *by, "--min-foo", "1"], startup_env) == (
        "claude-cost: unknown flag --min-foo; `claude-cost startup list` filters on tokens, cost, main-cost, "
        "subagent-cost, sessions-loaded, sessions-used, uses, items (--min-FIELD and --max-FIELD); "
        "items needs --by plugin\n")


@pytest.mark.parametrize("argv, command", [(["--json", "startup", "list"], "startup list"),
                                           (["session", "big", "list"], "session list")])
def test_an_unlisted_field_names_the_real_command_whatever_precedes_it(shop, argv, command):
    assert f"claude-cost: unknown flag --min-foo; `claude-cost {command}` filters on " in refused(
        [*argv, "--min-foo", "1"], shop)


@pytest.mark.parametrize("command, flag, said", [
    ("session list", "--include-unknown-cost", "takes --include-unknown-main-peak-context"),
    ("startup list", "--include-unknown-foo", "takes --include-unknown-uses, --include-unknown-sessions-used"),
    ("project list", "--include-unknown-cost", "has no field that can be unknown")])
def test_include_unknown_for_a_field_that_cannot_be_unknown_says_which_can(shop, command, flag, said):
    assert refused([*command.split(), flag, "--min-cost", "1"], shop) == (
        f"claude-cost: unknown flag {flag}; `claude-cost {command}` {said}\n")
