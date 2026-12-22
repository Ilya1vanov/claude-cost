"""Seam: Project display names, through the query service and the dashboard page."""
import pytest

from claude_cost import cli, ingest, store
from claude_cost.query import QueryService
from claude_cost.web import create_app

from conftest import NOW
from helpers import req


def _names(root, service_for, projects: dict[str, str | None]):
    for i, (key, cwd) in enumerate(projects.items()):
        root.write_transcript(key, f"s{i}", [req(f"m{i}", "2026-10-29T10:00:00Z", output=1000)],
                              cwd=cwd)
    return service_for(root).project_names()


def test_plain_project_shows_last_path_component(root, service_for):
    n = _names(root, service_for, {"-Users-me-code-shop": "/Users/me/code/shop"})
    assert n["-Users-me-code-shop"] == "shop"


def test_same_folder_name_shows_parent_and_name(root, service_for):
    n = _names(root, service_for, {"-a-work-api": "/a/work/api", "-a-play-api": "/a/play/api",
                                   "-a-shop": "/a/shop"})
    assert n["-a-work-api"] == "work/api" and n["-a-play-api"] == "play/api"
    assert n["-a-shop"] == "shop"


def test_worktree_shows_repo_and_worktree_name(root, service_for):
    n = _names(root, service_for, {"-a-shop": "/a/shop",
                                   "-a-shop--claude-worktrees-fix": "/a/shop/.claude/worktrees/fix"})
    assert n["-a-shop"] == "shop"
    assert n["-a-shop--claude-worktrees-fix"] == "shop (fix)"


def test_a_plain_folder_named_worktrees_is_not_a_worktree(root, service_for):
    n = _names(root, service_for, {"-a": "/Users/me/worktrees/myrepo"})
    assert n["-a"] == "myrepo"


def test_collisions_extend_with_more_parents_until_unique(root, service_for):
    n = _names(root, service_for, {"-a": "/a/work/x/api", "-b": "/a/play/x/api", "-c": "/a/shop"})
    assert n["-a"] == "work/x/api" and n["-b"] == "play/x/api" and n["-c"] == "shop"


def test_project_without_working_directory_shows_raw_key(root, service_for):
    n = _names(root, service_for, {"-a-mystery": None})
    assert n["-a-mystery"] == "-a-mystery"


def test_dashboard_top_projects_show_display_name(root, configure):
    root.write_transcript("-Users-me-code-shop", "s1",
                          [req("m1", "2026-10-29T10:00:00Z", output=1_000_000)],
                          cwd="/Users/me/code/shop")
    cfg = cli.load_config(configure(root))

    def factory():
        conn = store.connect(cfg.store_path)
        ingest.ingest(conn, cfg.data_roots)
        return QueryService(conn, cfg.timezone)
    html = create_app(factory, lambda: NOW).test_client().get("/?period=last7").get_data(as_text=True)
    top = html[html.index("Top projects"):]
    assert "<td>shop</td>" in top and "-Users-me-code-shop" not in top


def test_a_project_takes_the_folder_its_key_encodes_over_an_earlier_cwd(root, service_for):
    """A transcript filed under a worktree can start in the main repo."""
    for n, (key, stem, cwd) in enumerate([("-w-repo", "s1", "/w/repo"),
                                          ("-w-repo--claude-worktrees-fix", "s2", "/w/repo"),
                                          ("-w-repo--claude-worktrees-fix", "s3", "/w/repo/.claude/worktrees/fix")]):
        root.write_transcript(key, stem, [req(f"m{n}", "2026-10-30T01:00:00Z", output=1)], cwd=cwd)
    svc = service_for(root)
    assert svc.project_names() == {"-w-repo": "repo", "-w-repo--claude-worktrees-fix": "repo (fix)"}
    assert svc.project_paths()["-w-repo--claude-worktrees-fix"] == "/w/repo/.claude/worktrees/fix"


@pytest.mark.parametrize("folders,names", [
    (["/sub"], ["shop (fix)"]),
    (["", "/sub"], ["shop (fix)", "shop (fix)/sub"]),
    (["/a", "/b"], ["shop (fix)/a", "shop (fix)/b"]),
])
def test_a_folder_inside_a_worktree_is_named_only_to_tell_it_apart(root, service_for, folders, names):
    cwds = ["/w/shop/.claude/worktrees/fix" + f for f in folders]
    keys = [c.replace("/", "-").replace(".", "-") for c in cwds]
    assert _names(root, service_for, dict(zip(keys, cwds))) == dict(zip(keys, names))
