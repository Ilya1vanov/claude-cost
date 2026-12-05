"""Data roots as the user sees them: a unique name, the account signed in, the Desktop session store.

A root is identified by its path; the name is an editable label (ADR-0011). The account is read from
the `.claude.json` Claude Code keeps beside the config folder: `~/.claude.json` for the default root
(`~/.claude`), `<root>/.claude.json` for any other (Claude Code puts it inside `CLAUDE_CONFIG_DIR`).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence


class RootNameError(ValueError):
    """Two Data roots share a name; the message names both entries."""


class RootError(ValueError):
    """A Data root operation was refused; the message is safe to show to the user."""


class UnknownRootError(RootError):
    """A name or path that matches no configured Data root."""


@dataclass(frozen=True)
class Account:
    email: str
    organization: str | None = None


@dataclass(frozen=True)
class DataRootInfo:
    path: Path
    name: str
    account: Account | None = None  # None = account unknown
    desktop_session_store: Path | None = None

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "path": str(self.path),
                "account": {"email": self.account.email, "organization": self.account.organization}
                if self.account else None,
                "desktop_session_store": str(self.desktop_session_store) if self.desktop_session_store else None}


def read_account(root: Path, home: Path) -> Account | None:
    """The `oauthAccount` email and organization, or None when the file is missing or unreadable."""
    file = home / ".claude.json" if root == home / ".claude" else root / ".claude.json"
    try:
        account = json.loads(file.read_text())["oauthAccount"]
        email = account["emailAddress"]
        org = account.get("organizationName")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(email, str) or not email:
        return None
    return Account(email, org if isinstance(org, str) and org else None)


def resolve_roots(entries: list[Any], home: Path) -> list[DataRootInfo]:
    """Turn `data_roots` entries (path strings or tables) into named roots.

    Explicit names are reserved first (a duplicate is an error naming both entries); a missing name
    defaults to the account email, then the folder name, then the folder name with -2, -3...
    """
    parsed = []
    for e in entries:
        table = e if isinstance(e, dict) else {"path": e}
        store = table.get("desktop_session_store")
        parsed.append((Path(os.path.abspath(Path(table["path"]).expanduser())), table.get("name"),
                       Path(store).expanduser() if store else None))
    taken: dict[str, Path] = {}
    for path, name, _ in parsed:
        if name is not None:
            if name in taken:
                raise RootNameError(f"data_roots: name {name!r} is used by both {taken[name]} and {path}")
            taken[name] = path
    out = []
    for path, name, store in parsed:
        account = read_account(path, home)
        if name is None:
            candidates = [c for c in (account.email if account else None, path.name) if c]
            name = next((c for c in candidates if c not in taken), None)
            n = 2
            while name is None:
                base = path.name or "root"
                name = f"{base}-{n}" if f"{base}-{n}" not in taken else None
                n += 1
            taken[name] = path
        out.append(DataRootInfo(path, name, account, store))
    return out


def match_root(roots: list[DataRootInfo], text: str, home: Path) -> DataRootInfo:
    """The configured root a user typed: by path first (`~` expanded), then by name."""
    path = home / text[2:] if text.startswith("~/") else home if text == "~" else Path(text)
    path = Path(os.path.abspath(path))  # `./.claude` and `../x/.claude` match what `add_root` stored
    for r in roots:
        if r.path == path:
            return r
    for r in roots:
        if r.name == text:
            return r
    raise UnknownRootError(f"unknown Data root {text!r}; configured roots: "
                    + ", ".join(f"{r.name} ({r.path})" for r in roots))


def select_roots(roots: Sequence[DataRootInfo], args: Sequence[str], home: Path) -> list[DataRootInfo]:
    """The root selection for `--root` arguments, each resolved by `match_root`. No arguments
    select every root. Result is in config order, no repeats."""
    if not args:
        return list(roots)
    chosen = {match_root(list(roots), arg, home).path for arg in args}
    return [r for r in roots if r.path in chosen]


def data_roots_line(roots: Sequence[DataRootInfo], selected: Sequence[DataRootInfo]) -> str | None:
    """`Data roots: a, b` naming the roots counted, only when two or more roots are configured."""
    return f"Data roots: {', '.join(r.name for r in selected)}" if len(roots) >= 2 else None
