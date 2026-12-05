"""Data roots: unique editable names, the account each is signed in with, and `root list`."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from claude_cost import cli
from claude_cost.config import ConfigError, load_config

from conftest import NOW


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def write_config(env, body: str) -> None:
    (Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml").write_text(body)


def sign_in(claude_json: Path, email: str, org: str | None = None) -> None:
    """Write a .claude.json the way Claude Code does, with extra keys that must be ignored."""
    account = {"emailAddress": email, "accountUuid": "not-read", "billingType": "not-read"}
    if org:
        account["organizationName"] = org
    claude_json.parent.mkdir(parents=True, exist_ok=True)
    claude_json.write_text(json.dumps({"oauthAccount": account, "userID": "not-read"}))


def roots(env):
    return load_config(env).roots


# --- config entries ---------------------------------------------------------------------------

def test_plain_path_strings_and_tables_with_optional_name_both_load(env, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write_config(env, f'data_roots = ["{a}", {{ path = "{b}", name = "work", desktop_session_store = "{tmp_path}/d" }}]\n')
    ra, rb = roots(env)
    assert (ra.path, rb.path, rb.name) == (a, b, "work")
    assert rb.desktop_session_store == tmp_path / "d" and ra.desktop_session_store is None
    assert load_config(env).data_roots == [a, b]


@pytest.mark.parametrize("name", ["", 5])
def test_a_name_must_be_a_non_empty_string(env, tmp_path, name):
    write_config(env, f'data_roots = [{{ path = "{tmp_path}/a", name = {json.dumps(name)} }}]\n')
    with pytest.raises(ConfigError, match="data_roots"):
        load_config(env)


def test_duplicate_names_are_a_config_error_naming_both_entries(env, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write_config(env, f'data_roots = [{{ path = "{a}", name = "x" }}, {{ path = "{b}", name = "x" }}]\n')
    with pytest.raises(ConfigError) as e:
        load_config(env)
    assert "x" in str(e.value) and str(a) in str(e.value) and str(b) in str(e.value)


# --- default names ----------------------------------------------------------------------------

def test_a_missing_name_defaults_to_the_account_email(env, tmp_path):
    a = tmp_path / "a"
    sign_in(a / ".claude.json", "me@example.com", "Acme")
    write_config(env, f'data_roots = ["{a}"]\n')
    assert roots(env)[0].name == "me@example.com"


def test_a_taken_email_falls_back_to_the_folder_name_then_a_numbered_suffix(env, tmp_path):
    a, b, c = tmp_path / "one" / "claude", tmp_path / "two" / "claude", tmp_path / "three" / "claude"
    for r in (a, b, c):
        sign_in(r / ".claude.json", "me@example.com")
    write_config(env, f'data_roots = ["{a}", "{b}", "{c}"]\n')
    assert [r.name for r in roots(env)] == ["me@example.com", "claude", "claude-2"]


def test_without_an_account_the_folder_name_is_used(env, tmp_path):
    write_config(env, f'data_roots = ["{tmp_path}/solo"]\n')
    assert roots(env)[0].name == "solo"


def test_an_explicit_name_is_never_taken_by_a_default_that_comes_first(env, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    sign_in(a / ".claude.json", "me@example.com")
    write_config(env, f'data_roots = ["{a}", {{ path = "{b}", name = "me@example.com" }}]\n')
    assert [r.name for r in roots(env)] == ["a", "me@example.com"]


# --- accounts ---------------------------------------------------------------------------------

def test_the_default_root_reads_home_claude_json_and_other_roots_their_own(env):
    home = Path(env["HOME"])
    sign_in(home / ".claude.json", "default@example.com", "Acme")
    sign_in(home / "alt" / ".claude.json", "alt@example.com")
    sign_in(home / ".claude" / ".claude.json", "wrong@example.com")  # not read for the default root
    write_config(env, f'data_roots = ["{home}/.claude", "{home}/alt"]\n')
    default, alt = roots(env)
    assert (default.account.email, default.account.organization) == ("default@example.com", "Acme")
    assert (alt.account.email, alt.account.organization) == ("alt@example.com", None)


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"oauthAccount": 5}', '{"oauthAccount": {}}'])
def test_a_missing_or_unreadable_claude_json_means_account_unknown(env, tmp_path, content):
    a = tmp_path / "a"
    a.mkdir()
    if content is not None:
        (a / ".claude.json").write_text(content)
    write_config(env, f'data_roots = ["{a}"]\n')
    (r,) = roots(env)
    assert r.account is None and r.name == "a"


# --- root list --------------------------------------------------------------------------------

def test_root_list_shows_name_path_account_and_desktop_store(env, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    sign_in(a / ".claude.json", "me@example.com", "Acme")
    write_config(env, f'data_roots = ["{a}", {{ path = "{b}", name = "side", desktop_session_store = "{tmp_path}/d" }}]\n')
    code, out, _ = run(["root", "list"], env)
    assert code == 0
    assert "me@example.com (Acme)" in out and str(a) in out
    assert "side" in out and str(b) in out and f"{tmp_path}/d" in out
    assert "account unknown" in out


def test_root_list_json(env, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    sign_in(a / ".claude.json", "me@example.com", "Acme")
    write_config(env, f'data_roots = ["{a}", {{ path = "{b}", name = "side", desktop_session_store = "{tmp_path}/d" }}]\n')
    code, out, _ = run(["root", "list", "--json"], env)
    assert code == 0
    assert json.loads(out) == [
        {"name": "me@example.com", "path": str(a),
         "account": {"email": "me@example.com", "organization": "Acme"}, "desktop_session_store": None},
        {"name": "side", "path": str(b), "account": None, "desktop_session_store": f"{tmp_path}/d"},
    ]


def test_root_list_reports_a_duplicate_name_as_a_config_error(env, tmp_path):
    write_config(env, f'data_roots = [{{ path = "{tmp_path}/a", name = "x" }}, {{ path = "{tmp_path}/b", name = "x" }}]\n')
    code, _, err = run(["root", "list"], env)
    assert code == 2 and "x" in err
