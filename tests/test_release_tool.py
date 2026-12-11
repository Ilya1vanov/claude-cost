"""scripts/release.py: `notes` and `stage` (#190), run as a command against a throwaway git repo."""
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parent.parent / "scripts" / "release.py"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
       "-c", "tag.gpgsign=false"]


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    class Repo:
        root = tmp_path

        def commit(self, message):
            subprocess.run([*GIT, "commit", "-q", "--allow-empty", "-m", message],
                           cwd=tmp_path, check=True)

        def tag(self, name):
            subprocess.run([*GIT, "tag", name], cwd=tmp_path, check=True)

        def changelog(self, text):
            (tmp_path / "CHANGELOG.md").write_text(text)

        def sha(self):
            return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True,
                                  capture_output=True, text=True).stdout.strip()

        def run(self, *args):
            return subprocess.run([sys.executable, str(TOOL), *args], cwd=tmp_path,
                                  capture_output=True, text=True)

    (tmp_path / "scripts" / "git-standards").mkdir(parents=True)
    (tmp_path / "scripts" / "git-standards" / "changelog.sh").symlink_to(CHANGELOG_SH)
    return Repo()


def released(repo, version, *messages):
    repo.commit(f"release: claude-cost v{version}")
    repo.tag(f"v{version}")
    for message in messages:
        repo.commit(message)


CHANGELOG = """# Changelog

## [Unreleased]

## [0.8.0] - 2026-12-10

### Added

- Eight.

## [0.7.1] - 2026-12-09

### Fixed

- Seven one.

## [0.7.0] - 2026-12-01

- Last one.
"""


@pytest.mark.parametrize("version, body", [
    ("0.8.0", "### Added\n\n- Eight."),
    ("0.7.1", "### Fixed\n\n- Seven one."),
    ("0.7.0", "- Last one."),
])
def test_notes_prints_the_section_body(repo, version, body):
    repo.changelog(CHANGELOG)
    done = repo.run("notes", version)
    assert (done.returncode, done.stdout) == (0, body + "\n")


def test_notes_missing_section_fails_with_one_line_error(repo):
    repo.changelog(CHANGELOG)
    done = repo.run("notes", "0.9.0")
    assert done.returncode == 1 and done.stdout == ""
    assert len(done.stderr.strip().splitlines()) == 1 and "0.9.0" in done.stderr


def test_notes_does_not_match_a_version_prefix(repo):
    repo.changelog(CHANGELOG)
    assert repo.run("notes", "0.7").returncode == 2


def test_notes_without_changelog_fails(repo):
    assert repo.run("notes", "0.8.0").returncode == 1


def test_bad_usage_exits_2(repo):
    assert repo.run().returncode == 2
    assert repo.run("notes").returncode == 2
    assert repo.run("notes", "v1").returncode == 2


def test_stage_full_when_tip_is_not_a_release_commit(repo):
    released(repo, "0.7.0", "fix: a")
    assert repo.run("stage").stdout == "full\n"


def test_stage_full_when_the_release_commit_is_tagged_and_a_commit_follows(repo):
    released(repo, "0.7.0", "fix: a")
    assert repo.run("stage").stdout == "full\n"


def test_stage_resumes_at_tag_for_an_untagged_release_commit_below_the_tip(repo):
    released(repo, "0.7.0", "fix: a")
    repo.commit("release: claude-cost v0.7.1")
    sha = repo.sha()
    repo.commit("fix: b")
    assert repo.run("stage").stdout == f"tag 0.7.1 {sha}\n"


def test_stage_ignores_a_tagged_release_commit_below_the_tip(repo):
    repo.commit("release: claude-cost v0.7.1")
    repo.tag("v0.7.1")
    repo.commit("fix: b")
    assert repo.run("stage").stdout == "full\n"


def test_stage_full_with_no_commits_at_all(repo):
    assert repo.run("stage").stdout == "full\n"


def test_stage_tag_when_release_commit_is_untagged(repo):
    repo.commit("release: claude-cost v0.7.1")
    assert repo.run("stage").stdout == f"tag 0.7.1 {repo.sha()}\n"


def test_stage_publish_when_tagged_without_github_release(repo):
    repo.commit("release: claude-cost v0.7.1")
    repo.tag("v0.7.1")
    assert repo.run("stage").stdout == f"publish 0.7.1 {repo.sha()}\n"


def test_stage_done_when_the_github_release_exists(repo):
    repo.commit("release: claude-cost v0.7.1")
    repo.tag("v0.7.1")
    assert repo.run("stage", "--github-release").stdout == f"done 0.7.1 {repo.sha()}\n"


def test_stage_ignores_the_github_release_flag_before_the_tag(repo):
    repo.commit("release: claude-cost v0.7.1")
    assert repo.run("stage", "--github-release").stdout == f"tag 0.7.1 {repo.sha()}\n"


@pytest.fixture
def no_repo(tmp_path):
    """A directory that is not a git repository, so every git command fails."""
    def run(*args):
        return subprocess.run([sys.executable, str(TOOL), *args], cwd=tmp_path,
                              capture_output=True, text=True)
    return run


def test_a_failing_git_command_fails_instead_of_reading_as_empty(no_repo):
    done = no_repo("stage")
    assert done.returncode == 1 and done.stdout == ""
    assert len(done.stderr.strip().splitlines()) == 1


def test_notes_empty_section_fails_with_one_line_error(repo):
    repo.changelog("# Changelog\n\n## [0.8.0] - 2026-12-10\n\n## [0.7.0] - 2026-12-01\n\n- Old.\n")
    done = repo.run("notes", "0.8.0")
    assert done.returncode == 1 and done.stdout == ""
    assert len(done.stderr.strip().splitlines()) == 1 and "0.8.0" in done.stderr


CHANGELOG_SH = TOOL.parent / "git-standards" / "changelog.sh"
OLD_CHANGELOG = "# Changelog\n\nIntro.\n\n## v0.7.0 - 2026-12-09\n\n- Old.\n\n## v0.6.0 - 2026-12-01\n\n- Older.\n"


def merged(repo, root, version="0.8.0"):
    (root / "changelog.d").mkdir()
    (root / "changelog.d" / "a.md").write_text("### Fixed\n\n- New thing.\n")
    return repo.run("merge", version)


def test_merge_puts_the_new_section_above_old_v_headings(repo):
    repo.changelog(OLD_CHANGELOG)
    done = merged(repo, repo.root)
    assert done.returncode == 0, done.stderr
    text = (repo.root / "CHANGELOG.md").read_text()
    assert text.index("## [0.8.0]") < text.index("## v0.7.0")
    assert text.startswith("# Changelog\n\nIntro.\n\n## [0.8.0] - ")
    assert "- New thing." in text and "- Old." in text and "- Older." in text
    assert "0.0.0" not in text and not list((repo.root / "changelog.d").glob("*.md"))


def test_merge_leaves_a_changelog_with_a_bracket_heading_alone(repo):
    repo.changelog(CHANGELOG)
    assert merged(repo, repo.root, "0.9.0").returncode == 0
    text = (repo.root / "CHANGELOG.md").read_text()
    assert text.index("## [0.9.0]") < text.index("## [Unreleased]")


def test_merge_without_fragments_changes_nothing_and_fails(repo):
    repo.changelog(OLD_CHANGELOG)
    done = repo.run("merge", "0.8.0")
    assert done.returncode == 1
    assert (repo.root / "CHANGELOG.md").read_text() == OLD_CHANGELOG


def test_merge_failure_leaves_no_anchor_behind(repo):
    repo.changelog(OLD_CHANGELOG)
    (repo.root / "changelog.d").mkdir()
    (repo.root / "changelog.d" / "a.md").write_text("### Bogus\n\n- x\n")
    assert repo.run("merge", "0.8.0").returncode == 1
    assert (repo.root / "CHANGELOG.md").read_text() == OLD_CHANGELOG
