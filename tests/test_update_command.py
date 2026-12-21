from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest

from claude_cost import cli, store
from claude_cost.installer import Dashboard, InstallError
from claude_cost.releases import Release
from claude_cost.web import HEALTH

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
WHEEL = "https://example.com/claude_cost-0.2.0-py3-none-any.whl"
NEW = Release("0.2.0", "Faster dashboard.", WHEEL)
OLD_WHEEL = "https://github.com/Ilya1vanov/claude-cost/releases/download/v0.1.0/claude_cost-0.1.0-py3-none-any.whl"


class FakeInstaller:
    def __init__(self, tool=True, fail_install=None, fail_migrate=False, log=None):
        self.tool, self.fail_install, self.fail_migrate = tool, fail_install, fail_migrate
        self.log = log if log is not None else []

    def is_tool_install(self):
        return self.tool

    def install(self, wheel_url):
        self.log.append(("install", wheel_url))
        if self.fail_install == wheel_url or self.fail_install is True:
            raise InstallError("network down")

    def uninstall(self):
        self.log.append(("uninstall",))

    def migrate(self, env):
        self.log.append(("migrate",))
        if self.fail_migrate:
            raise InstallError("migration exploded")


class FakeDashboard:
    def __init__(self, log):
        self.log = log

    def stop(self, port):
        self.log.append(("stop", port))

    def start(self):
        self.log.append(("start",))


@pytest.fixture(autouse=True)
def installed_version(monkeypatch):
    monkeypatch.setattr(cli, "_version", lambda: "0.1.0")


def run(argv, env, *, release=NEW, tool=True, running=False, answer="y", terminal=True, **installer_kw):
    log = []
    installer = FakeInstaller(tool=tool, log=log, **installer_kw)
    asked = []

    def ask(prompt):
        asked.append(prompt)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err, releases=lambda: release,
                    installer=installer, dashboard=FakeDashboard(log), ask=ask, is_terminal=lambda: terminal,
                    probe_server=lambda url: HEALTH if running else None)
    return code, out.getvalue(), err.getvalue(), log, asked


def make_store(env, version="0.1.0"):
    from claude_cost.config import load_config
    path = load_config(env).store_path
    store.connect(path).close()
    return path


def test_update_yes_runs_every_step_in_order(env):
    path = make_store(env)
    code, out, err, log, asked = run(["update", "--yes"], env, running=True)
    assert code == 0, err
    assert [step[0] for step in log] == ["stop", "install", "migrate", "start"]
    assert log[1] == ("install", WHEEL)
    assert asked == []
    assert path.with_name("store.sqlite.0.1.0.bak").exists()
    assert out == "0.2.0\n"
    assert "Faster dashboard." in err
    for phrase in ("Stopping the dashboard", "Backing up", "Installing", "Upgrading your data", "Restarting"):
        assert phrase in err
    assert "Updated to 0.2.0" in err


def test_dashboard_not_running_is_neither_stopped_nor_started(env):
    code, out, err, log, _ = run(["update", "--yes"], env, running=False)
    assert code == 0 and [s[0] for s in log] == ["install", "migrate"]


def test_without_yes_shows_notes_and_does_nothing_unless_confirmed(env):
    code, out, err, log, asked = run(["update"], env, answer="n")
    assert code == 0 and log == [] and len(asked) == 1
    assert out == ""
    assert "Faster dashboard." in err and "nothing was changed" in err.lower()
    code, out, err, log, _ = run(["update"], env, answer="y")
    assert [s[0] for s in log] == ["install", "migrate"]


def test_up_to_date_calls_no_installer(env):
    code, out, err, log, asked = run(["update", "--yes"], env, release=Release("0.1.0", "", WHEEL))
    assert code == 0 and log == [] and asked == []
    assert out == "0.1.0\n" and "up to date" in err


def test_non_tool_install_is_refused_with_guidance(env):
    code, out, err, log, _ = run(["update", "--yes"], env, tool=False)
    assert code == 1 and log == []
    assert "git pull" in err


def test_only_the_most_recent_backup_is_kept(env):
    path = make_store(env)
    (path.parent / "store.sqlite.0.0.9.bak").write_text("older")
    run(["update", "--yes"], env)
    assert sorted(p.name for p in path.parent.glob("*.bak")) == ["store.sqlite.0.1.0.bak"]


def test_failed_migration_reinstalls_previous_release_and_restarts_dashboard(env):
    make_store(env)
    code, out, err, log, _ = run(["update", "--yes"], env, running=True, fail_migrate=True)
    assert code == 1
    assert log == [("stop", 8765), ("install", WHEEL), ("migrate",), ("install", OLD_WHEEL), ("start",)]
    assert "migration exploded" in err and "previous version" in err


def test_failed_migration_leaves_the_store_unchanged_and_says_so(env):
    path = make_store(env)
    before = path.read_bytes()
    code, out, err, log, _ = run(["update", "--yes"], env, fail_migrate=True)
    assert code == 1 and path.read_bytes() == before
    assert "left unchanged" in err


def test_failed_rollback_prints_the_manual_reinstall_command(env):
    make_store(env)
    code, out, err, log, _ = run(["update", "--yes"], env, fail_migrate=True, fail_install=OLD_WHEEL)
    assert code == 1 and f"uv tool install --force {OLD_WHEEL}" in err


def test_failed_install_keeps_old_version_and_restarts_dashboard(env):
    make_store(env)
    code, out, err, log, _ = run(["update", "--yes"], env, running=True, fail_install=WHEEL)
    assert code == 1
    assert log == [("stop", 8765), ("install", WHEEL), ("start",)]
    assert "network down" in err and "nothing changed" in err.lower()


def test_dashboard_collaborator_defaults_exist():
    assert callable(Dashboard().stop) and callable(Dashboard().start)


def test_real_installer_sees_a_dev_checkout_as_not_a_tool_install():
    from claude_cost.installer import UvToolInstaller
    assert UvToolInstaller().is_tool_install() is False


def test_failed_backup_restarts_the_dashboard_and_changes_nothing(env, monkeypatch):
    make_store(env)

    def broken(path, version):
        raise OSError("disk full")
    monkeypatch.setattr(store, "backup", broken)
    code, out, err, log, _ = run(["update", "--yes"], env, running=True)
    assert code == 1
    assert log == [("stop", 8765), ("start",)]
    assert "disk full" in err and "Nothing changed." in err


def test_release_without_a_wheel_is_not_reported_as_up_to_date(env):
    code, out, err, log, _ = run(["update", "--yes"], env, release=None)
    assert code == 1 and log == []
    assert "up to date" not in out and "wheel" in err and "Nothing was changed" in err


@pytest.mark.parametrize("ended", [EOFError(), KeyboardInterrupt()])
def test_update_treats_ended_input_as_no(env, ended):
    code, out, err, log, _ = run(["update"], env, answer=ended)
    assert code == 0 and log == []
    assert out == "" and "Nothing was changed." in err and "Traceback" not in err


def test_update_without_terminal_or_yes_changes_nothing_and_names_yes(env):
    make_store(env)
    code, out, err, log, asked = run(["update"], env, terminal=False)
    assert code == 2 and log == [] and asked == []
    assert err.count("\n") == 1 and err.startswith("claude-cost:") and "--yes" in err


def test_update_without_terminal_with_yes_installs(env):
    make_store(env)
    code, out, err, log, asked = run(["update", "--yes"], env, terminal=False)
    assert code == 0 and ("install", WHEEL) in log and asked == []


def test_update_when_up_to_date_needs_no_terminal(env):
    code, out, err, log, _ = run(["update"], env, release=Release("0.0.1", "", WHEEL), terminal=False)
    assert code == 0 and out == "0.1.0\n" and "up to date" in err


# --dry-run (ADR-0013, ADR-0017)

def _tree(env):
    from claude_cost.config import load_config
    config = load_config(env)
    return sorted((str(p), p.read_bytes()) for p in config.store_path.parent.rglob("*") if p.is_file())


@pytest.mark.parametrize("terminal", [True, False])
def test_update_dry_run_previews_on_stdout_and_changes_nothing(env, terminal):
    make_store(env)
    before = _tree(env)
    code, out, err, log, asked = run(["update", "--dry-run", "--yes"], env, running=True, terminal=terminal)
    assert code == 0 and err == "" and log == [] and asked == []
    assert "0.2.0" in out and "0.1.0" in out and "Faster dashboard." in out
    assert "install claude-cost 0.2.0" in out
    assert _tree(env) == before


def test_update_dry_run_says_when_up_to_date(env):
    code, out, err, log, _ = run(["update", "--dry-run"], env, release=Release("0.1.0", "", WHEEL))
    assert code == 0 and log == [] and "up to date" in out and err == ""


def test_update_dry_run_fails_like_update_when_the_lookup_fails(env):
    def boom():
        raise OSError("offline")
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["update", "--dry-run"], env=env, now=NOW, out=out, err=err, releases=boom,
                    installer=FakeInstaller(), dashboard=FakeDashboard([]), is_terminal=lambda: False)
    assert code == 1 and out.getvalue() == "" and "could not look up" in err.getvalue()
