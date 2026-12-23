"""Session names on the pages: one query service per web request, names without costs (#289)."""
import pytest

from claude_cost import ingest, store
from claude_cost.query import QueryService
from claude_cost.session_filters import SessionFilters
from claude_cost.web import create_app

from conftest import NOW
from helpers import DataRoot, page_rows, req

M = 1_000_000  # output tokens: $20
KEY = r"PROJ-\d+"
PAGES = ["/", "/sessions", "/explore?session_name=plan", "/sessions?session_name=plan", "/spotlights/auto:PROJ-1",
         "/spotlights/triage", "/session/s-a"]


def _session(root: DataRoot, sid: str, title: str, hour: int = 1):
    root.write_transcript("p", sid, [req(f"m-{sid}", f"2026-10-30T{hour:02d}:00:00Z", output=M)], title=title)


@pytest.fixture
def two_roots(tmp_path):
    a, b = DataRoot(tmp_path / "a"), DataRoot(tmp_path / "b")
    _session(a, "s-a", "PROJ-1 plan", 1)
    _session(b, "s-b", "PROJ-1 build", 2)
    return a, b


class App:
    """The web app over `roots`, ingested; `services` are the query services made, `statements`
    the SQL they ran. `on_refresh`, when set, writes transcripts that the next stale page ingests."""

    def __init__(self, tmp_path, *roots: DataRoot):
        self.path, self.roots = tmp_path / "web.sqlite", roots
        self.services, self.statements, self.on_refresh = [], [], None
        self.ingest()
        infos = [type("Root", (), {"name": r.path.name, "path": r.path}) for r in roots]
        refresh = self.refresh
        self.client = create_app(self.service, lambda: NOW, refresh, roots=lambda: infos).test_client()

    def service(self, selected=None) -> QueryService:
        conn = store.connect(self.path)
        svc = QueryService(conn, "UTC", key_pattern=KEY,
                           roots=None if selected is None else [i.path for i in selected])
        conn.set_trace_callback(self.statements.append)
        self.services.append(svc)
        return svc

    def ingest(self):
        conn = store.connect(self.path)
        ingest.ingest(conn, [r.path for r in self.roots])
        conn.close()

    def refresh(self):
        if self.on_refresh:
            self.on_refresh()
            self.on_refresh = None
            self.ingest()

    def get(self, url: str) -> str:
        r = self.client.get(url)
        assert r.status_code == 200, r.get_data(as_text=True)
        return r.get_data(as_text=True)

    def stale(self):
        conn = store.connect(self.path)
        conn.execute("UPDATE meta SET value = '0' WHERE key = 'last_ingest_epoch'")
        conn.commit()
        conn.close()


@pytest.mark.parametrize("url", PAGES)
def test_a_page_uses_one_query_service_and_loads_the_names_at_most_once(tmp_path, two_roots, url):
    app = App(tmp_path, *two_roots)
    app.get(url)
    assert len(app.services) == 1
    assert sum("FROM session_meta" in s for s in app.statements) <= 1


def test_reading_the_names_works_out_no_costs(tmp_path, two_roots):
    app = App(tmp_path, *two_roots)
    assert app.service().session_labels() == {"s-a": "PROJ-1 plan", "s-b": "PROJ-1 build"}
    assert not [s for s in app.statements if "cost_" in s]


def test_only_sessions_with_a_request_in_the_selection_have_a_name(tmp_path, two_roots):
    a, b = two_roots
    app = App(tmp_path, a, b)
    selected = QueryService(store.connect(app.path), "UTC", roots=[b.path])
    assert selected.session_labels() == {"s-b": "PROJ-1 build"}
    filtered = QueryService(store.connect(app.path), "UTC", filters=SessionFilters(sessions=("s-a",)))
    assert filtered.session_labels() == {"s-a": "PROJ-1 plan"}


def test_names_come_oldest_session_first(tmp_path, root):
    _session(root, "s-z", "first", 1)
    _session(root, "s-a", "second", 2)
    app = App(tmp_path, root)
    assert list(app.service().session_labels()) == ["s-z", "s-a"]


@pytest.mark.parametrize("url", ["/", "/sessions"])
def test_a_page_load_that_ingests_shows_the_new_sessions(tmp_path, two_roots, url):
    a, b = two_roots
    app = App(tmp_path, a, b)
    app.get(url)
    app.on_refresh = lambda: _session(a, "s-new", "PROJ-1 fresh", 3)
    app.stale()
    html = app.get(url)
    assert "PROJ-1 fresh" in html
    assert "$60.00" in html  # three Sessions at $20


def test_a_filtered_explore_load_that_ingests_shows_the_new_session(tmp_path, two_roots):
    a, b = two_roots
    app = App(tmp_path, a, b)
    app.on_refresh = lambda: _session(a, "s-new", "PROJ-1 fresh", 3)
    app.stale()
    assert "$20.00" in app.get("/explore?session_name=fresh")


def test_a_page_load_that_ingests_shows_the_new_sessions_under_a_data_root_selection(tmp_path, two_roots):
    a, b = two_roots
    app = App(tmp_path, a, b)
    app.on_refresh = lambda: _session(a, "s-new", "PROJ-1 fresh", 3)
    app.stale()
    html = app.get("/sessions?root=a")
    assert "PROJ-1 fresh" in html and "PROJ-1 plan" in html and "PROJ-1 build" not in html
    assert "$40.00" in html and "$60.00" not in html


def test_a_changed_spotlight_shows_on_the_next_page(tmp_path, two_roots):
    app = App(tmp_path, *two_roots)
    url = "/spotlights/auto:PROJ-1"
    assert len(page_rows(app.get(url))["spotlight-sessions"]) == 2
    assert app.client.post(f"{url}/remove", data={"session": "s-b"}).status_code == 302
    html = app.get(url)
    assert [r[0] for r in page_rows(html)["spotlight-sessions"]] == ["PROJ-1 plan"]
    assert app.client.post(f"{url}/rename", data={"name": "Renamed"}).status_code == 302
    assert "Renamed" in app.get(url)


def test_a_changed_data_root_selection_shows_on_the_next_page(tmp_path, two_roots):
    app = App(tmp_path, *two_roots)
    assert "PROJ-1 build" in app.get("/sessions")
    html = app.get("/sessions?root=a")
    assert "PROJ-1 plan" in html and "PROJ-1 build" not in html


def test_one_service_shows_a_spotlight_change_made_through_it(tmp_path, two_roots):
    svc = App(tmp_path, *two_roots).service()
    assert [s.session_id for s in svc.spotlight("auto:PROJ-1").sessions] == ["s-a", "s-b"]
    svc.remove_session("auto:PROJ-1", "s-b")
    assert [s.session_id for s in svc.spotlight("auto:PROJ-1").sessions] == ["s-a"]
