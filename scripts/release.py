#!/usr/bin/env python3
"""Release tool: reads Release notes and tells where a Release run starts. Not part of the wheel.

Run from the repository root.
"""
import argparse
import re
import subprocess
import sys

SEMVER = re.compile(r"\d+\.\d+\.\d+")


def fail(message):
    print(f"release: error: {message}", file=sys.stderr)
    sys.exit(1)


def git(*args):
    done = subprocess.run(["git", *args], capture_output=True, text=True)
    return done.returncode, done.stdout


def notes(args):
    try:
        with open("CHANGELOG.md", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        fail(f"cannot read CHANGELOG.md: {e.strerror}")
    heading = f"## [{args.version}]"
    body, found = [], False
    for line in lines:
        if found and line.startswith("## "):
            break
        if found:
            body.append(line)
        elif line == heading or line.startswith(heading + " "):
            found = True
    if not found:
        fail(f"CHANGELOG.md has no section '{heading}'")
    text = "\n".join(body).strip()
    if not text:
        fail(f"CHANGELOG.md section '{heading}' is empty")
    print(text)


RELEASE_SUBJECT = re.compile(r"^release: claude-cost v(\d+\.\d+\.\d+)$")


def stage(args):
    if git("rev-parse", "--git-dir")[0]:
        fail("not inside a git repository")
    if git("rev-parse", "-q", "--verify", "HEAD")[0] != 0:  # a repository with no commit is "full"
        print("full")
        return
    code, log = git("log", "--format=%H %s")  # newest first
    if code:
        fail("cannot read the git log")
    commits = [line.split(" ", 1) for line in log.splitlines()]
    for position, (sha, subject) in enumerate(commits):
        match = RELEASE_SUBJECT.match(subject.strip())
        if not match:
            continue
        version = match.group(1)
        tagged = git("rev-parse", "-q", "--verify", f"refs/tags/v{version}")[0] == 0
        if not tagged:
            print(f"tag {version} {sha}")  # resume here, though commits may have landed after it
        elif position == 0:
            print(f"{'done' if args.github_release else 'publish'} {version} {sha}")
        else:
            print("full")
        return
    print("full")


def merge(args):
    """Merge the fragments into CHANGELOG.md, above the old '## vX.Y.Z' entries.

    changelog.sh inserts above the first '## [' heading and appends at the bottom when there is none,
    which would put the new section below the old entries. A temporary '## [' heading above the first
    old entry gives it an anchor; it is removed again whether or not the merge worked.
    """
    path = "CHANGELOG.md"
    try:
        with open(path, encoding="utf-8") as f:
            original = f.read()
    except OSError as e:
        fail(f"cannot read {path}: {e.strerror}")
    lines = original.splitlines(keepends=True)
    anchor = "## [0.0.0] - anchor\n"
    if not any(line.startswith("## [") for line in lines):
        for i, line in enumerate(lines):
            if line.startswith("## v"):
                lines.insert(i, anchor + "\n")
                break
    anchored = "".join(lines)
    with open(path, "w", encoding="utf-8") as f:
        f.write(anchored)
    done = subprocess.run(["scripts/git-standards/changelog.sh", "merge", args.version])
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if done.returncode:
        with open(path, "w", encoding="utf-8") as f:
            f.write(original)
        sys.exit(done.returncode)
    if anchored != original:
        text = text.replace(anchor + "\n", "", 1)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def version_arg(text):
    if not SEMVER.fullmatch(text):
        raise argparse.ArgumentTypeError(f"invalid version: {text!r} (want X.Y.Z)")
    return text


def main():
    parser = argparse.ArgumentParser(
        prog="release.py",
        description="Release tool. Run from the repository root. Results go to stdout, "
                    "errors to stderr; exit 0 ok, 1 failure, 2 bad usage.")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    p = sub.add_parser(
        "notes", help="print the CHANGELOG.md section of a version",
        description="Print the body of the '## [X.Y.Z]' section of CHANGELOG.md. "
                    "Fails when the section is missing.",
        epilog="Example:\n  python scripts/release.py notes 0.8.0",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("version", type=version_arg, help="version as X.Y.Z, without a leading v")
    p.set_defaults(run=notes)
    p = sub.add_parser(
        "merge", help="merge the changelog.d fragments into CHANGELOG.md as X.Y.Z",
        description="Run scripts/git-standards/changelog.sh merge, with the new section placed "
                    "above older '## vX.Y.Z' entries. Changes nothing when it fails.",
        epilog="Example:\n  python scripts/release.py merge 0.8.0",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("version", type=version_arg, help="version as X.Y.Z, without a leading v")
    p.set_defaults(run=merge)
    p = sub.add_parser(
        "stage", help="print where a Release run starts: full, or STAGE VERSION SHA",
        description="Print where a Release run starts. The newest release commit decides. "
                    "tag VERSION SHA: it is untagged, even when commits landed after it; tag SHA. "
                    "publish VERSION SHA: it is the tip, tagged, with no GitHub Release. "
                    "done VERSION SHA: the GitHub Release exists, which the caller states with "
                    "--github-release. full: no release commit, or a tagged one below the tip.",
        epilog="Example:\n  python scripts/release.py stage --github-release",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--github-release", action="store_true",
                   help="the GitHub Release of the tip's version already exists")
    p.set_defaults(run=stage)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
