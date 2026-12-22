"""Seam: an Explore row and its "sessions" link, through the Flask test client (#250). The findings are
judged over the view's Date filter days, so the link keeps those days when it narrows the Date filter to
the row's day. NOW is 2026-10-30."""
import html
import re
from urllib.parse import parse_qs, urlsplit

import pytest

from claude_cost.explore import ExploreSpec
from claude_cost.web import create_app

from conftest import NOW
from helpers import req, skill_listing_line
from test_drains_default_period import load, use

TITLE = "Unused startup item"
LAST7 = "2026-10-24..2026-10-30"


@pytest.fixture
def client(root, service_for):
    def _client():
        return create_app(lambda: service_for(root), lambda: NOW).test_client()
    return _client


def get(client, url, **query):
    response = client.get(url, query_string=query or None)
    assert response.status_code == 200, url
    return response.get_data(as_text=True)


def total(page):
    cost, requests = re.search(r"Total <strong>\$([\d.]+)</strong> across (\d+) requests", page).groups()
    return cost, int(requests)


def rows(page):
    """value -> ((cost, requests), its sessions URL) of a Breakdown page."""
    out = {}
    for row in re.findall(r"<tr><td>(.*?)</tr>", page, re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.split(r"</td>", row)]
        link = re.search(r'href="(/sessions\?[^"]*)"', row)
        out[cells[0]] = ((cells[1].lstrip("~$"), int(cells[2])), html.unescape(link[1]))
    return out


def links(page, pattern):
    return [html.unescape(u) for u in re.findall(pattern, page)]


def params(url):
    return parse_qs(urlsplit(url).query)


def agree(client, **query):
    """Every row of the Breakdown and its sessions link show the same total."""
    found = rows(get(client, "/explore", **query))
    assert found
    for value, (figures, url) in found.items():
        assert total(get(client, url)) == figures, (value, url)
    return found


@pytest.fixture
def old_use(root):
    """`tdd` is loaded on 10-24 and was last used on 09-28: unused over 10-24..10-30, though not
    over 10-24 alone, whose 30 days start before the use."""
    load(root, "2026-10-24T10:00:00Z")
    use(root, "2026-09-28T10:00:00Z")


@pytest.mark.parametrize("date", [LAST7, "last-7"])
def test_a_date_row_and_its_sessions_link_agree(old_use, client, date):
    found = agree(client(), group="date", date=date, drain=TITLE)
    assert found["2026-10-24"][0][1] == 1


def test_dates_with_a_gap_agree(old_use, root, client):
    load(root, "2026-10-10T10:00:00Z", "early")
    found = agree(client(), group="date", date=["2026-10-10", "2026-10-24..2026-10-30"], drain=TITLE)
    assert set(found) == {"2026-10-10", "2026-10-24"}


def test_a_date_row_without_a_date_filter_stays_judged_over_all_time(root, client):
    """`tdd` was used long ago, so only `review` is unused; a day alone would call both unused."""
    use(root, "2026-08-01T10:00:00Z")
    load(root)
    root.write_transcript("q", "never", [req("never-1", "2026-10-28T11:00:00Z", write_1h=50_000)],
                          extra_lines=[skill_listing_line("2026-10-28T11:00:00Z", {"review": "r" * 9_000})])
    found = agree(client(), group="date", drain=TITLE)
    assert found["2026-10-28"][0][1] == 1


def test_other_groupings_agree(old_use, client):
    c = client()
    for group in ("model", "project", "drain"):
        agree(c, group=group, date=LAST7, drain=TITLE)


def test_the_sessions_page_keeps_the_window(old_use, client):
    c = client()
    (figures, url), = agree(c, group="date", date=LAST7, drain=TITLE).values()
    page = get(c, url)
    sort, = [u for u in links(page, r'href="(/sessions\?[^"]*)"') if "sort=project" in u]
    csv, = links(page, r'href="(/sessions\.csv\?[^"]*)"')
    assert total(get(c, sort)) == figures
    assert "load" in get(c, csv)
    unfiltered, = [u for u in links(page, r'class="chip-x" href="([^"]*)"') if "drain" not in params(u)]
    assert params(unfiltered)["judged"] == [LAST7]  # for the Drain filter put back
    assert total(get(c, unfiltered + "&drain=" + TITLE)) == figures


def test_removing_the_date_chip_forgets_the_window(old_use, client):
    c = client()
    (_, url), = agree(c, group="date", date=LAST7, drain=TITLE).values()
    undated, = [u for u in links(get(c, url), r'class="chip-x" href="([^"]*)"') if "date" not in params(u)]
    assert "judged" not in params(undated)


def test_the_date_options_judge_over_the_date_filter(old_use, service_for, root):
    svc = service_for(root)
    spec = ExploreSpec("date", {"date": ("2026-10-24",), "drain": (TITLE,)}, judged=(LAST7,))
    assert [o.value for o in svc.filter_options(spec, "date") if o.count] == ["2026-10-24"]
    spec = ExploreSpec("date", {"date": (LAST7,), "drain": (TITLE,)})
    assert [o.value for o in svc.filter_options(spec, "date") if o.count] == ["2026-10-24"]


def test_a_date_link_without_a_finding_filter_carries_no_window(old_use, client):
    found = agree(client(), group="date", date=LAST7)
    assert "judged" not in params(found["2026-10-24"][1])


def test_the_startup_item_grouping_is_stored_per_window(old_use, client):
    c = client()
    for judged, requests in ((LAST7, 1), ("all", 0), (LAST7, 1)):
        page = get(c, "/explore", group="startup_item", date="2026-10-24", drain=TITLE, judged=judged)
        assert total(page)[1] == requests, judged


def test_a_date_chosen_in_the_popover_drops_the_window(old_use, client):
    """No JavaScript runs here, so this reads the popover's Apply: it must not keep a stale window."""
    assert 'if (st.dim.key === "date") params.delete("judged");' in get(client(), "/static/filters.js")
