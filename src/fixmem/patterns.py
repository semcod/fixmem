"""Segment-wise matching of relative POSIX declaration paths, without following links."""

from __future__ import annotations

import stat
from fnmatch import fnmatchcase
from glob import escape
from pathlib import Path
from typing import Iterator

from . import fileio
from .inventory import Inventory


def suggestion(relative: str, *, children: bool = False) -> str | None:
    """Keep actual filenames literal. Only an explicit child selector may expand."""
    if (not relative.strip() or "\\" in relative or relative[1:2] == ":"
            or any(part in {"", ".", ".."} for part in relative.split("/"))
            or not relative.isprintable()):
        return None
    pattern = escape(relative) + ("/*" if children else "")
    return pattern if len(pattern) <= 512 else None


def has_literal_parent(pattern: str, parent: str) -> bool:
    """A missing explicit descendant can still narrow a proposed parent rule."""
    return pattern.startswith(escape(parent.rstrip("/")) + "/")


def unrestricted(pattern: str) -> bool:
    """Every component can match every nonempty name, e.g. **/?* or */*."""
    return all(part in {"*", "**", "?*", "*?", "*?*"} for part in pattern.split("/"))


def _expand(parts: tuple[str, ...], position: int = 0) -> Iterator[int]:
    """A ** may consume zero or more directory components."""
    yield position
    while position < len(parts) and parts[position] == "**":
        position += 1
        yield position


def matches(pattern: str, relative: str) -> bool:
    parts = tuple(pattern.split("/"))
    positions = set(_expand(parts))
    for name in relative.split("/"):
        next_positions = set()
        for pos in positions:
            if pos == len(parts):
                continue
            if parts[pos] == "**":
                next_positions.update(_expand(parts, pos))
            elif fnmatchcase(name, parts[pos]):
                next_positions.update(_expand(parts, pos + 1))
        positions = next_positions
    return len(parts) in positions


def related(relative: str, focus: str | None) -> bool:
    return (focus is None or relative == focus or relative.startswith(focus + "/")
            or focus.startswith(relative + "/"))


def _listing(directory: Path, inventory: Inventory | None, child: str | None):
    if child is not None:
        try:
            info = (directory / child).lstat()
        except (FileNotFoundError, NotADirectoryError):
            return
        is_link = fileio.linked(info)
        yield child, stat.S_ISDIR(info.st_mode) and not is_link, is_link, None
        return
    if inventory:
        for kind in ("directory", "file", "symlink", "other"):
            for name in inventory.children(directory, kind):
                yield name, kind == "directory", kind == "symlink", kind
    else:
        for name, folder, linked in fileio.directory_entries(directory):
            yield name, folder, linked, None


def _literal(root: Path, parts: tuple[str, ...]):
    path = root
    for i, part in enumerate(parts):
        path /= part
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        if fileio.linked(info):
            # Preserve the diagnostic without inspecting the link's target.
            return i == len(parts) - 1, True
    return True, False


def grouped(root: Path, patterns: list[str], inventory: Inventory | None = None, *, focus: str | None = None):
    """Yield each matching path once, with all matching literal and glob rule numbers."""
    for path, exists, linked, matched, _ in grouped_with_kind(root, patterns, inventory, focus=focus):
        yield path, exists, linked, matched


def grouped_with_kind(root: Path, patterns: list[str], inventory: Inventory | None = None, *,
                      focus: str | None = None):
    """Include the stored kind when a checked inventory listing supplied the match."""
    if focus is not None and (Path(focus).is_absolute() or ".." in Path(focus).parts):
        raise ValueError("focus must stay inside the project")
    if focus == ".":
        focus = None
    rules = [tuple(pattern.split("/")) for pattern in patterns]
    active: set[tuple[int, int]] = set()
    literals = {}
    for number, parts in enumerate(rules):
        if any(part in {"", ".", ".."} or "\\" in part or "\x00" in part for part in parts):
            continue
        if any(c in patterns[number] for c in "*?["):
            active.update((number, pos) for pos in _expand(parts) if pos < len(parts))
        elif related(patterns[number], focus):
            result = _literal(root, parts)
            if result is not None:
                literals.setdefault(patterns[number], (*result, set()))[2].add(number)

    def visit(directory: Path, states: set[tuple[int, int]], prefix: str = ""):
        # On the way to the requested subtree only one name at each level
        # can matter. Retain ancestor matches and never inspect a sibling.
        child = focus[len(prefix):].split("/", 1)[0] if focus and focus.startswith(prefix) else None
        for name, folder, linked, indexed_kind in _listing(directory, inventory, child):
            if name in {".git", ".subactor", ".worktrees", ".fixmem", ".hg", ".svn"}:
                continue
            matched = set()
            below = set()
            for number, offset in states:
                parts = rules[number]
                segment = parts[offset]
                if segment == "**":
                    if not folder:
                        continue
                    positions = _expand(parts, offset)
                elif fnmatchcase(name, segment):
                    positions = _expand(parts, offset + 1)
                else:
                    continue
                for pos in positions:
                    if pos == len(parts):
                        if offset + 1 == pos or folder:
                            matched.add(number)
                    elif folder:
                        below.add((number, pos))
            if matched:
                relative = prefix + name
                literal = literals.pop(relative, None)
                if literal:
                    matched.update(literal[2])
                yield relative, True, linked, matched, indexed_kind
            if below:
                yield from visit(directory / name, below, prefix + name + "/")

    if active:
        yield from visit(root, active)
    for relative, (exists, linked, matched) in literals.items():
        yield relative, exists, linked, matched, None


def expand(root: Path, patterns: list[str], inventory: Inventory | None = None):
    """Match all globs during one traversal. Literal declarations need no listing."""
    for relative, exists, linked, matched in grouped(root, patterns, inventory):
        for number in matched:
            yield number, relative, exists, linked
