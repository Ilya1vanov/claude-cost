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
        def commit(self, message):
            subprocess.run([*GIT, "commit", "-q", "--allow-empty", "-m", message],
                           cwd=tmp_path, check=True)

        def tag(self, name):
            subprocess.run([*GIT, "tag", name], cwd=tmp_path, check=True)

        def changelog(self, text):
            (tmp_path / "CHANGELOG.md").write_text(text)

        def run(self, *args):
            return subprocess.run([sys.executable, str(TOOL), *args], cwd=tmp_path,
                                  capture_output=True, text=True)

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


def test_stage_full_when_a_commit_follows_the_release_commit(repo):
    repo.commit("release: claude-cost v0.7.0")
    repo.commit("fix: a")
    assert repo.run("stage").stdout == "full\n"


def test_stage_full_with_no_commits_at_all(repo):
    assert repo.run("stage").stdout == "full\n"


def test_stage_tag_when_release_commit_is_untagged(repo):
    repo.commit("release: claude-cost v0.7.1")
    assert repo.run("stage").stdout == "tag\n"


def test_stage_publish_when_tagged_without_github_release(repo):
    repo.commit("release: claude-cost v0.7.1")
    repo.tag("v0.7.1")
    assert repo.run("stage").stdout == "publish\n"


def test_stage_done_when_the_github_release_exists(repo):
    repo.commit("release: claude-cost v0.7.1")
    repo.tag("v0.7.1")
    assert repo.run("stage", "--github-release").stdout == "done\n"


def test_stage_ignores_the_github_release_flag_before_the_tag(repo):
    repo.commit("release: claude-cost v0.7.1")
    assert repo.run("stage", "--github-release").stdout == "tag\n"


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
