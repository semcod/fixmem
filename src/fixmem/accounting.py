"""One pass over disjoint roots with separate per-path, project and workspace totals."""

from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from . import fileio, mounts
from .budget import checkpoint
from .fileio import pinned_directory
from .inventory import Inventory


@dataclass
class Usage:
    files: int = 0
    logical_bytes: int = 0
    allocated_bytes: int = 0
    owned_allocated_bytes: int = 0

    def add(self, size: int, allocated: int, links: int) -> None:
        self.files += 1
        self.logical_bytes += size
        self.allocated_bytes += allocated
        if links == 1:
            self.owned_allocated_bytes += allocated

    def report(self) -> dict[str, int]:
        return vars(self).copy()


@dataclass
class Measurements:
    paths: dict[Path, Usage]
    projects: dict[Path, Usage]
    total: Usage


class _Identities:
    """Keep inode identities on disk only when a file can be reached more than once."""

    def __init__(self, track_all: bool):
        self.database: sqlite3.Connection | None = None
        self.track_all = track_all

    def first(self, scope: int, device: int, inode: int, links: int) -> bool:
        if links == 1 and not self.track_all:
            return True
        if self.database is None:
            # SQLite owns the private temporary database and removes it on close.
            self.database = sqlite3.connect("")
            self.database.execute("PRAGMA cache_size=-512")
            self.database.execute("PRAGMA journal_mode=OFF")
            self.database.execute(
                "CREATE TABLE seen(scope INTEGER, device TEXT, inode TEXT, "
                "PRIMARY KEY(scope,device,inode)) WITHOUT ROWID"
            )
        return self.database.execute(
            "INSERT OR IGNORE INTO seen VALUES (?,?,?)", (scope, str(device), str(inode))
        ).rowcount == 1

    def close(self) -> None:
        if self.database is not None:
            self.database.close()


Row = tuple[str, int, int, int, int, int]


def _row(path: str, info: os.stat_result) -> Row:
    return path, info.st_size, getattr(info, "st_blocks", 0) * 512, info.st_nlink, info.st_dev, info.st_ino


def _portable_files(path: Path) -> Iterator[Row]:
    """Best-effort reporting on systems with no descriptor-relative traversal."""
    fileio.check_parents(path)
    info = path.lstat()
    if fileio.linked(info):
        return
    if stat.S_ISREG(info.st_mode):
        yield _row(str(path), info)
    elif stat.S_ISDIR(info.st_mode):
        with os.scandir(path) as entries:
            for entry in entries:
                checkpoint()
                child = Path(entry.path)
                metadata = child.lstat()
                if fileio.linked(metadata):
                    continue
                if stat.S_ISDIR(metadata.st_mode):
                    yield from _portable_files(child)
                elif stat.S_ISREG(metadata.st_mode):
                    yield _row(str(child), metadata)
        if not os.path.samestat(info, path.lstat()):
            raise OSError(f"directory changed during measurement: {path}")


def live_files(path: Path) -> Iterator[Row]:
    """Report a literal leaf or the regular files in a directory. Never descend through links."""
    def visit(directory: str, fd: int) -> Iterator[Row]:
        with os.scandir(fd) as entries:
            for entry in entries:
                checkpoint()
                child = os.path.join(directory, entry.name)
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    with pinned_directory(Path(entry.name), fd) as nested:
                        if not os.path.samestat(info, os.fstat(nested)):
                            raise OSError(f"directory changed during measurement: {child}")
                        yield from visit(child, nested)
                elif stat.S_ISREG(info.st_mode):
                    yield _row(child, info)

    if not path.name:
        raise ValueError("use a project-relative measurement path")
    if not fileio.PINNED_READS:
        yield from _portable_files(path)
        return
    with pinned_directory(path.parent) as parent:
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            with pinned_directory(Path(path.name), parent) as fd:
                if not os.path.samestat(info, os.fstat(fd)):
                    raise OSError(f"directory changed during measurement: {path}")
                yield from visit(str(path), fd)
        else:
            yield _row(str(path), info)


def _has_aliases(roots: list[Path]) -> bool:
    # A bind mount can expose a single-link inode under more than one name.
    table = mounts.snapshot()
    if not table or len({mounts.identity(root, table) for root in roots}) > 1:
        return True
    targets = set(roots)
    return any(any(parent in targets for parent in Path(name).parents) for name in table)


def measure(groups: dict[Path, Iterable[Path]], *, inventory: Inventory | None = None,
            extra: Iterable[Path] = ()) -> Measurements:
    """Sum unique inodes across projects and preserve per-name usage on individual matches.

    Extra paths receive measurements without contributing to the selected totals.
    """
    projects = {project: Usage() for project in groups}
    scopes: dict[Path, set[int]] = {path: set() for path in extra}
    for number, paths in enumerate(groups.values(), 1):
        for path in paths:
            scopes.setdefault(path, set()).add(number)
    measured = {path: Usage() for path in scopes}
    totals = [Usage(), *projects.values()]
    if not scopes:
        return Measurements(measured, projects, totals[0])

    # The outermost matches form a disjoint forest, even in nested projects.
    trees: dict[Path, dict[str, Path]] = {}
    for path in scopes:
        top = next((p for p in reversed(path.parents) if p in scopes), path)
        trees.setdefault(top, {})[str(path)] = path
    with closing(_Identities(_has_aliases(list(trees)))) as seen:
        for top, targets in trees.items():
            first_scope = scopes[top]
            rows = live_files(top) if inventory is None else inventory.files(top)
            for name, size, allocated, links, device, inode in rows:
                measured[top].add(size, allocated, links)
                included = first_scope
                if len(targets) > 1:
                    # Only inspect prefixes in a tree with nested matches.
                    while name != str(top):
                        if name in targets:
                            nested = targets[name]
                            measured[nested].add(size, allocated, links)
                            included = included | scopes[nested]
                        parent = os.path.dirname(name)
                        if parent == name:
                            raise ValueError("inventory path outside measurement root")
                        name = parent
                if included and seen.first(0, device, inode, links):
                    totals[0].add(size, allocated, links)
                for number in included:
                    if seen.first(number, device, inode, links):
                        totals[number].add(size, allocated, links)
    return Measurements(measured, projects, totals[0])
