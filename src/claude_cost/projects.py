"""Project display names: the one mapping from a project key (the encoded folder name Claude
Code groups transcripts under) to a readable name, from the working directories sessions recorded."""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from pathlib import PurePosixPath

from .session_filters import unfiltered


def _split(cwd: str) -> tuple[tuple[str, ...], str, str]:
    """(path parts that can name it, worktree suffix, folder inside the worktree) for a working
    directory. A worktree is the `<repo>/.claude/worktrees/<name>` layout Claude Code creates,
    nothing looser: its parts are the repo's, its suffix ` (name)`, its folder `/sub/folder`."""
    parts = PurePosixPath(cwd).parts
    for i in range(2, len(parts) - 1):
        if parts[i] == "worktrees" and parts[i - 1] == ".claude":
            return parts[:i - 1], f" ({parts[i + 1]})", "".join(f"/{p}" for p in parts[i + 2:])
    return parts or (cwd,), "", ""


def _with_parents(parts: tuple[str, ...], suffix: str) -> list[str]:
    return [str(PurePosixPath(*parts[-depth:])) + suffix for depth in range(1, len(parts) + 1)]


def short_names(cwd: str) -> list[str]:
    """Every name a working directory can go by: the last folder, then with as many parents as there
    are; for a folder inside a worktree, then the same with that folder."""
    parts, worktree, inner = _split(cwd)
    names = _with_parents(parts, worktree)
    return names + _with_parents(parts, worktree + inner) if inner else names


def in_worktree_folder(cwd: str) -> bool:
    """Whether a working directory is a folder inside a worktree, not the worktree itself."""
    return bool(_split(cwd)[2])


def project_key(cwd: str) -> str:
    """The folder name Claude Code groups a working directory's transcripts under."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def project_paths(conn: sqlite3.Connection) -> dict[str, str]:
    """Project key -> the working directory recorded for it, "" when there is none. The one the key
    encodes wins (a transcript can start outside its Project's folder), else the first by path that
    is not another Project's folder: a transcript filed under two Projects records one for both."""
    recorded = conn.execute(
        "SELECT f.project AS p, m.cwd AS cwd FROM ingest_files f "
        "LEFT JOIN session_meta m ON m.stem = f.file_stem ORDER BY f.path").fetchall()
    requested = [r["project"] for r in conn.execute(f"SELECT DISTINCT project FROM {unfiltered(conn)}")]
    known = {r["p"] for r in recorded} | set(requested)
    cwds: dict[str, str] = {}
    for r in recorded:
        p, cwd = r["p"], r["cwd"] or ""
        if project_key(cwd) != p and project_key(cwd) in known:
            cwd = ""
        if not cwds.get(p) or (project_key(cwd) == p and project_key(cwds[p]) != p):
            cwds[p] = cwd
    for p in requested:
        cwds.setdefault(p, "")
    return cwds


def _counts(names: list[list[str]]) -> list[Counter]:
    """Per depth, how many of these Projects go by each name."""
    return [Counter(n[min(depth, len(n) - 1)] for n in names)
            for depth in range(max(map(len, names), default=0))]


def _first_unique(names: list[str], at: list[Counter]) -> str | None:
    return next((name for depth, name in enumerate(names) if at[depth][name] == 1), None)


def project_display_names(conn: sqlite3.Connection) -> dict[str, str]:
    """Project key -> display name, unique: the last path component, `parent/name` on a collision,
    `repo (worktree)` for a worktree, the raw key when no working directory was recorded or no
    name tells it apart. A folder inside a worktree is named too (`repo (worktree)/folder`) only
    when the name without it is not its own."""
    paths = project_paths(conn)
    split = {p: _split(c) for p, c in paths.items() if c}
    short = {p: _with_parents(parts, worktree) for p, (parts, worktree, _) in split.items()}
    long = {p: _with_parents(parts, worktree + inner)
            for p, (parts, worktree, inner) in split.items() if inner}
    # a folder inside a worktree gives way to the worktree's own Project
    own = _counts([n for p, n in short.items() if p not in long])
    every, deeper = _counts(list(short.values())), _counts(list(long.values()))
    names = {}
    for p in paths:
        name = _first_unique(short.get(p, []), every if p in long else own)
        names[p] = name or _first_unique(long.get(p, []), deeper) or p
    return names
