"""Seam: the Startup ledger's tokens per start for main sessions and Subagents (#208)."""
from datetime import date

from claude_cost.query import Period
from helpers import prompt_snapshot_line, req

T = "2026-10-29T10:0{}:00Z"
WEEK = Period(date(2026, 10, 26), date(2026, 10, 30))


def _stream(root, session, system_chars, agent=None):
    reqs = [req("m-" + session, T.format(1), write_5m=12_000)]
    lines = [prompt_snapshot_line(T.format(0), system=("x" * system_chars,))]
    if agent:
        root.write_subagent_transcript("p", session, agent, reqs, meta={"agentType": "Explore"}, extra_lines=lines)
    else:
        root.write_transcript("p", session, reqs, extra_lines=lines)


def test_median_tokens_per_start_are_kept_for_main_sessions_and_subagents_apart(root, service_for):
    _stream(root, "s1", 28_000)  # 10_000 tokens at 2.8 characters per token
    _stream(root, "s2", 56_000)  # 20_000
    _stream(root, "s3", 14_000, agent="a1")  # 5_000, a Subagent's start
    report = service_for(root).startup(WEEK)
    assert report.main_tokens_median == 15_000
    assert report.subagent_tokens_median == 5_000


def test_no_start_gives_a_zero_median(root, service_for):
    root.write_transcript("p", "s1", [req("m1", T.format(1))])
    report = service_for(root).startup(WEEK)
    assert (report.main_tokens_median, report.subagent_tokens_median) == (0, 0)
