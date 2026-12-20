"""Segment-wise matching of relative POSIX declaration paths, without following links."""

from __future__ import annotations

import os
import stat
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Iterator

from . import fileio
from .inventory import Inventory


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


def _listing(directory: Path, inventory: Inventory | None):
    if inventory:
        for kind in ("directory", "file", "symlink", "other"):
            for name in inventory.children(directory, kind):
                yield name, kind == "directory", kind == "symlink"
    elif fileio.PINNED_READS:
        with fileio.pinned_directory(directory) as fd, os.scandir(fd) as entries:
            for entry in entries:
                yield entry.name, entry.is_dir(follow_symlinks=False), entry.is_symlink()
    else:
        fileio.check_parents(directory)
        if fileio.linked(directory.lstat()):
            raise OSError(f"refusing linked directory: {directory}")
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                linked = fileio.linked(info)
                yield entry.name, stat.S_ISDIR(info.st_mode) and not linked, linked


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


def grouped(root: Path, patterns: list[str], inventory: Inventory | None = None):
    """Yield each matching path once, with all matching literal and glob rule numbers."""
    rules = [tuple(pattern.split("/")) for pattern in patterns]
    active: set[tuple[int, int]] = set()
    literals = {}
    for number, parts in enumerate(rules):
        if any(part in {"", ".", ".."} or "\\" in part or "\x00" in part for part in parts):
            continue
        if any(c in patterns[number] for c in "*?["):
            active.update((number, pos) for pos in _expand(parts) if pos < len(parts))
        else:
            result = _literal(root, parts)
            if result is not None:
                literals.setdefault(patterns[number], (*result, set()))[2].add(number)

    def visit(directory: Path, states: set[tuple[int, int]], prefix: str = ""):
        for name, folder, linked in _listing(directory, inventory):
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
                yield relative, True, linked, matched
            if below:
                yield from visit(directory / name, below, prefix + name + "/")

    if active:
        yield from visit(root, active)
    for relative, (exists, linked, matched) in literals.items():
        yield relative, exists, linked, matched


def expand(root: Path, patterns: list[str], inventory: Inventory | None = None):
    """Match all globs during one traversal. Literal declarations need no listing."""
    for relative, exists, linked, matched in grouped(root, patterns, inventory):
        for number in matched:
            yield number, relative, exists, linked
