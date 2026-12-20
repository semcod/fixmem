"""Read-only, generation-pinned measurements for explicitly indexed reports."""

from __future__ import annotations

import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


SCHEMA_VERSION = "5"


def directory_stamp(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(str(path))
    return f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_ctime_ns}"


class Inventory:
    def __init__(self, connection: sqlite3.Connection, root: Path, generation: int):
        self.connection = connection
        self.root = root
        self.generation = generation

    def children(self, directory: Path, kind: str) -> Iterator[str]:
        """Iterate direct child names from a completed generation in lexical order."""
        relative = directory.relative_to(self.root).as_posix()
        parent = "" if relative == "." else relative
        prefix = parent + "/" if parent else ""
        if parent:
            expected = self.connection.execute(
                "SELECT dev,ino,mtime_ns,ctime_ns FROM entries WHERE root=? AND path=? AND kind='directory'",
                (str(self.root), parent),
            ).fetchone()
            stamp = ":".join(map(str, expected)) if expected else None
        else:
            stamp = self.connection.execute(
                "SELECT value FROM meta WHERE key=?", (f"root-stamp:{self.root}",)
            ).fetchone()[0]
        if directory_stamp(directory) != stamp:
            raise ValueError(f"directory listing has changed, refresh inventory: {directory}")
        for (path,) in self.connection.execute(
            "SELECT path FROM entries WHERE root=? AND parent=? AND kind=? ORDER BY path",
            (str(self.root), parent, kind),
        ):
            name = path[len(prefix):]
            if not path.startswith(prefix) or "/" in name or name in {"", ".", ".."}:
                raise ValueError("invalid indexed child path")
            yield name

    def walk(self, directory: Path) -> Iterator[tuple[Path, list[str], Iterator[str]]]:
        """Allow os.walk-style pruning without materializing a directory of files."""
        stack = [(directory, self.children(directory, "directory"))]
        while stack:
            current, directories = stack[-1]
            name = next(directories, None)
            if name is None:
                stack.pop()
                yield current, [], self.children(current, "file")
                continue
            descend = [name]
            yield current, descend, iter(())
            if descend:
                child = current / name
                stack.append((child, self.children(child, "directory")))

    def measure(self, path: Path) -> dict[str, int] | None:
        """Use a bounded primary-key range, without interpreting paths as globs."""
        relative = path.relative_to(self.root).as_posix()
        key = (str(self.root), relative)
        row = self.connection.execute(
            "SELECT kind,dev,ino,ctime_ns FROM entries WHERE root=? AND path=?", key
        ).fetchone()
        if not row:
            return None
        try:
            info = path.lstat()
        except OSError:
            return None
        if row[1:] != (info.st_dev, info.st_ino, info.st_ctime_ns):
            return None
        if row[0] == "directory":
            clause = "path>=? AND path<? AND kind='file'"
            args = (str(self.root), relative + "/", relative + "0")
        else:
            clause = "path=?"
            args = key
        result = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(size),0), COALESCE(SUM(blocks),0)*512, "
            "COALESCE(SUM(CASE WHEN nlink=1 THEN blocks ELSE 0 END),0)*512 "
            "FROM entries WHERE root=? AND " + clause, args
        ).fetchone()
        return dict(zip(("files", "logical_bytes", "allocated_bytes", "owned_allocated_bytes"), result))

    def unique_usage(self) -> dict[str, int]:
        """Count each regular inode once across all projects under this root."""
        count, size, allocated = self.connection.execute(
            "SELECT COUNT(*),COALESCE(SUM(bytes),0),COALESCE(SUM(physical),0)*512 FROM "
            "(SELECT MAX(size) AS bytes, MAX(blocks) AS physical FROM entries "
            "WHERE root=? AND kind='file' GROUP BY dev,ino)", (str(self.root),)
        ).fetchone()
        return {"unique_files": count, "logical_bytes": size, "allocated_bytes": allocated}


@contextmanager
def open_inventory(report: dict[str, Any]) -> Iterator[Inventory]:
    """Refuse partial or superseded reports. Filesystem changes require a new scan."""
    if not report.get("complete"):
        raise ValueError("incomplete inventory")
    path = Path(report["database"]).absolute()
    root = Path(report["root"])
    generation = report["generation"]
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("unsafe inventory path")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and not sidecar.is_file()):
            raise ValueError("unsafe inventory sidecar")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() != (SCHEMA_VERSION,):
            raise ValueError("inventory schema requires a new scan")
        if db.execute("SELECT 1 FROM entries WHERE root=? AND parent IS NULL LIMIT 1", (str(root),)).fetchone():
            raise ValueError("incomplete directory listings")
        values = dict(db.execute("SELECT key,value FROM meta WHERE key IN (?,?)",
                                 (f"generation:{root}", f"complete:{root}")))
        if any(values.get(f"{name}:{root}") != str(generation) for name in ("generation", "complete")):
            raise ValueError("incomplete or superseded inventory generation")
        yield Inventory(db, root, generation)
    finally:
        db.close()
