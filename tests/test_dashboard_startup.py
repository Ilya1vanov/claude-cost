"""Seam: the Dashboard's Startup context page, through the Flask test client (#208)."""
import io
import json
import re

import pytest

from claude_cost import cli, ingest, store
from claude_cost.query import QueryService
from claude_cost.web import create_app

from conftest import NOW
from helpers import deferred_tools_line, instructions_line, mcp_listing_line, prompt_snapshot_line, req

D = "2026-10-29T10:0{}:00Z"  # in this week


def _client(root, configure):
    cfg = cli.load_config(configure(root))

    def factory():
        conn = store.connect(cfg.store_path)
        ingest.ingest(conn, cfg.data_roots)
        return QueryService(conn, cfg.timezone)
    return create_app(factory, lambda: NOW).test_client()


def _tool(server, name):
    return {"name": f"mcp__{server}__{name}", "description": "d" * 400, "server": server}


@pytest.fixture
def html(root, configure):
    """One main session starting with a system prompt, two built-in tools, an MCP server with two
    tools, and one Subagent starting with a smaller system prompt."""
    tools = [{"name": "Bash", "description": "b" * 5_000}, {"name": "Read", "description": "r" * 100},
             _tool("gh", "search"), _tool("gh", "open")]
    reqs = [req("m1", D.format(1), write_5m=12_000, output=1_000), req("m2", D.format(2), cache_read=12_000, input=50)]
    root.write_transcript("p", "s1", reqs, extra_lines=[
        prompt_snapshot_line(D.format(0), system=("x" * 28_000,), tools=tools),
        mcp_listing_line(D.format(0), {"gh": "i" * 280})])
    root.write_subagent_transcript(
        "p", "s1", "a1", [req("m3", D.format(3), write_5m=6_000)], meta={"agentType": "Explore"},
        extra_lines=[prompt_snapshot_line(D.format(0), system=("x" * 14_000,))])
    return _client(root, configure).get("/startup?period=week").get_data(as_text=True)


def _row(html, kind, name):
    return re.search(rf'<tr class="item"[^>]*data-kind="{kind}" data-name="{name}".*?</tr>', html, re.S).group(0)


def test_the_page_is_in_the_main_navigation(html):
    nav = re.search(r'<nav id="site-nav">.*?</nav>', html, re.S).group(0)
    assert re.search(r'<a href="/startup[^"]*"[^>]*aria-current="page"[^>]*>Startup context</a>', nav)


def test_cards_show_median_tokens_cost_and_share_for_main_sessions_and_subagents(html):
    main = re.search(r'<section class="card" id="startup-main">.*?</section>', html, re.S).group(0)
    sub = re.search(r'<section class="card" id="startup-subagent">.*?</section>', html, re.S).group(0)
    assert "~5.0k" in sub and "tokens per start" in sub  # 14_000 characters at 2.8 per token
    for card in (main, sub):  # the share is cost over spend: an estimate too
        assert re.search(r"~\$\d+\.\d\d", card)
        assert re.search(r'Share of spend</div><div class="value">~\d+\.\d%</div>', card)
        assert "of all spend in this period" in card
    assert "~5.0k" not in main


def test_the_table_has_the_cli_columns_and_every_column_sorts(html):
    table = re.search(r'<table id="startup-items">.*?</table>', html, re.S).group(0)
    head = re.search(r"<tr>.*?</tr>", table, re.S).group(0)
    for key, label in [("kind", "Kind"), ("name", "Item"), ("tokens", "Tokens per start"), ("cost", "Cost"),
                       ("main", "Main sessions"), ("subagent", "Subagents"), ("loaded", "Loaded"),
                       ("used", "Used"), ("uses", "Uses"), ("last", "Last loaded")]:
        assert re.search(rf'<a class="sort" href="[^"]*sort=-?{key}[^"]*">{label}', head), key


def test_default_order_is_costliest_first_and_ties_keep_a_fixed_order(html, root, configure):
    names = re.findall(r'<tr class="item"[^>]*data-name="([^"]+)"', html)
    assert names[0] == "system prompt"
    client = _client(root, configure)
    for sort in ("uses", "-uses"):  # Bash and Read are both unused: they tie
        page = client.get(f"/startup?period=week&sort={sort}").get_data(as_text=True)
        tools = [n for k, n in re.findall(r'<tr class="item"[^>]*data-kind="(\w+)" data-name="([^"]+)"', page)
                 if k == "tool"]
        assert tools == ["Bash", "Read"], sort


def test_an_unknown_sort_is_a_bad_request(root, configure, html):
    assert _client(root, configure).get("/startup?sort=bogus").status_code == 400


def test_hovering_a_tokens_figure_shows_minimum_and_maximum_and_focus_does_too(html):
    cell = re.search(r'<td class="num tokens">(.*?)</td>', _row(html, "system", "system prompt"), re.S).group(1)
    assert 'data-tip="' in cell and "minimum" in cell and "maximum" in cell
    assert 'tabindex="0"' in cell and "~7.5k" in cell  # the median of 5.0k and 10.0k
    assert "minimum ~5.0k, maximum ~10.0k" in cell


def test_an_mcp_server_row_expands_to_its_tools(html):
    row = _row(html, "mcp", "gh")
    assert re.search(r'<button[^>]*aria-expanded="false"[^>]*aria-controls="tools-mcp-gh-1 tools-mcp-gh-2"', row)
    tools = re.findall(r'<tr class="tool"[^>]*data-server="gh"[^>]* hidden[^>]*>.*?</tr>', html, re.S)
    assert len(tools) == 2 and "search" in tools[0] + tools[1] and "open" in tools[0] + tools[1]
    assert 'id="tools-mcp-gh-1"' in tools[0]
    assert "tools-" not in _row(html, "system", "system prompt")


def test_the_last_row_is_unaccounted_tokens(html):
    rows = re.findall(r"<tr[ >].*?</tr>", re.search(r'<table id="startup-items">.*?</table>', html, re.S).group(0), re.S)
    assert 'id="unaccounted"' in rows[-1] and "Unaccounted tokens" in rows[-1]
    assert re.search(r"~[\d.]+k?", rows[-1])


def test_estimates_have_a_leading_tilde_and_a_tooltip_says_why(html):
    row = _row(html, "system", "system prompt")
    assert re.search(r'<td class="num cost">~\$\d', row)
    assert 'class="info"' in html and "estimate" in html.lower()
    assert re.search(r'<td class="num">—</td>', row)  # used and uses cannot be seen for the system prompt


def test_an_empty_period_shows_an_empty_state(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-09-01T10:00:00Z")])
    page = _client(root, configure).get("/startup?period=week").get_data(as_text=True)
    assert "No startup items in this period" in page


def test_the_period_and_a_root_selection_apply(html, root, configure):
    client = _client(root, configure)
    assert client.get("/startup?period=bogus").status_code == 400
    assert client.get("/startup?period=custom&start=2026-10-26&end=2026-10-30").status_code == 200
    assert "system prompt" not in client.get("/startup?period=custom&start=2026-09-01&end=2026-09-02").get_data(as_text=True)


def test_figures_equal_the_cli_report_for_the_same_period(html, root, configure):
    out = io.StringIO()
    cli.main(["startup", "list", "--period", "week", "--json"], env=configure(root), now=NOW, out=out, err=io.StringIO())
    data = json.loads(out.getvalue())
    system = next(i for i in data["items"] if i["name"] == "system prompt")
    row = _row(html, "system", "system prompt")
    assert f"~${system['est_cost']:.2f}" in row
    assert f"~{system['est_tokens'] / 1000:.1f}k" in row


@pytest.mark.parametrize("query", ["period=bogus", "sort=zzz", "period=custom&start=x",
                                   "period=custom&start=2026-10-29&end=2026-10-01"])
def test_a_bad_query_is_rejected_before_any_ingest(root, configure, query):
    cfg = cli.load_config(configure(root))
    calls = []
    client = create_app(lambda: QueryService(store.connect(cfg.store_path), cfg.timezone), lambda: NOW,
                        refresh=lambda: calls.append(1)).test_client()
    assert client.get(f"/startup?{query}").status_code == 400
    assert not calls


def test_the_share_card_says_what_it_is_a_share_of_once(html):
    card = re.search(r'id="startup-main".*?</section>', html, re.S).group(0)
    assert len(re.findall(r"[\d.]+%", card)) == 1


def test_an_instruction_path_is_cut_at_its_start(root, configure):
    root.write_transcript("p", "s1", [req("m1", D.format(1), write_5m=12_000)],
                          extra_lines=[instructions_line(D.format(0), {"/repo/CLAUDE.md": "x" * 280})])
    html = _client(root, configure).get("/startup?period=week").get_data(as_text=True)
    assert '<span class="path"><bdi>/repo/CLAUDE.md</bdi></span>' in html
