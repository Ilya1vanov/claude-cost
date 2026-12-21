"""Seams: `prices list` and `prices show <model>` through `cli.main` (#224)."""
import io
import json
from pathlib import Path

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main, req

LAST_INGEST = "Last ingest: 2026-10-30 12:00"


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), "".join(l + "\n" for l in err.getvalue().splitlines() if not l.startswith("warning:"))


@pytest.fixture
def penv(root, configure):
    root.write_transcript("p", "s", [req("m1", "2026-10-25T10:00:00Z", output=1000),
                                     req("m2", "2026-10-25T10:01:00Z", model="claude-mystery-9", output=5)])
    env = configure(root)
    cfg = Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml"
    cfg.write_text(cfg.read_text() + '\n[prices."claude-opus-5-5"]\ninput = 1\noutput = 3\n')
    return env


def test_list_is_a_table_with_the_web_search_and_unpriced_lines_and_echoes_model_and_sort(penv):
    code, out, err = run(["prices", "list"], penv)
    lines = out.splitlines()
    assert code == 0
    assert "$ per million tokens" in lines[0]
    assert lines[1].split() == ["model", "from", "input", "output", "write5m", "write1h", "read", "note"]
    assert any(l.startswith("claude-opus-5-5") and "(config)" in l for l in lines)
    assert any(l.startswith("web search: $") for l in lines)
    assert lines[-1] == "Unpriced models found: claude-mystery-9"
    assert err.splitlines() == ["Sort: model asc", "Model: all", LAST_INGEST]


def test_list_sorts_by_a_column_numbers_high_to_low_and_rejects_an_unknown_key(penv):
    code, out, err = run(["prices", "list", "--sort", "output"], penv)
    rows = [l.split()[0] for l in out.splitlines()[2:] if l.startswith("claude-")]
    outputs = [r["output"] for r in json.loads(run(["prices", "list", "--sort", "output", "--json"], penv)[1])["prices"]]
    assert code == 0 and "Sort: output desc" in err and outputs == sorted(outputs, reverse=True) and rows
    code, out, err = run(["prices", "list", "--sort", "nope"], penv)
    assert code == 2 and out == "" and "unknown sort key 'nope'; choose from model, from, input" in err


def test_list_json_keeps_the_shape_of_the_bare_command(penv):
    _, bare, _ = run(["prices", "--json"], penv)
    code, out, _ = run(["prices", "list", "--json"], penv)
    assert code == 0 and json.loads(out) == json.loads(bare)


def test_show_prints_every_dated_row_of_one_model(penv):
    code, out, err = run(["prices", "show", "claude-opus-5-5"], penv)
    lines = out.splitlines()
    assert code == 0 and err.splitlines() == ["Model: claude-opus-5-5", LAST_INGEST]
    assert lines[0].split()[0] == "model" and len(lines) >= 2
    assert all(l.startswith("claude-opus-5-5") for l in lines[1:])
    code, out, _ = run(["prices", "show", "claude-opus-5-5", "--json"], penv)
    rows = json.loads(out)["prices"]
    assert code == 0 and rows and {r["model"] for r in rows} == {"claude-opus-5-5"}


def test_show_an_unknown_id_exits_1_and_lists_similar_ids(penv):
    code, out, err = run(["prices", "show", "claude-opus-5-55"], penv)
    assert code == 1 and out == ""
    assert "no item named 'claude-opus-5-55'; similar: " in err and "claude-opus-5-5" in err


def test_show_a_model_seen_but_unpriced_notes_it_on_stderr_and_exits_1(penv):
    code, out, err = run(["prices", "show", "claude-mystery-9"], penv)
    assert code == 1 and out == ""
    assert "claude-mystery-9 appears in your transcripts but has no price" in err


def test_bare_prices_behaves_as_before_with_a_deprecation_note(penv):
    code, out, err = run(["prices"], penv)
    assert code == 0 and out.splitlines()[0] == "Prices in effect ($ per million tokens)"
    assert out.splitlines()[-1] == "Unpriced models found: claude-mystery-9"
    assert "`claude-cost prices` without a subcommand is deprecated; use `claude-cost prices list`" in err
    assert "removed in the next major release" in err
