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
    subject = ""
    if git("rev-parse", "-q", "--verify", "HEAD")[0] == 0:  # a repository with no commit is "full"
        code, subject = git("log", "-1", "--format=%s")
        if code:
            fail("cannot read the git log")
    match = RELEASE_SUBJECT.match(subject.strip())
    if not match:
        print("full")
        return
    tag = f"refs/tags/v{match.group(1)}"
    if git("rev-parse", "-q", "--verify", tag)[0] != 0:
        print("tag")
    elif args.github_release:
        print("done")
    else:
        print("publish")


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
        "stage", help="print where a Release run starts: full, tag, publish or done",
        description="Print where a Release run starts, judged from the tip of HEAD. "
                    "full: the tip is not a release commit. tag: it is an untagged release "
                    "commit. publish: its tag exists but no GitHub Release does. done: the "
                    "GitHub Release exists, which the caller states with --github-release.",
        epilog="Example:\n  python scripts/release.py stage --github-release",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--github-release", action="store_true",
                   help="the GitHub Release of the tip's version already exists")
    p.set_defaults(run=stage)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
