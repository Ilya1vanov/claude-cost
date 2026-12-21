"""Seams: `--json` on `compact`, `prices`, `config` and `config get` through `main`."""
import io
import json
from pathlib import Path

import pytest

from claude_cost import cli, config
from conftest import NOW
from helpers import ingested_main, compact_line, req


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_compact_json_with_no_compactions_is_valid_json_not_prose(root, configure):
    root.write_transcript("p", "s", [req("m1", "2026-10-25T10:00:00Z", cache_read=30_000)])
    code, out, err = run(["compact", "--json"], configure(root))
    assert code == 0 and "claude-cost update" not in err
    assert json.loads(out) == {"models": [], "global": None, "own_costs": {}}


def test_compact_json_carries_the_learned_threshold(root, configure):
    root.write_transcript("p", "t", [req("t1", "2026-10-25T10:00:00Z", cache_read=150_000)],
                          extra_lines=[compact_line("tc", "2026-10-25T10:03:00Z", 20_000, 8_000, "auto")])
    code, out, _ = run(["compact", "--json"], configure(root))
    data = json.loads(out)
    assert code == 0
    assert data["global"]["model"] is None and data["global"]["sample_size"] == 1
    assert isinstance(data["global"]["threshold"], int) and data["global"]["curve"]


def test_prices_json_lists_prices_marks_overrides_and_names_unpriced_models(root, configure):
    root.write_transcript("p", "s", [req("m1", "2026-10-25T10:00:00Z", output=1000),
                                     req("m2", "2026-10-25T10:01:00Z", model="claude-unknown-9")])
    env = configure(root)
    cfg = Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml"
    cfg.write_text(cfg.read_text() + '\n[prices."claude-opus-5-5"]\ninput = 1\noutput = 3\n')
    code, out, err = run(["prices", "--json"], env)
    data = json.loads(out)
    assert code == 0 and "claude-cost update" not in err
    rows = {r["model"]: r for r in data["prices"]}
    assert set(rows["claude-opus-5-5"]) == {"model", "effective_from", "input", "output", "cache_write_5m",
                                            "cache_write_1h", "cache_read", "tier_note", "source"}
    assert rows["claude-opus-5-5"]["source"] == "config" and rows["claude-opus-5-5"]["input"] == 1
    assert rows["claude-sonnet-5-5"]["source"] == "default"
    assert isinstance(rows["claude-opus-5-5"]["effective_from"], str)
    assert data["unpriced"] == ["claude-unknown-9"]


def test_config_json_lists_every_setting_with_value_default_and_source(env):
    run(["config", "set", "port", "9321"], env)
    code, out, err = run(["config", "--json"], env)
    rows = {r["name"]: r for r in json.loads(out)}
    assert code == 0 and "claude-cost update" not in err
    assert set(rows["port"]) == {"name", "value", "default", "source"}
    assert rows["port"]["value"] == 9321 and rows["port"]["default"] == config.DEFAULT_PORT
    assert rows["port"]["source"] == "config"
    assert rows["timezone"]["source"] == "default" and rows["timezone"]["value"] is None
    assert rows["update_check"]["value"] is True and rows["update_check"]["default"] is True
    assert rows["data_roots"]["value"] == ["~/.claude"] and rows["data_roots"]["default"] == ["~/.claude"]
    assert rows["desktop_session_stores"]["default"] == []
    assert [r["name"] for r in json.loads(out)] == list(config.SETTINGS)


def test_config_get_json_reports_value_and_source(env):
    run(["config", "set", "port", "9321"], env)
    code, out, _ = run(["config", "get", "port", "--json"], env)
    assert code == 0 and json.loads(out) == {"name": "port", "value": 9321, "source": "config"}


@pytest.mark.parametrize("argv", [["config", "--json", "get", "port"], ["config", "get", "--json", "port"],
                                  ["config", "get", "port", "--json"]])
def test_config_get_json_works_in_any_flag_order(env, argv):
    run(["config", "set", "port", "9321"], env)
    code, out, _ = run(argv, env)
    assert code == 0 and json.loads(out) == {"name": "port", "value": 9321, "source": "config"}


def test_config_get_json_gives_a_list_setting_as_a_list(env):
    run(["config", "set", "data_roots", "/x,/y"], env)
    _, out, _ = run(["config", "get", "data_roots", "--json"], env)
    assert json.loads(out)["value"] == ["/x", "/y"]


def test_config_get_json_reports_a_detected_default_through_source(env, monkeypatch):
    monkeypatch.setattr(config, "_is_macos", lambda: True)
    folder = Path(env["HOME"]) / "Library" / "Application Support" / "Claude" / "claude-code-sessions"
    folder.mkdir(parents=True)
    code, out, _ = run(["config", "get", "desktop_session_stores", "--json"], env)
    data = json.loads(out)
    assert code == 0 and data["source"] == "default (detected)" and data["value"] == [str(folder)]


def test_config_get_json_error_stays_plain_text(env):
    code, out, err = run(["config", "get", "nosuch", "--json"], env)
    assert code != 0 and out == "" and err.startswith("claude-cost: ")


def test_text_output_without_json_is_unchanged(root, configure):
    env = configure(root)
    run(["config", "set", "port", "9321"], env)
    assert run(["config", "get", "port"], env)[1] == "9321\n"
    assert "port = 9321  (default: " in run(["config"], env)[1]
    assert run(["prices"], env)[1].startswith("Prices in effect")
    assert run(["compact"], env)[1].startswith("No compactions observed")
