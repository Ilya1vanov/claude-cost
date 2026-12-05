"""Seam 2: the Dashboard's Top extensions card and the card order, through the Flask test client (#164)."""
import re
from pathlib import Path

from claude_cost import cli, ingest, store
from claude_cost.query import QueryService
from claude_cost.web import create_app

from conftest import NOW
from helpers import req

M = 1_000_000  # claude-opus-5-5 output: $20 per M
D = "2026-10-29T"  # in this week


def _html(root, configure, query="?period=week"):
    cfg = cli.load_config(configure(root))

    def factory():
        conn = store.connect(cfg.store_path)
        ingest.ingest(conn, cfg.data_roots)
        return QueryService(conn, cfg.timezone)
    return create_app(factory, lambda: NOW).test_client().get("/" + query).get_data(as_text=True)


def _card(html):
    return re.search(r'<section class="card" id="top-extensions">.*?</section>', html, re.S).group(0)


def _agent(root, agent_id, reqs, agent_type):
    root.write_subagent_transcript("p", "s1", agent_id, reqs, meta={"agentType": agent_type})


def test_top_extensions_card_lists_costliest_extensions_with_kind_badge_and_columns(root, configure):
    root.write_transcript("p", "s1", [
        req("a", D + "10:00:00Z", output=M, skills=("big",), attribution_skill="big"),
        req("b", D + "10:01:00Z", output=M, skills=("big",), attribution_skill="big"),
        req("c", D + "10:02:00Z", output=M, skills=("small",), attribution_skill="small"),
        req("d", D + "10:03:00Z", output=M)])
    _agent(root, "a1", [req("e", D + "10:04:00Z", output=M)], "Explore")
    card = _card(_html(root, configure))
    for head in ("Extension", "Cost", "Share", "Invocations", "Avg / invocation"):
        assert head in card
    assert card.index("big") < card.index("small")
    assert "(none)" not in card and "no skill" not in card
    big = re.search(r"<tr>\s*<td class=\"rank\">1</td>.*?</tr>", card, re.S).group(0)
    assert '<span class="badge skill">skill</span> big' in big
    assert "$40.00" in big and "$20.00" in big
    assert '<span class="badge agent">agent</span> Explore' in card


def test_top_extensions_card_shows_a_dash_for_a_missing_average(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M, attribution_skill="x")])
    card = _card(_html(root, configure))
    assert "—" in card and "n/a" not in card


def test_top_extensions_card_shows_at_most_ten_rows(root, configure):
    root.write_transcript("p", "s1", [
        req(f"m{i}", D + f"10:{i:02d}:00Z", output=M, attribution_skill=f"sk{i:02d}") for i in range(12)])
    card = _card(_html(root, configure))
    assert card.count('<td class="rank">') == 10


def test_top_extensions_card_has_no_none_row_without_spend(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M)])
    card = _card(_html(root, configure))
    assert '<td class="rank">' not in card
    assert "(none)" not in card


def test_top_extensions_card_names_are_ellipsised_and_titled_in_full(root, configure):
    name = "plugin:" + "very-long-extension-name-" * 4
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M, attribution_skill=name)])
    card = _card(_html(root, configure))
    assert f'<td class="name-cell" title="{name}">' in card
    assert "wrap-head" in card


def test_top_extensions_header_tooltip_explains_overlap_and_the_mcp_estimate(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M, attribution_skill="x")])
    card = _card(_html(root, configure))
    tip = re.search(r'class="info" data-tip="([^"]*)"', card).group(1)
    assert "more than total spend" in tip
    assert "skill, an agent and an MCP server" in tip
    assert "estimate" in tip and "result size" in tip


def test_all_extensions_link_opens_explore_grouped_by_extension_for_the_period(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M, attribution_skill="x")])
    card = _card(_html(root, configure))
    assert re.search(r'<a href="/explore\?group=extension&amp;date=2026-10-26\.\.2026-10-30">All extensions</a>', card)


def test_all_extensions_link_carries_a_custom_period(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M, attribution_skill="x")])
    html = _html(root, configure, "?period=custom&start=2026-10-01&end=2026-10-15")
    assert "date=2026-10-01..2026-10-15" in _card(html)


def test_content_container_is_1450px_wide_on_every_page():
    css = (Path(__file__).parent.parent / "src/claude_cost/static/app.css").read_text()
    assert re.search(r"\.wrap \{ max-width: 1450px;", css)
    assert "1200px" not in css


def test_cards_below_parallel_sessions_render_in_the_new_order(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M, attribution_skill="x")])
    html = _html(root, configure)
    heads = ["Parallel sessions", "<h2>Top extensions", "Top findings", "Top sessions", "Top projects",
             "Cost components", "<h2>Cache</h2>", "Top Spotlights"]
    positions = [html.index(f"<h2>{h}</h2>" if not h.startswith("<") else h) for h in heads]
    assert positions == sorted(positions)


def test_top_spotlights_sits_alone_at_half_width_on_the_last_row(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M)])
    html = _html(root, configure)
    assert re.search(r'<div class="grid grid-half">\s*<section class="card">\s*<div class="card-head"><h2>Top Spotlights',
                     html)


def test_top_extensions_card_has_an_empty_state(root, configure):
    root.write_transcript("p", "s1", [req("a", D + "10:00:00Z", output=M)])
    assert "No extension spend in this period" in _card(_html(root, configure))
