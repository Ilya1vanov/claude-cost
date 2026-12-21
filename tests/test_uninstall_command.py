from __future__ import annotations

import io

import pytest
from datetime import datetime, timezone

from claude_cost import cli
from claude_cost.config import load_config
from claude_cost.installer import InstallError
from claude_cost.web import HEALTH
from test_update_command import FakeDashboard, FakeInstaller, make_store

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)


def run(argv, env, *, tool=True, running=False, answer="n", terminal=True, **installer_kw):
    log, asked = [], []
    installer = FakeInstaller(tool=tool, log=log, **installer_kw)

    def ask(prompt):
        asked.append(prompt)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err, installer=installer,
                    dashboard=FakeDashboard(log), ask=ask, is_terminal=lambda: terminal,
                    probe_server=lambda url: HEALTH if running else None)
    return code, out.getvalue(), err.getvalue(), log, asked


def data_files(env):
    """Create the store, a backup, the update-check cache; return them with the config file."""
    config = load_config(env)
    make_store(env)
    backup = config.store_path.with_name("store.sqlite.0.1.0.bak")
    cache = config.store_path.parent / "update-check.json"
    backup.write_text("b")
    cache.write_text("{}")
    return config, [config.store_path, backup, cache, config.config_path]


def test_uninstall_stops_dashboard_then_removes_tool(env):
    make_store(env)
    code, out, err, log, _ = run(["uninstall"], env, running=True)
    assert code == 0
    assert log == [("stop", 8765), ("uninstall",)]


def test_uninstall_without_running_dashboard_does_not_stop(env):
    code, *_, log, _ = run(["uninstall"], env)
    assert code == 0 and log == [("uninstall",)]


def test_default_answer_keeps_data_and_prints_locations(env):
    config, files = data_files(env)
    code, out, err, log, asked = run(["uninstall"], env, answer="")
    assert code == 0
    assert asked == ["Also delete your data (Spotlights, settings)? [y/N] "]
    assert all(f.exists() for f in files)
    assert out == ""
    assert str(config.store_path.parent) in err and str(config.config_path) in err


def test_yes_answer_deletes_data(env):
    _, files = data_files(env)
    code, out, *_ = run(["uninstall"], env, answer="y")
    assert code == 0
    assert not any(f.exists() for f in files)


def test_purge_deletes_without_asking(env):
    _, files = data_files(env)
    code, out, err, log, asked = run(["uninstall", "--purge"], env)
    assert code == 0 and asked == []
    assert not any(f.exists() for f in files)


def test_never_touches_uv(env):
    *_, log, _ = run(["uninstall", "--purge"], env)
    assert log == [("uninstall",)]  # only the tool: no uv removal step exists


def test_refuses_outside_a_uv_tool_install(env):
    _, files = data_files(env)
    code, out, err, log, asked = run(["uninstall", "--purge"], env, tool=False)
    assert code == 1 and "git pull" not in err and "uv tool" in err
    assert log == [] and asked == [] and all(f.exists() for f in files)


def test_failed_removal_keeps_data(env):
    _, files = data_files(env)
    installer_fail = FakeInstaller(log=[])
    installer_fail.uninstall = lambda: (_ for _ in ()).throw(cli.InstallError("busy"))
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["uninstall", "--purge"], env=env, now=NOW, out=out, err=err, installer=installer_fail,
                    dashboard=FakeDashboard([]), ask=lambda p: "y", is_terminal=lambda: True, probe_server=lambda u: None)
    assert code == 1 and "busy" in err.getvalue()
    assert all(f.exists() for f in files)


def test_failed_uninstall_restarts_the_dashboard_that_was_running(env, monkeypatch):
    make_store(env)
    installer_log = []

    class Failing(FakeInstaller):
        def uninstall(self):
            self.log.append(("uninstall",))
            raise InstallError("uv missing")
    code, out, err = 0, io.StringIO(), io.StringIO()
    code = cli.main(["uninstall"], env=env, now=NOW, out=out, err=err,
                    installer=Failing(log=installer_log), dashboard=FakeDashboard(installer_log),
                    ask=lambda p: "n", is_terminal=lambda: True, probe_server=lambda url: HEALTH)
    assert code == 1 and "uv missing" in err.getvalue()
    assert installer_log == [("stop", 8765), ("uninstall",), ("start",)]


@pytest.mark.parametrize("ended", [EOFError(), KeyboardInterrupt()])
def test_uninstall_treats_ended_input_as_cancelled(env, ended):
    code, out, err, log, _ = run(["uninstall"], env, running=True, answer=ended)
    assert code == 0 and log == []
    assert out == "" and "Nothing was changed." in err and "Traceback" not in err


def test_uninstall_without_terminal_or_flag_changes_nothing_and_names_both_flags(env):
    _, files = data_files(env)
    code, out, err, log, asked = run(["uninstall"], env, running=True, terminal=False)
    assert code == 2 and log == [] and asked == []
    assert err.count("\n") == 1 and err.startswith("claude-cost:")
    assert "--purge" in err and "--keep-data" in err and "--dry-run" in err
    assert all(f.exists() for f in files)


def test_uninstall_keep_data_removes_tool_keeps_data_without_asking(env):
    config, files = data_files(env)
    code, out, err, log, asked = run(["uninstall", "--keep-data"], env, terminal=False)
    assert code == 0 and asked == [] and log == [("uninstall",)]
    assert all(f.exists() for f in files)
    assert out == "" and str(config.store_path.parent) in err


def test_uninstall_purge_without_terminal_deletes(env):
    _, files = data_files(env)
    code, out, err, log, asked = run(["uninstall", "--purge"], env, terminal=False)
    assert code == 0 and asked == [] and not any(f.exists() for f in files)


def test_purge_and_keep_data_together_is_a_usage_error(env):
    config, _ = data_files(env)
    with pytest.raises(SystemExit) as e:
        run(["uninstall", "--purge", "--keep-data"], env)
    assert e.value.code == 2
    assert config.store_path.exists()


# --dry-run (ADR-0013, ADR-0017)

def _snapshot(files):
    return [(f, f.read_bytes() if f.exists() else None) for f in files]


@pytest.mark.parametrize("terminal", [True, False])
def test_uninstall_dry_run_lists_both_outcomes_and_changes_nothing(env, terminal):
    config, files = data_files(env)
    from claude_cost import config as config_mod
    config_mod.ensure_config_file(config.config_path, env)  # the first run writes it; a dry run must not touch it
    before = _snapshot(files)
    code, out, err, log, asked = run(["uninstall", "--dry-run"], env, running=True, terminal=terminal)
    assert code == 0 and err == "" and log == [] and asked == []
    assert str(config.store_path) in out and "--purge" in out and "--keep-data" in out
    assert _snapshot(files) == before


def test_uninstall_dry_run_wins_over_purge_and_shows_only_that_outcome(env):
    config, files = data_files(env)
    code, out, err, log, _ = run(["uninstall", "--dry-run", "--purge"], env)
    assert code == 0 and log == [] and all(f.exists() for f in files)
    assert str(config.store_path) in out and "keep" not in out.lower()


def test_uninstall_dry_run_keep_data_shows_only_the_kept_outcome(env):
    config, files = data_files(env)
    code, out, err, log, _ = run(["uninstall", "--dry-run", "--keep-data"], env)
    assert code == 0 and log == [] and "would keep" in out.lower() and "remove your data" not in out


def test_uninstall_stdout_is_empty_and_it_has_no_yes(env, capsys):
    code, out, err, *_ = run(["uninstall", "--purge"], env)
    assert code == 0 and out == "" and "Removed claude-cost and your data." in err
    with pytest.raises(SystemExit) as e:
        cli.main(["uninstall", "--yes"])
    assert e.value.code == 2
