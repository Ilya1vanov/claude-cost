"""Seam: `--json` on today, week and drains through `main` (#186, spec #181)."""
import io
import json
from datetime import timedelta
from pathlib import Path

import pytest

from claude_cost import cli
from conftest import NOW
from helpers import ingested_main, DataRoot, req
from test_findings import _cold_session


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    code = ingested_main(argv, env=env, now=NOW, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def cenv(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T01:00:00Z", output=3_000_000),
                                      req("m2", "2026-10-30T01:00:00Z", output=1_000_000)])
    root.write_transcript("p", "s0", [req("m0", "2026-10-22T01:00:00Z", output=2_000_000)])
    return configure(root)


def test_today_json_has_date_cost_and_requests(cenv):
    code, out, err = run(["today", "--json"], cenv)
    assert code == 0
    assert json.loads(out) == {"date": "2026-10-30", "cost": pytest.approx(20), "requests": 1}


def test_week_json_has_the_comparison(cenv):
    code, out, _ = run(["week", "--json"], cenv)
    data = json.loads(out)
    assert code == 0
    assert data["current"] == {"start": "2026-10-26", "end": "2026-10-30"}
    assert data["baseline"] == {"start": "2026-10-19", "end": "2026-10-23"}
    assert (data["partial"], data["elapsed_days"], data["period_days"]) == (True, 5, 7)
    assert data["current_cost"] == pytest.approx(80)
    assert data["baseline_cost"] == pytest.approx(40)
    assert data["delta_cost"] == pytest.approx(40)
    assert data["delta_pct"] == pytest.approx(100)
    assert {"name": "output", "current": pytest.approx(80), "baseline": pytest.approx(40)} in data["components"]
    assert data["top_sessions"][0] == {"key": "s1", "cost": pytest.approx(80), "requests": 2}
    assert data["top_projects"] == [{"key": "p", "cost": pytest.approx(80), "requests": 2}]


def test_week_json_delta_pct_is_null_without_a_baseline(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T01:00:00Z", output=1_000_000)])
    _, out, _ = run(["week", "--json"], configure(root))
    assert json.loads(out)["delta_pct"] is None


def test_drains_json_lists_findings_in_text_order_with_ranges_never_totalled(root, configure):
    _cold_session(root)
    code, out, _ = run(["drains", "--json"], configure(root))
    data = json.loads(out)
    assert code == 0 and isinstance(data, list)
    _, text, _ = run(["drains"], configure(root))
    assert [f["title"] for f in data] == [l.split(":")[0].strip() for l in text.splitlines()
                                          if "attributed $" in l]
    assert [f["kind"] for f in data] == sorted((f["kind"] for f in data), key=lambda k: k != "drain")
    cold = next(f for f in data if f["title"] == "Cold resume")
    assert set(cold) == {"id", "kind", "title", "attributed", "avoidable_low", "avoidable_high",
                         "estimated", "requests", "sessions", "formula", "detail"}
    assert cold["estimated"] is False
    assert cold["id"] and isinstance(cold["id"], str)
    assert len({f["id"] for f in data}) == len(data)
    assert cold["attributed"] == pytest.approx(1.20)
    assert cold["avoidable_low"] == pytest.approx(1.04)
    assert cold["avoidable_high"] == pytest.approx(1.04)
    assert (cold["requests"], cold["sessions"]) == (1, 1)
    assert any(f["avoidable_low"] is None and f["avoidable_high"] is None for f in data)
    assert "total" not in out.lower()


def test_drains_json_since_applies_the_date_filter(root, configure):
    _cold_session(root)
    buf = io.StringIO()  # a day later, so that a start after the Session is not in the future
    ingested_main(["drains", "--json", "--since", "2026-10-31"], env=configure(root), now=NOW + timedelta(1),
                  out=buf, err=io.StringIO())
    out = buf.getvalue()
    cold = next(f for f in json.loads(out) if f["title"] == "Cold resume")
    assert cold["attributed"] == 0 and cold["requests"] == 0


@pytest.fixture
def env2(tmp_path, configure):
    one, two = DataRoot(tmp_path / "one"), DataRoot(tmp_path / "two")
    env = configure(one, two)
    (Path(env["CLAUDE_COST_CONFIG_DIR"]) / "config.toml").write_text(
        f'data_roots = [{{ path = "{one.path}", name = "home" }}, '
        f'{{ path = "{two.path}", name = "work" }}]\ntimezone = "UTC"\n')
    one.write_transcript("p", "a", [req("a1", "2026-10-30T01:00:00Z", output=1_000_000)])
    two.write_transcript("p", "b", [req("b1", "2026-10-30T02:00:00Z", output=2_000_000)])
    return env


def test_root_limits_json_and_the_roots_line_stays_on_stderr(env2):
    _, out, err = run(["today", "--json", "--root", "work"], env2)
    assert json.loads(out)["cost"] == pytest.approx(40)
    assert "Data roots: work" in err.splitlines()
    _, out, err = run(["week", "--json", "--root", "home"], env2)
    assert json.loads(out)["current_cost"] == pytest.approx(20)
    _, out, _ = run(["drains", "--json", "--root", "home"], env2)
    assert isinstance(json.loads(out), list)


def test_no_update_notice_under_json(cenv, monkeypatch):
    monkeypatch.setattr(cli, "UPDATE_NOTICE", "UPDATE-NOTICE")
    out, err = io.StringIO(), io.StringIO()
    notice = lambda cfg, now_fn, releases: (lambda: True)
    monkeypatch.setattr(cli, "_update_checker", notice)
    for cmd in ("today", "week", "drains"):
        assert ingested_main([cmd, "--json"], env=cenv, now=NOW, out=out, err=err) == 0
    assert "UPDATE-NOTICE" not in err.getvalue()
    ingested_main(["today"], env=cenv, now=NOW, out=out, err=err)
    assert "UPDATE-NOTICE" in err.getvalue()


def test_bad_since_under_json_is_a_plain_error(cenv):
    code, out, err = run(["drains", "--json", "--since", "soon"], cenv)
    assert code == 2 and out == "" and err.splitlines()[-1].startswith("claude-cost: --since")
