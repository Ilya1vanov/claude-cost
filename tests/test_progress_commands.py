"""Progress on stderr for the long commands (#222): each step is shown when the injected clock says
it ran long, and stdout carries nothing of it."""
import io
import json

import pytest

from claude_cost import cli
from claude_cost.releases import Release
from conftest import NOW
from helpers import DataRoot, req
from test_progress import Terminal, Ticking
from test_update_command import FakeDashboard, FakeInstaller

T = "2026-10-29T10:0{}:00Z"


@pytest.fixture
def seeded(root, configure):
    root.write_transcript("p", "s1", [req("m1", T.format(1)), req("m2", T.format(2))])
    env = configure(root)
    assert cli.main(["ingest"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0
    return env


def run(argv, env, err=None, **kw):
    out, err = io.StringIO(), err or io.StringIO()
    code = cli.main(argv, env=env, now=NOW, out=out, err=err, clock=Ticking(), **kw)
    return code, out.getvalue(), err.getvalue()


def forget_results(env):
    """Empty the computed results, so the next run computes (a hit shows no progress)."""
    from claude_cost import config as config_mod, store
    conn = store.connect(config_mod.load_config(env).store_path)
    conn.execute("DELETE FROM computed_results")
    conn.commit()
    conn.close()


def test_drains_show_a_bar_that_advances_once_per_detector(seeded):
    code, out, err = run(["drains"], seeded, Terminal())
    from claude_cost import findings
    n = len(findings.all_findings())
    shown = [p for p in err.split("\r\x1b[K") if "Finding Drains and Opportunities [" in p]
    assert code == 0 and "Finding Drains" not in out
    assert len({p.split("]")[1] for p in shown}) >= min(n, 5)  # the percentage moves detector by detector
    assert shown[-1].endswith("100%") and err.endswith("\r\x1b[K")


def test_drains_without_a_terminal_print_one_plain_line(seeded):
    code, out, err = run(["drains", "--json"], seeded)
    assert code == 0 and err.count("claude-cost: finding Drains and Opportunities\n") == 1
    json.loads(out)


@pytest.mark.parametrize("argv, line", [(["startup"], "claude-cost: working out Startup costs\n"),
                                        (["extensions"], "claude-cost: ranking Extensions\n")])
def test_reports_show_a_spinner_on_a_terminal_and_a_line_otherwise(seeded, argv, line):
    _, out, err = run(argv, seeded)
    assert line in err and "Startup costs" not in out and "Ranking" not in out
    forget_results(seeded)
    _, out, err = run(argv, seeded, Terminal())
    step = "Working out Startup costs" if argv == ["startup"] else "Ranking Extensions"
    assert f"{step} - 3s\r\x1b[K" in err and "\r" not in out  # shown, then erased before any note


@pytest.mark.parametrize("argv, line", [(["startup", "list"], "claude-cost: working out Startup costs\n"),
                                        (["extensions", "list"], "claude-cost: ranking Extensions\n")])
def test_list_shows_the_same_spinner_as_the_bare_command(seeded, argv, line):
    _, out, err = run(argv, seeded)
    assert line in err and "Startup costs" not in out and "Ranking" not in out
    forget_results(seeded)
    _, out, err = run(argv, seeded, Terminal())
    step = "Working out Startup costs" if argv[0] == "startup" else "Ranking Extensions"
    assert f"{step} - 3s\r\x1b[K" in err and "\r" not in out


def test_update_shows_its_install_and_data_steps_on_stderr_only(env, monkeypatch):
    monkeypatch.setattr(cli, "_version", lambda: "0.1.0")
    log = []
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["update", "--yes"], env=env, now=NOW, out=out, err=err, clock=Ticking(),
                    releases=lambda: Release("0.2.0", "", "https://example.com/w.whl"),
                    installer=FakeInstaller(log=log), dashboard=FakeDashboard(log),
                    probe_server=lambda url: None, ask=input, is_terminal=lambda: False)
    assert code == 0
    assert "claude-cost: downloading and installing\n" in err.getvalue()
    assert "claude-cost: upgrading your data\n" in err.getvalue()
    assert out.getvalue() == "0.2.0\n"
    assert "Updated to 0.2.0." in err.getvalue()


def test_serve_start_shows_the_ingest_on_stderr(root, configure):
    root.write_transcript("p", "s1", [req("m1", T.format(1))])
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["serve", "--browser=none"], env=configure(root), now=NOW, out=out, err=err,
                    clock=Ticking(), run_server=lambda app, host, port, on_ready: None)
    assert code == 0 and "reading transcripts" in err.getvalue()
    assert out.getvalue() == "Serving http://127.0.0.1:8765/\n"


def test_root_add_shows_the_ingest_on_stderr(tmp_path, root, configure):
    other = DataRoot(tmp_path / "other")
    other.write_transcript("p", "s2", [req("m2", T.format(2))])
    code, out, err = run(["root", "add", str(other.path), "--name", "side"], configure(root))
    assert code == 0 and "reading transcripts" in err
    assert out == "side\n" and "transcripts" not in out


def test_startup_show_by_reports_progress_slice_by_slice(root, configure):
    from helpers import prompt_snapshot_line
    root.write_transcript("p", "s1", [req("m1", T.format(1)), req("m2", T.format(2))], extra_lines=[
        prompt_snapshot_line(T.format(0), system=("x" * 4_000,), tools=[], uuid="full")])
    env = configure(root)
    assert cli.main(["ingest"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0
    code, out, err = run(["startup", "show", "system prompt", "--by", "model"], env, Terminal())
    shown = [p for p in err.split("\r\x1b[K") if "Splitting by" in p]
    assert code == 0 and "Splitting by" not in out and shown
    code, out, err = run(["startup", "show", "system prompt", "--by", "session"], env, Terminal())
    assert code == 0 and "Splitting by" not in out and [p for p in err.split("\r\x1b[K") if "Splitting by" in p]
