"""Dashboard header: the Data root multi-select, and the `root` parameter scoping every page."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from claude_cost import ingest, store
from claude_cost.query import QueryService
from claude_cost.roots import Account, DataRootInfo
from claude_cost.web import create_app
from conftest import NOW
from helpers import DataRoot, req

M = 1_000_000
DAY = "from=2026-10-30&to=2026-10-30"


def make_client(tmp_path, infos):
    """A dashboard over the given Data roots, ingested into one temp store."""
    conn = store.connect(tmp_path / "web.sqlite")
    ingest.ingest(conn, [i.path for i in infos])
    conn.close()

    def factory(selected=None):
        scope = None if selected is None or len(selected) == len(infos) else [r.path for r in selected]
        return QueryService(store.connect(tmp_path / "web.sqlite", schema=False), "UTC", roots=scope)
    return create_app(factory, lambda: NOW, roots=lambda: infos).test_client()


@pytest.fixture
def client(tmp_path):
    """Two Data roots: "alpha" holds session s-alpha, "beta" holds s-beta."""
    a, b = DataRoot(tmp_path / "alpha"), DataRoot(tmp_path / "beta")
    a.write_transcript("pa", "s-alpha", [req("m1", "2026-10-30T01:00:00Z", output=M)])
    b.write_transcript("pb", "s-beta", [req("m2", "2026-10-30T02:00:00Z", output=M)])
    return make_client(tmp_path, [DataRootInfo(a.path, "alpha", Account("me@example.com")),
                                  DataRootInfo(b.path, "beta")])


def page(client, url):
    r = client.get(url)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def inputs(html):
    """name -> attribute text of each root checkbox in the header panel."""
    return dict(re.findall(r'<input[^>]*data-root="([^"]+)"([^>]*)>', html))


def test_no_root_parameter_counts_every_root(client):
    html = page(client, f"/sessions?{DAY}")
    assert "s-alpha" in html and "s-beta" in html


def test_root_parameter_shows_only_the_selected_roots(client):
    html = page(client, f"/sessions?{DAY}&root=beta")
    assert "s-beta" in html and "s-alpha" not in html
    both = page(client, f"/sessions?{DAY}&root=alpha&root=beta")
    assert "s-alpha" in both and "s-beta" in both


def test_unknown_root_names_are_ignored(client):
    html = page(client, f"/sessions?{DAY}&root=gone&root=alpha")
    assert "s-alpha" in html and "s-beta" not in html
    every = page(client, f"/sessions?{DAY}&root=gone")
    assert "s-alpha" in every and "s-beta" in every


def test_header_lists_every_root_with_account_and_path(client, tmp_path):
    html = page(client, "/")
    panel = html[html.index('id="root-select"'):]
    assert panel.index("alpha") < panel.index("beta")
    assert "me@example.com" in panel and "account unknown" in panel
    assert str(tmp_path / "alpha") in panel and str(tmp_path / "beta") in panel


def test_header_checks_the_selected_roots_and_labels_the_button(client):
    html = page(client, "/")
    assert all("checked" in rest for rest in inputs(html).values())
    assert ">All roots<" in html and "Select all" not in html
    html = page(client, "/?root=beta")
    boxes = inputs(html)
    assert {n: "checked" in rest for n, rest in boxes.items()} == {"alpha": False, "beta": True}
    assert ">beta<" in html and "Select all" in html
    assert "disabled" in boxes["beta"]  # the last selected root cannot be unchecked


def test_links_keep_the_selection(client):
    html = page(client, "/?root=beta")
    nav = html[html.index('<nav id="site-nav">'):html.index("</nav>")]
    assert nav.count("root=beta") == 7
    assert "root=" not in page(client, "/").split("</nav>")[0]  # no selection in the URL: links stay clean


def test_refresh_returns_to_the_dashboard_with_the_selection(client):
    assert client.post("/refresh?root=beta").headers["Location"].endswith("root=beta")


def test_a_single_root_still_shows_its_name(tmp_path):
    solo = DataRoot(tmp_path / "solo")
    solo.write_transcript("p", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M)])
    html = page(make_client(tmp_path, [DataRootInfo(solo.path, "solo")]), "/")
    assert ">solo<" in html and "disabled" in inputs(html)["solo"]


def test_breakdown_project_tooltip_names_roots_not_paths(tmp_path):
    a, b = DataRoot(tmp_path / "alpha"), DataRoot(tmp_path / "beta")
    a.write_transcript("shared", "s1", [req("m1", "2026-10-30T01:00:00Z", output=M)])
    b.write_transcript("shared", "s2", [req("m2", "2026-10-30T02:00:00Z", output=M)])
    html = page(make_client(tmp_path, [DataRootInfo(a.path, "alpha"), DataRootInfo(b.path, "beta")]),
                f"/breakdowns?group=project&{DAY}")
    title = re.search(r'class="root-split" title="([^"]*)"', html).group(1)
    assert "alpha: $" in title and "beta: $" in title and str(tmp_path) not in title


STATIC = Path(__file__).parent.parent / "src" / "claude_cost" / "static"


def test_base_urls_handed_to_scripts_keep_the_root_and_scripts_extend_them_safely(client):
    """With a subset selected, the URLs the page hands to its scripts already carry `?root=`, so the
    scripts must add parameters with URL/URLSearchParams, never by appending "?" to the base."""
    html = page(client, f"/?{DAY}&root=beta")
    for attr in ("data-costs", "data-apply"):
        assert re.search(rf'{attr}="[^"]*\?root=beta"', html), attr
    assert re.search(r'data-options-url="[^"]*\?root=beta"', page(client, f"/sessions?{DAY}&root=beta"))
    assert re.search(r'data-search-url="[^"]*\?root=beta"', page(client, f"/spotlights?{DAY}&root=beta"))
    for js in ("range_calendar.js", "period_popover.js", "filters.js", "picker.js"):
        src = (STATIC / js).read_text()
        assert not re.search(r'(Url|apply|searchUrl)\s*\+\s*"\?', src), js
        assert "new URL(" in src, js


@pytest.mark.parametrize("url", ["/breakdowns", "/compare", "/findings", "/spotlights", "/spotlights/compare",
                                 "/?period=last7"])
def test_get_forms_carry_the_root_selection(client, url):
    """A browser replaces the query of a GET form's action with its fields, so the roots ride as hidden inputs."""
    sep = "&" if "?" in url else "?"
    html = page(client, f"{url}{sep}root=beta")
    forms = re.findall(r'<form method="get".*?</form>', html, re.S)
    assert forms
    assert all('<input type="hidden" name="root" value="beta">' in f for f in forms)
    both = page(client, f"{url}{sep}root=alpha&root=beta")  # every root: nothing to carry
    assert not any('name="root"' in f for f in re.findall(r'<form method="get".*?</form>', both, re.S))
