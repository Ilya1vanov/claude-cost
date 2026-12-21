"""Seam 1: Compact threshold, Oversized context Drain and Late compacts through the query service."""
from datetime import date

import pytest

from claude_cost import compact, pricing
from claude_cost.compact import WindowClamp
from claude_cost.query import QueryService
from helpers import ingested_main, compact_line, req

# claude-opus-5-5: cache read $0.20/M, output $20/M, 1h write $8/M.
# A compaction to 10K tokens costs 10K x (20 + 8) / 1M = $0.28. With context growing 5K per
# request, amortised cost per request at threshold T is 0.1e-6 x (T + post) + 0.28 x 5K / (T - post),
# minimised at T - post = sqrt(0.28 x 5000 / 0.1e-6) = ~118K, so T = ~128K (grid of 10K: 130K).


def _ramp_sessions(root, n, model="claude-opus-5-5", post=10_000, project="p", prefix="s"):
    """n sessions whose context grows 5K per request up to 500K, then compacts to `post`."""
    for i in range(n):
        reqs = [req(f"{prefix}{i}-{k}", f"2026-10-0{1 + i % 9}T{k // 60:02d}:{k % 60:02d}:00Z",
                    model=model, cache_read=5_000 * (k + 1)) for k in range(100)]
        root.write_transcript(project, f"{prefix}{i}", reqs, extra_lines=[
            compact_line(f"c-{prefix}{i}", f"2026-10-0{1 + i % 9}T05:00:00Z", 500_000, post, "auto")])


def test_threshold_is_the_minimum_of_the_cost_curve(root, service_for):
    _ramp_sessions(root, 20)
    a = service_for(root).compact_thresholds()
    [m] = a.models
    assert (m.model, m.source, m.sample_size, m.post_tokens_p75) == ("claude-opus-5-5", "model", 20, 10_000)
    assert m.threshold == 130_000
    assert m.compaction_cost == pytest.approx(0.28)
    by_t = {c.threshold: c.cost for c in m.curve}
    assert by_t[130_000] < by_t[100_000] and by_t[130_000] < by_t[200_000]  # a clear interior optimum
    assert m.payback_requests == pytest.approx(0.28 / (120_000 * 0.2e-6))  # ~117 requests
    assert m.actual_cost > by_t[130_000]


def test_compaction_cost_uses_p75_of_observed_compactions(root, service_for):
    _ramp_sessions(root, 15, post=10_000, prefix="a")
    _ramp_sessions(root, 5, post=40_000, prefix="b")
    [m] = service_for(root).compact_thresholds().models
    assert m.post_tokens_p75 == 10_000  # 15 of 20 are 10K: p75 is the 15th
    _ramp_sessions(root, 6, post=40_000, prefix="c")
    [m] = service_for(root).compact_thresholds().models
    assert m.post_tokens_p75 == 40_000  # 15 of 26 are 10K: p75 is the 20th


def test_model_with_few_compactions_falls_back_to_global(root, service_for):
    _ramp_sessions(root, 20)                                   # opus: own threshold
    _ramp_sessions(root, 3, model="claude-sonnet-5-5", prefix="x")
    a = service_for(root).compact_thresholds()
    opus = a.for_model("claude-opus-5-5")
    sonnet = a.for_model("claude-sonnet-5-5")
    assert (opus.source, sonnet.source) == ("model", "global")
    assert sonnet.sample_size == 3
    assert sonnet.threshold == a.global_.threshold
    assert a.for_model("claude-haiku-5-5") is a.global_  # no compactions at all


def test_no_compactions_means_no_threshold_and_no_oversized_drain(root, service_for):
    root.write_transcript("p", "s", [req("m1", "2026-10-30T10:00:00Z", cache_read=900_000)])
    svc = service_for(root)
    assert svc.compact_thresholds().global_ is None
    f = {f.id: f for f in svc.findings()}["oversized-context"]
    assert f.requests == () and f.avoidable == 0.0


def test_oversized_context_drain_is_reads_above_threshold_minus_one_compaction(root, service_for):
    _ramp_sessions(root, 20)
    root.write_transcript("p", "big", [req(f"b{k}", f"2026-10-20T10:0{k}:00Z", cache_read=c)
                                       for k, c in enumerate([100_000, 150_000, 600_000, 900_000, 1_200_000])])
    f = {f.id: f for f in service_for(root).findings()}["oversized-context"]
    big = [r for r in f.requests if r.session_id == "big"]
    assert [r.message_id for r in big] == ["b4", "b3", "b2", "b1"]  # above T=130K, highest first
    assert [round(r.avoidable, 6) for r in big] == [
        round(1_070_000 * 0.2e-6, 6), round(770_000 * 0.2e-6, 6), round(470_000 * 0.2e-6, 6),
        round(20_000 * 0.2e-6 - 0.28, 6)]  # the stream's first one also pays for the compaction
    [s] = [s for s in f.sessions if s.session_id == "big"]
    assert s.avoidable == pytest.approx(0.004 - 0.28 + 0.094 + 0.154 + 0.214)
    assert f.kind == "drain" and f.formula


def _ramp_to(root, ctxs, post, model="claude-opus-5-5"):
    reqs = [req(f"r{k}", f"2026-10-01T10:{k:02d}:00Z", model=model, cache_read=c) for k, c in enumerate(ctxs)]
    root.write_transcript("p", "r", reqs, extra_lines=[
        compact_line("c", "2026-10-01T11:00:00Z", ctxs[-1], post, "auto")])


def test_autocompact_window_is_threshold_plus_the_autocompact_offset(root, service_for):
    _ramp_sessions(root, 20)                                   # opus: own threshold 130K
    _ramp_sessions(root, 3, model="claude-sonnet-5-5", prefix="x")
    a = service_for(root).compact_thresholds()
    opus, sonnet = a.for_model("claude-opus-5-5"), a.for_model("claude-sonnet-5-5")
    assert (opus.autocompact_window, opus.window_clamp) == (163_000, None)
    assert (sonnet.source, sonnet.autocompact_window) == ("global", a.global_.threshold + 33_000)
    assert a.global_.autocompact_window == a.global_.threshold + 33_000


def test_autocompact_window_is_raised_to_the_minimum_claude_code_accepts(root, service_for):
    _ramp_to(root, [5_000 * (k + 1) for k in range(10)], 10_000)
    low = service_for(root).compact_thresholds().global_
    assert low.threshold + 33_000 < 100_000
    assert (low.autocompact_window, low.window_clamp) == (100_000, WindowClamp.RAISED)


def test_autocompact_window_is_lowered_to_the_maximum_claude_code_accepts(root, service_for):
    _ramp_to(root, [100_000 * (k + 1) for k in range(12)], 990_000)
    high = service_for(root).compact_thresholds().global_
    assert high.threshold + 33_000 > 1_000_000
    assert (high.autocompact_window, high.window_clamp) == (1_000_000, WindowClamp.LOWERED)


def test_timeline_shows_threshold_and_highlights_late_compacts(root, service_for):
    _ramp_sessions(root, 20)
    root.write_transcript("p", "t", [req("t1", "2026-10-25T10:00:00Z", cache_read=30_000),
                                     req("t2", "2026-10-25T10:01:00Z", cache_read=45_000),
                                     req("t3", "2026-10-25T10:02:00Z", cache_read=45_000),
                                     req("t4", "2026-10-25T10:04:00Z", cache_read=150_000)],
                          extra_lines=[compact_line("tc1", "2026-10-25T10:01:30Z", 45_000, 8_000, "manual"),
                                       compact_line("tc2", "2026-10-25T10:03:00Z", 200_000, 8_000, "auto"),
                                       compact_line("tc3", "2026-10-25T10:05:00Z", 20_000, 8_000, "manual")])
    t = service_for(root).session_timeline("t")
    assert all(p.threshold == 130_000 for p in t.points)
    early, high_pretokens_low_request, late = t.compactions
    # Judged by the request before it, not by preTokens: 45K <= T < 150K; 200K preTokens don't matter
    assert (early.late, high_pretokens_low_request.late, late.late) == (False, False, True)
    assert early.threshold == 130_000


def test_compaction_with_no_request_before_it_is_not_late(root, service_for):
    _ramp_sessions(root, 20)
    root.write_transcript("p", "e", [req("e1", "2026-10-25T10:05:00Z", cache_read=150_000)],
                          extra_lines=[compact_line("ec", "2026-10-25T10:00:00Z", 200_000, 8_000, "manual")])
    (c,) = service_for(root).session_timeline("e").compactions
    assert (c.threshold, c.late) == (None, False)


def test_compaction_after_a_request_whose_model_has_no_threshold_is_not_late(root, service_for):
    # An unpriced model is not replayed, so no compaction counts and there is no global threshold
    root.write_transcript("p", "u", [req("u1", "2026-10-25T10:00:00Z", model="mystery-model",
                                         cache_read=500_000)],
                          extra_lines=[compact_line("uc", "2026-10-25T10:03:00Z", 500_000, 8_000, "auto")])
    svc = service_for(root)
    assert svc.compact_thresholds().global_ is None
    (c,) = svc.session_timeline("u").compactions
    assert (c.threshold, c.late) == (None, False)


def test_timeline_without_compaction_history_has_no_threshold(root, service_for):
    root.write_transcript("p", "t", [req("t1", "2026-10-25T10:00:00Z", cache_read=30_000)])
    t = service_for(root).session_timeline("t")
    assert t.points[0].threshold is None


def test_cli_compact_and_pages(root, configure):
    import html
    import io
    import json
    import re
    from claude_cost import cli, ingest, store
    from claude_cost.web import create_app
    from conftest import NOW

    _ramp_sessions(root, 20)
    root.write_transcript("p", "t", [req("t1", "2026-10-25T10:00:00Z", cache_read=150_000)],
                          extra_lines=[compact_line("tc", "2026-10-25T10:03:00Z", 20_000, 8_000, "auto")])
    root.write_transcript("p", "n", [req("n1", "2026-10-25T11:00:00Z", cache_read=30_000)],
                          extra_lines=[compact_line("nc", "2026-10-25T11:03:00Z", 200_000, 8_000, "auto")])
    env = configure(root)
    out = io.StringIO()
    assert ingested_main(["compact"], env=env, now=NOW, out=out) == 0
    text = out.getvalue()
    assert "claude-opus-5-5: Compact threshold 130,000 tokens (model)" in text and "payback" in text
    assert "autoCompactWindow 163,000" in text
    snippet = json.loads(text[text.index("{\n"):])
    assert snippet == {"modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 163_000}}}
    cfg = cli.load_config(env)

    def factory():
        conn = store.connect(cfg.store_path)
        ingest.ingest(conn, cfg.data_roots)
        return QueryService(conn, cfg.timezone)
    client = create_app(factory, lambda: NOW).test_client()
    page = client.get("/compact").get_data(as_text=True)
    assert "130,000" in page and "Cost vs threshold" in page
    assert "Recommended autoCompactWindow" in page and "163,000" in page
    assert "33,000" in page and "2.1.314" in page
    page_snippet = json.loads(html.unescape(re.search(r'<pre id="model-settings">(.*?)</pre>', page, re.S).group(1)))
    assert page_snippet == snippet
    def compaction(session):
        rows = client.get(f"/api/session/{session}/timeline").get_json()["rows"]
        return next(r for r in rows if r["kind"] == "compaction")
    assert compaction("t")["late"]
    assert not compaction("n")["late"]  # high preTokens, low request


def test_cli_and_page_show_the_clamp_note_and_global_badge(root, configure):
    import io
    from claude_cost import cli, ingest, store
    from claude_cost.web import create_app
    from conftest import NOW

    # One compaction: opus falls back to the global threshold, and threshold + 33K < 100K
    _ramp_to(root, [5_000 * (k + 1) for k in range(10)], 10_000)
    env = configure(root)
    out = io.StringIO()
    assert ingested_main(["compact"], env=env, now=NOW, out=out) == 0
    assert "(raised to 100,000: autocompact fires at 67,000)" in out.getvalue()

    cfg = cli.load_config(env)

    def factory():
        conn = store.connect(cfg.store_path)
        ingest.ingest(conn, cfg.data_roots)
        return QueryService(conn, cfg.timezone)
    page = create_app(factory, lambda: NOW).test_client().get("/compact").get_data(as_text=True)
    assert "raised to 100,000: autocompact fires at 67,000" in page
    assert '<span class="badge">global</span>' in page


def test_min_sample_and_step_are_configurable(root, service_for):
    _ramp_sessions(root, 20)
    _ramp_sessions(root, 3, model="claude-sonnet-5-5", prefix="x")
    a = service_for(root, thresholds={"compact_min_sample": 3, "compact_step": 5_000}).compact_thresholds()
    assert a.for_model("claude-sonnet-5-5").source == "model"   # 3 compactions are now enough
    opus = a.for_model("claude-opus-5-5")
    steps = {b.threshold - a_.threshold for a_, b in zip(opus.curve, opus.curve[1:])}
    assert steps == {5_000}


def test_replay_resets_at_a_real_compaction_and_never_goes_negative():
    from datetime import date  # noqa: F401
    from claude_cost.compact import Rates, _Req, replay
    # contexts 100K, 150K, real compaction to 20K, 30K; T=120K, post=10K; read $1/token, post $0
    ctxs = [100_000, 150_000, 20_000, 30_000]
    reqs = [_Req(f"m{i}", ("s", None), float(i), "m", c, Rates(1.0, 0.0, 0.0)) for i, c in enumerate(ctxs)]
    # the 150K request is hypothetically compacted to 10K; the real drop to 20K resets that
    assert replay(reqs, 120_000, 10_000) == 100_000 + 10_000 + 20_000 + 30_000


def _mixed_history(root):
    """Streams that peak at different contexts: one model with its own threshold, one with too few
    compactions, a Session that compacts midway and one that switches model. Returns every request
    as `replay` takes them."""
    opus, sonnet = "claude-opus-5-5", "claude-sonnet-5-5"
    streams = [(f"o{i}", [(opus, 20_000 * (k + 1)) for k in range(4 + i)], 9_000 + 500 * i) for i in range(20)]
    streams += [(f"n{i}", [(sonnet, 30_000 * (k + 1)) for k in range(6 + i)], 12_000) for i in range(3)]
    streams += [("small", [(opus, 8_000 + k) for k in range(5)], None),
                ("midway", [(opus, c) for c in (90_000, 210_000, 15_000, 60_000, 140_000)], None),
                ("switch", [(opus, 100_000), (sonnet, 130_000), (opus, 160_000)], None)]
    out = []
    for sid, contexts, post in streams:
        reqs = [req(f"{sid}-{k}", f"2026-10-01T10:{k:02d}:00Z", model=m, cache_read=c)
                for k, (m, c) in enumerate(contexts)]
        root.write_transcript("p", sid, reqs, extra_lines=[] if post is None else [
            compact_line(f"c-{sid}", "2026-10-01T11:00:00Z", contexts[-1][1], post)])
        out += [compact._Req(f"{sid}-{k}", (sid, None), k, m, c, compact.rates(m, date(2026, 10, 1)))
                for k, (m, c) in enumerate(contexts)]
    return sorted(out, key=lambda r: (r.ts, r.message_id))


def test_curves_equal_a_plain_replay_of_every_stream_at_every_threshold(root, service_for):
    reqs = _mixed_history(root)
    a = service_for(root).compact_thresholds()
    opus, sonnet = a.models
    assert (opus.source, opus.sample_size, opus.post_tokens_p75) == ("model", 20, 16_000)
    assert (sonnet.source, sonnet.sample_size, sonnet.post_tokens_p75) == ("global", 3, 12_000)
    assert (a.global_.sample_size, a.global_.post_tokens_p75) == (23, 16_000)
    for fit, mine in ((a.global_, reqs), (opus, [r for r in reqs if r.model == opus.model])):
        plain = {c.threshold: compact.replay(mine, c.threshold, fit.post_tokens_p75) for c in fit.curve}
        assert list(plain) == list(range(20_000, 480_000, 10_000))  # 460K, the largest context, and a step
        assert {c.threshold: c.cost for c in fit.curve} == pytest.approx(plain, rel=1e-9)
        assert fit.threshold == min(plain, key=lambda t: (plain[t], -t))  # tie: the larger one
        assert fit.actual_cost == pytest.approx(sum(r.rates.read_cost(r.context) for r in mine))
    assert (sonnet.threshold, sonnet.curve) == (a.global_.threshold, a.global_.curve)
    assert sonnet.actual_cost == pytest.approx(
        sum(r.rates.read_cost(r.context) for r in reqs if r.model == sonnet.model))


def test_a_stream_is_replayed_only_at_thresholds_it_exceeds(root, service_for, monkeypatch):
    _mixed_history(root)
    replayed = []
    real = compact.replay

    def spy(reqs, threshold, post):
        peaks = {}
        for r in reqs:
            peaks[r.stream] = max(r.context, peaks.get(r.stream, 0))
        replayed.extend((stream[0], threshold, peak) for stream, peak in peaks.items())
        return real(reqs, threshold, post)

    monkeypatch.setattr(compact, "replay", spy)
    service_for(root)
    assert replayed and all(threshold < peak for _, threshold, peak in replayed)
    # a model with too few compactions gets no curve: its Streams are replayed for the global fit alone
    few = [(sid, threshold) for sid, threshold, _ in replayed if sid in ("n0", "n1", "n2")]
    assert few and len(few) == len(set(few))


def test_payback_is_for_the_threshold_applied_and_the_models_own_prices(root, service_for):
    from claude_cost import pricing
    _ramp_sessions(root, 20)                                   # opus: own threshold
    _ramp_sessions(root, 3, model="claude-sonnet-5-5", prefix="x")
    root.write_transcript("p", "h", [req("h1", "2026-10-02T10:00:00Z", model="claude-haiku-5-5", cache_read=50_000)])
    a = service_for(root).compact_thresholds()
    table = pricing.build_table(None)

    def per_post(model):
        p = pricing.find_price(model, __import__("datetime").date(2026, 10, 2), table)
        return (p.output + p.input * pricing.WRITE_1H_MULT) / 1_000_000

    def read(model):
        return pricing.find_price(model, __import__("datetime").date(2026, 10, 2), table).cache_read / 1_000_000

    sonnet = a.for_model("claude-sonnet-5-5")
    assert sonnet.source == "global" and sonnet.threshold == a.global_.threshold
    assert sonnet.compaction_cost == pytest.approx(10_000 * per_post("claude-sonnet-5-5"))
    assert sonnet.payback_requests == pytest.approx(
        sonnet.compaction_cost / ((a.global_.threshold - 10_000) * read("claude-sonnet-5-5")))
    haiku = a.for_model("claude-haiku-5-5")  # no compactions: global T and p75, haiku prices
    assert haiku.threshold == a.global_.threshold > 100_000  # above haiku's Prompt tier
    post = a.global_.post_tokens_p75
    assert haiku.compaction_cost == pytest.approx(post * (0.5e-6 * 5 + 0.2e-6))  # output tiered, write not
    assert haiku.payback_requests == pytest.approx(
        haiku.compaction_cost / (a.global_.threshold * 0.05e-6 - post * 0.01e-6))  # reads tiered at T
    assert haiku.compaction_cost != pytest.approx(a.global_.compaction_cost)


# --- stored Compact analysis: computed at ingest, read back by the query service ---

@pytest.fixture
def analyze_calls(monkeypatch):
    from claude_cost import compact
    calls = []
    real = compact.analyze

    def spy(*a, **kw):
        calls.append(1)
        return real(*a, **kw)
    monkeypatch.setattr(compact, "analyze", spy)
    return calls


def _ingest(tmp_path, root, **kw):
    from claude_cost import ingest as ingest_mod, pricing, store
    conn = store.connect(tmp_path / "store.sqlite")
    ingest_mod.ingest(conn, [root.path], price_table=pricing.build_table(kw.pop("prices", None)), **kw)
    return conn


def test_reingest_without_new_transcript_bytes_does_not_recompute(root, tmp_path, analyze_calls):
    _ramp_sessions(root, 3)
    _ingest(tmp_path, root)
    assert len(analyze_calls) == 1
    _ingest(tmp_path, root)
    assert len(analyze_calls) == 1
    root.write_transcript("p", "new", [req("n1", "2026-10-20T10:00:00Z", cache_read=1_000)])
    _ingest(tmp_path, root)
    assert len(analyze_calls) == 2


def test_changed_settings_or_prices_recompute_at_the_next_ingest(root, tmp_path, analyze_calls):
    from claude_cost import compact
    _ramp_sessions(root, 3)
    _ingest(tmp_path, root)
    _ingest(tmp_path, root, compact_settings=(compact.MIN_SAMPLE, 5_000))
    assert len(analyze_calls) == 2
    _ingest(tmp_path, root, compact_settings=(compact.MIN_SAMPLE, 5_000))
    assert len(analyze_calls) == 2
    _ingest(tmp_path, root, compact_settings=(5, 5_000))
    assert len(analyze_calls) == 3
    _ingest(tmp_path, root, compact_settings=(5, 5_000),
            prices={"claude-opus-5-5": {"input": 9.0, "output": 40.0}})
    assert len(analyze_calls) == 4


def test_read_with_settings_that_differ_from_the_stored_ones_gets_the_right_thresholds(root, service_for):
    _ramp_sessions(root, 20)
    svc = service_for(root)
    stored = svc.compact_thresholds()
    before = _meta(svc._conn)
    finer = QueryService(svc._conn, "UTC", thresholds={"compact_step": 5_000}).compact_thresholds()
    assert _meta(svc._conn) == before
    assert {c.threshold % 10_000 for c in stored.global_.curve} == {0}
    assert {c.threshold % 10_000 for c in finer.global_.curve} == {0, 5_000}
    assert service_for(root).compact_thresholds().global_.curve == stored.global_.curve  # read wrote nothing


def test_stored_analysis_equals_a_fresh_one(root, tmp_path):
    from claude_cost import compact
    _ramp_sessions(root, 20)
    _ramp_sessions(root, 3, model="claude-sonnet-5-5", prefix="x")
    root.write_transcript("p", "h", [req("h1", "2026-10-02T10:00:00Z", model="claude-haiku-5-5", cache_read=50_000)])
    conn = _ingest(tmp_path, root)
    assert QueryService(conn, "UTC").compact_thresholds() == compact.analyze(conn)


def test_oversized_context_charges_one_compaction_per_subagent_stream(root, service_for):
    _ramp_sessions(root, 20)
    root.write_transcript("p", "main", [req("a1", "2026-10-20T10:00:00Z", cache_read=900_000)])
    for agent in ("x", "y"):
        root.write_subagent_transcript("p", "main", agent, [
            req(f"{agent}1", "2026-10-20T10:01:00Z", cache_read=900_000),
            req(f"{agent}2", "2026-10-20T10:02:00Z", cache_read=900_000)],
            meta={"agentType": "general-purpose"})
    f = {f.id: f for f in service_for(root).findings()}["oversized-context"]
    mine = {r.message_id: r.avoidable for r in f.requests if r.session_id == "main"}
    reads = 770_000 * 0.2e-6
    assert sorted(mine) == ["a1", "x1", "x2", "y1", "y2"]
    assert sorted(round(v, 6) for v in mine.values()) == sorted(
        [round(reads - 0.28, 6)] * 3 + [round(reads, 6)] * 2)


def _meta(conn):
    return [tuple(r) for r in conn.execute("SELECT key, value FROM meta ORDER BY key")]


def test_pre_change_store_gets_the_stored_analysis_at_the_next_ingest_without_new_bytes(
        root, tmp_path, analyze_calls):
    from claude_cost import compact, pricing
    _ramp_sessions(root, 3)
    conn = _ingest(tmp_path, root)
    with conn:
        conn.execute("DELETE FROM meta WHERE key IN ('compact_key', 'compact_analysis')")
    conn = _ingest(tmp_path, root)  # no transcript changes
    assert len(analyze_calls) == 2
    assert compact.stored(conn, compact.key(pricing.build_table(None), compact.MIN_SAMPLE, compact.STEP))
    QueryService(conn, "UTC").compact_thresholds()
    assert len(analyze_calls) == 2


def test_read_with_the_stored_key_does_not_analyze(root, service_for, analyze_calls):
    _ramp_sessions(root, 3)
    svc = service_for(root)
    assert len(analyze_calls) == 1  # ingest
    svc.compact_thresholds()
    svc.compact_thresholds()
    assert len(analyze_calls) == 1


def test_read_with_other_prices_equals_a_live_analysis_and_writes_nothing(root, tmp_path):
    from claude_cost import compact, pricing, store
    _ramp_sessions(root, 20)
    conn = _ingest(tmp_path, root)
    before = _meta(conn)
    table = pricing.build_table({"claude-opus-5-5": {"input": 9.0, "output": 40.0}})
    got = QueryService(conn, "UTC", price_table=table).compact_thresholds()
    assert got == compact.analyze(conn, table)
    assert got != QueryService(conn, "UTC").compact_thresholds()
    assert _meta(conn) == before


# claude-haiku-5-5: read $0.01/M, compaction (0.5 + 0.2)/M per post token; both x5 above a 100K
# prompt. Ramping 5K a request and compacting to 50K, T=90K compacts at 95K (flat, $0.035) for
# ~$0.0046 a request; T=100K compacts at 105K (tiered, $0.175) for ~$0.017; above it reads are x5.


def test_a_tiered_model_learns_a_threshold_that_keeps_compactions_under_the_tier(root, service_for):
    _ramp_sessions(root, 20, model="claude-haiku-5-5", post=50_000)
    [m] = service_for(root).compact_thresholds().models
    assert m.threshold == 90_000


def test_replay_reads_a_compacted_context_at_the_tier_it_drops_to():
    from claude_cost.compact import Rates, _Req, replay
    rates = Rates(1.0, 0.0, 0.0, tier_threshold=100_000, tier_mult=5.0)
    reqs = [_Req(f"m{i}", ("s", None), float(i), "m", c, rates) for i, c in enumerate([90_000, 150_000])]
    assert replay(reqs, 120_000, 10_000) == 90_000 + 10_000
    assert replay(reqs, 200_000, 10_000) == 90_000 + 150_000 * 5


def test_oversized_context_avoidable_is_reads_above_the_threshold_at_the_prompt_tier(root, service_for):
    _ramp_sessions(root, 20, model="claude-haiku-5-5", post=50_000)
    root.write_transcript("p", "big", [req(f"b{k}", f"2026-10-20T10:0{k}:00Z", model="claude-haiku-5-5",
                                           cache_read=600_000) for k in range(2)])
    f = {f.id: f for f in service_for(root).findings()}["oversized-context"]
    got = {r.message_id: r.avoidable for r in f.requests if r.session_id == "big"}
    excess = 600_000 * 0.05e-6 - 90_000 * 0.01e-6  # at T=90K the context is back under the tier
    # compacting the 600K context: summary output at the tier (x5), the 50K write flat
    assert got == {"b0": pytest.approx(excess - 50_000 * (0.5e-6 * 5 + 0.2e-6)), "b1": pytest.approx(excess)}


@pytest.mark.parametrize("kw, mult", [({"speed": "fast"}, 2.0), ({"inference_geo": "us"}, 1.1)])
def test_oversized_context_avoidable_pays_fast_mode_and_region(root, service_for, kw, mult):
    _ramp_sessions(root, 20)
    root.write_transcript("p", "big", [req(f"b{k}", f"2026-10-20T10:0{k}:00Z", cache_read=600_000, **kw)
                                       for k in range(2)])
    svc = service_for(root)
    t = svc.compact_thresholds().for_model("claude-opus-5-5").threshold
    f = {f.id: f for f in svc.findings()}["oversized-context"]
    got = {r.message_id: r.avoidable for r in f.requests if r.session_id == "big"}
    excess = (600_000 - t) * 0.2e-6 * mult
    assert got == {"b0": pytest.approx(excess - 0.28 * mult), "b1": pytest.approx(excess)}


# --- avoidable spend as a range (#104): Cold writes of the excess replace reads in the upper bound ---


def _big(root, reqs):
    _ramp_sessions(root, 20)
    root.write_transcript("p", "big", reqs)


def _oversized_big(service_for, root):
    svc = service_for(root)
    t = svc.compact_thresholds().for_model("claude-opus-5-5").threshold
    f = {f.id: f for f in svc.findings()}["oversized-context"]
    return t, f, {r.message_id: (r.avoidable, r.avoidable_high) for r in f.requests if r.session_id == "big"}


def _prices(model="claude-opus-5-5"):
    """$ per token (read, write_5m, write_1h) and the entry, from the price table the fixtures use."""
    p = pricing.find_price(model, date(2026, 10, 20))
    return (p.cache_read / 1e6, p.input * pricing.WRITE_5M_MULT / 1e6,
            p.input * pricing.WRITE_1H_MULT / 1e6, p)


def test_oversized_cold_write_upper_bound_swaps_the_excess_reads_for_its_write(root, service_for):
    # b1 comes back after 10 min (> 5m TTL) and rewrites 300K tokens of its 400K context
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=150_000),
                req("b1", "2026-10-20T10:10:00Z", cache_read=100_000, write_1h=300_000)])
    t, _, got = _oversized_big(service_for, root)
    read, _, w1h, _ = _prices()
    excess = 400_000 - t  # fewer than the 300K written, so all of it was rewritten
    assert excess == 270_000
    low1 = excess * read
    assert got["b1"] == (pytest.approx(low1), pytest.approx(low1 + excess * (w1h - read)))


def test_oversized_cold_write_excess_is_capped_at_the_tokens_written(root, service_for):
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=150_000),
                req("b1", "2026-10-20T10:10:00Z", cache_read=350_000, write_1h=50_000)])
    t, _, got = _oversized_big(service_for, root)
    read, _, w1h, _ = _prices()
    low1 = (400_000 - t) * read
    assert got["b1"] == (pytest.approx(low1), pytest.approx(low1 + 50_000 * (w1h - read)))


@pytest.mark.parametrize("w5, w1", [(300_000, 0), (100_000, 200_000)])
def test_oversized_cold_write_upper_bound_prices_5m_writes_and_a_5m_1h_mix(root, service_for, w5, w1):
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=150_000),
                req("b1", "2026-10-20T10:10:00Z", cache_read=100_000, write_5m=w5, write_1h=w1)])
    t, _, got = _oversized_big(service_for, root)
    read, w5m, w1h, _ = _prices()
    excess = 400_000 - t
    avg_write = (w5 * w5m + w1 * w1h) / (w5 + w1)
    low1 = excess * read
    assert got["b1"] == (pytest.approx(low1), pytest.approx(low1 + excess * (avg_write - read)))


@pytest.mark.parametrize("kw, mult", [({"speed": "fast"}, 2.0), ({"inference_geo": "us"}, 1.1)])
def test_oversized_cold_write_upper_bound_pays_fast_mode_and_region(root, service_for, kw, mult):
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=150_000, **kw),
                req("b1", "2026-10-20T10:10:00Z", cache_read=100_000, write_1h=300_000, **kw)])
    t, _, got = _oversized_big(service_for, root)
    read, _, w1h, _ = _prices()
    excess = 400_000 - t
    low1 = excess * read * mult
    assert got["b1"] == (pytest.approx(low1), pytest.approx(low1 + excess * (w1h - read) * mult))


def test_oversized_cold_write_upper_bound_pays_the_prompt_tier(root, service_for):
    model = "claude-haiku-5-5"
    _ramp_sessions(root, 20, model=model, post=50_000)
    root.write_transcript("p", "big", [req("b0", "2026-10-20T10:00:00Z", model=model, cache_read=150_000),
                                       req("b1", "2026-10-20T10:10:00Z", model=model, cache_read=50_000,
                                           write_1h=550_000)])
    svc = service_for(root)
    t = svc.compact_thresholds().for_model(model).threshold
    f = {f.id: f for f in svc.findings()}["oversized-context"]
    [b1] = [r for r in f.requests if r.message_id == "b1"]
    read, _, w1h, p = _prices(model)
    assert 600_000 > p.tier_threshold >= t  # the request is in the tier, its threshold is not
    excess = 600_000 - t
    low1 = 600_000 * read * p.tier_mult - t * read  # reads above T: all 600K at the tier, T flat
    # the Cold write was priced at the tier too: swap the tier read price for the tier write price
    assert (b1.avoidable, b1.avoidable_high) == (
        pytest.approx(low1), pytest.approx(low1 + excess * (w1h - read) * p.tier_mult))


def test_oversized_request_that_was_not_a_cold_write_has_upper_bound_equal_to_lower(root, service_for):
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=150_000),
                req("b1", "2026-10-20T10:01:00Z", cache_read=100_000, write_1h=300_000)])  # warm write
    _, _, got = _oversized_big(service_for, root)
    assert got["b1"][1] == pytest.approx(got["b1"][0])


def test_oversized_finding_upper_bound_is_the_sum_of_its_sessions_and_requests(root, service_for):
    # a row can be negative (the first one above T pays the compaction), so the clamps sit on
    # sessions and the finding: pick sessions whose totals are all positive, so they are plain sums
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=3_000_000),
                req("b1", "2026-10-20T10:10:00Z", cache_read=100_000, write_1h=300_000)])
    _, f, got = _oversized_big(service_for, root)
    assert all(s.avoidable > 0 for s in f.sessions)
    assert f.avoidable_high > f.avoidable
    assert f.avoidable == pytest.approx(sum(s.avoidable for s in f.sessions))
    assert f.avoidable_high == pytest.approx(sum(s.avoidable_high for s in f.sessions))
    [s] = [s for s in f.sessions if s.session_id == "big"]
    assert s.avoidable == pytest.approx(sum(l for l, _ in got.values()))
    assert s.avoidable_high == pytest.approx(sum(h for _, h in got.values()))


def test_a_request_that_is_a_cold_resume_and_oversized_counts_in_both_findings(root, service_for):
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=150_000),
                req("b1", "2026-10-20T11:30:00Z", cache_read=100_000, write_1h=300_000)])
    svc = service_for(root)
    t = svc.compact_thresholds().for_model("claude-opus-5-5").threshold
    read, _, w1h, _ = _prices()
    excess = 400_000 - t
    by_id = {f.id: f for f in svc.findings()}
    for fid in ("oversized-context", "cold-resume"):
        assert "b1" in {r.message_id for r in by_id[fid].requests}
    [over] = [r for r in by_id["oversized-context"].requests if r.message_id == "b1"]
    assert over.avoidable == pytest.approx(excess * read)
    assert over.avoidable_high == pytest.approx(excess * read + excess * (w1h - read))
    [cold] = [r for r in by_id["cold-resume"].requests if r.message_id == "b1"]
    assert cold.avoidable_high is None  # Cold resume is a single figure; only Oversized has a range


def test_oversized_formula_describes_the_upper_bound(root, service_for):
    _big(root, [req("b0", "2026-10-20T10:00:00Z", cache_read=150_000)])
    f = {f.id: f for f in service_for(root).findings()}["oversized-context"]
    assert "upper bound" in f.formula and "Cold write" in f.formula
