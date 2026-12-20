"""Read-only, generation-pinned measurements for explicitly indexed reports."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class Inventory:
    def __init__(self, connection: sqlite3.Connection, root: Path, generation: int):
        self.connection = connection
        self.root = root
        self.generation = generation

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
        values = dict(db.execute("SELECT key,value FROM meta WHERE key IN (?,?)",
                                 (f"generation:{root}", f"complete:{root}")))
        if any(values.get(f"{name}:{root}") != str(generation) for name in ("generation", "complete")):
            raise ValueError("incomplete or superseded inventory generation")
        yield Inventory(db, root, generation)
    finally:
        db.close()
