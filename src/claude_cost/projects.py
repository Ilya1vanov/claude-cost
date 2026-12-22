"""Project display names: the one mapping from a project key (the encoded folder name Claude
Code groups transcripts under) to a readable name, from the working directories sessions recorded."""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from pathlib import PurePosixPath

from .session_filters import unfiltered


def _split(cwd: str) -> tuple[tuple[str, ...], str]:
    """(path parts that can name it, suffix) for a working directory. A worktree is the
    `<repo>/.claude/worktrees/<name>` layout Claude Code creates, nothing looser: its parts are the
    repo's, its suffix ` (name)`, and `/sub/folder` for a folder inside it."""
    parts = PurePosixPath(cwd).parts
    for i in range(2, len(parts) - 1):
        if parts[i] == "worktrees" and parts[i - 1] == ".claude":
            return parts[:i - 1], f" ({parts[i + 1]})" + "".join(f"/{p}" for p in parts[i + 2:])
    return parts or (cwd,), ""


def short_names(cwd: str) -> list[str]:
    """Every name a working directory can go by, shortest first: the last folder, then with as many
    parents as there are."""
    parts, suffix = _split(cwd)
    return [str(PurePosixPath(*parts[-depth:])) + suffix for depth in range(1, len(parts) + 1)]


def _encode(cwd: str) -> str:
    """The folder name Claude Code groups a working directory's transcripts under."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def project_paths(conn: sqlite3.Connection) -> dict[str, str]:
    """Project key -> the working directory recorded for it, "" when there is none. The one the key
    encodes wins (a transcript can start outside its Project's folder), else the first by path."""
    cwds: dict[str, str] = {}
    for r in conn.execute(
            "SELECT f.project AS p, m.cwd AS cwd FROM ingest_files f "
            "LEFT JOIN session_meta m ON m.stem = f.file_stem ORDER BY f.path"):
        p, cwd = r["p"], r["cwd"] or ""
        if not cwds.get(p) or (_encode(cwd) == p and _encode(cwds[p]) != p):
            cwds[p] = cwd
    for r in conn.execute(f"SELECT DISTINCT project FROM {unfiltered(conn)}"):
        cwds.setdefault(r["project"], "")
    return cwds


def project_display_names(conn: sqlite3.Connection) -> dict[str, str]:
    """Project key -> display name, unique: the last path component, `parent/name` on a collision,
    `repo (worktree)` for a worktree, the raw key when no working directory was recorded or no
    name tells it apart."""
    names = {p: short_names(c) if c else [] for p, c in project_paths(conn).items()}
    at: list[Counter] = []  # per depth, how many Projects go by each name
    for depth in range(max(map(len, names.values()), default=0)):
        at.append(Counter(n[min(depth, len(n) - 1)] for n in names.values() if n))
    return {p: next((name for depth, name in enumerate(n) if at[depth][name] == 1), p)
            for p, n in names.items()}
