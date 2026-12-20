"""Read-only, generation-pinned measurements for explicitly indexed reports."""

from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import contextmanager
from glob import escape
from itertools import chain
from pathlib import Path
from typing import Any, Iterator

from . import fileio
from .budget import BudgetExceeded, ScanBudget, report_limits
from .fileio import checked_path, open_regular, pinned_directory
from .index_state import check_sidecars, regular_state

SCHEMA_VERSION = "7"


class StaleListing(ValueError):
    """A stored directory listing needs a new scan."""


def directory_signature(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_ctime_ns}"


def directory_stamp(path: Path) -> str:
    # lstat alone follows aliases in earlier components. This also runs
    # before resuming a checkpoint supplied on disk.
    if fileio.PINNED_READS:
        try:
            with pinned_directory(path) as folder:
                info = os.fstat(folder)
        except ValueError as error:
            raise NotADirectoryError(str(path)) from error
    else:
        try:
            info = checked_path(path).lstat()
        except ValueError as error:
            raise NotADirectoryError(str(path)) from error
    if fileio.linked(info) or not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(str(path))
    return directory_signature(info)


class Inventory:
    def __init__(self, connection: sqlite3.Connection, root: Path, generation: int,
                 budget: ScanBudget | None = None, *, strict: bool = False):
        self.connection = connection
        self.root = root
        self.generation = generation
        self.budget = budget
        self.strict = strict

    def check_budget(self, *, boundary: bool = True) -> None:
        if self.budget is not None:
            self.budget.check_report(boundary=boundary)

    def check_root(self) -> None:
        expected = self.connection.execute(
            "SELECT value FROM meta WHERE key=?", (f"root-stamp:{self.root}",)
        ).fetchone()
        if expected != (directory_stamp(self.root),):
            raise StaleListing("inventory root listing has changed, refresh inventory")
        self.check_project(self.root)

    def check_project(self, project: Path) -> None:
        """Check only the direct policy inputs, including in-place changes."""
        from . import profiles, storage

        self.check_budget()
        names = {".cache", ".cache.json", ".gitignore", *storage.PROJECT_MARKERS} - {".git"}
        names.update(marker for _, _, markers, *_ in profiles.TECHNOLOGIES for marker in markers)
        paths = {(project / name).relative_to(self.root).as_posix(): name for name in sorted(names)}
        placeholders = ",".join("?" for _ in paths)
        known = {paths[row[0]]: row[1:] for row in self.connection.execute(
            "SELECT path,dev,ino,size,mtime_ns,ctime_ns FROM entries WHERE root=? "
            f"AND path IN ({placeholders})", (str(self.root), *paths))}
        try:
            with pinned_directory(project) as directory:
                for name in paths.values():
                    try:
                        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    except FileNotFoundError:
                        current = None
                    else:
                        current = info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
                    if current != known.get(name):
                        raise StaleListing(f"policy input changed, refresh inventory: {project / name}")
        except OSError as error:
            raise StaleListing(f"policy unavailable, refresh inventory: {project}") from error

    def children(self, directory: Path, kind: str, *, suffixes: tuple[str, ...] = ()) -> Iterator[str]:
        """Iterate direct child names from a completed generation in lexical order."""
        self.check_budget()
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

        def verify_listing():
            try:
                current = directory_stamp(directory)
            except OSError as error:
                raise StaleListing(f"directory unavailable, refresh inventory: {directory}") from error
            if current != stamp:
                raise StaleListing(f"directory listing has changed, refresh inventory: {directory}")

        # Discovery can discard unrelated files before materializing their
        # names in Python. Never interpolate caller data into the statement.
        clause = ""
        if suffixes:
            clause = " AND (" + " OR ".join("path GLOB ?" for _ in suffixes) + ")"
        verify_listing()
        for (path,) in self.connection.execute(
            "SELECT path FROM entries WHERE root=? AND parent=? AND kind=?" + clause + " ORDER BY path",
            (str(self.root), parent, kind, *("*" + escape(suffix) for suffix in suffixes)),
        ):
            self.check_budget(boundary=False)
            name = path[len(prefix):]
            if not path.startswith(prefix) or "/" in name or "\0" in name or name in {"", ".", ".."}:
                raise ValueError("invalid indexed child path")
            yield name
        verify_listing()

    def walk(self, directory: Path, *, include_special: bool = False, file_suffixes: tuple[str, ...] = ()
             ) -> Iterator[tuple[Path, list[str], Iterator[str]]]:
        """Allow os.walk-style pruning without materializing a directory of files."""
        stack = [(directory, self.children(directory, "directory"))]
        while stack:
            current, directories = stack[-1]
            name = next(directories, None)
            if name is None:
                stack.pop()
                files = self.children(current, "file", suffixes=file_suffixes)
                if include_special:
                    files = chain(files, self.children(current, "other"), self.children(current, "symlink"))
                yield current, [], files
                continue
            descend = [name]
            yield current, descend, iter(())
            if descend:
                child = current / name
                stack.append((child, self.children(child, "directory")))

    def _range(self, path: Path):
        """Use a bounded primary-key range, without interpreting paths as globs."""
        self.check_budget()
        relative = path.relative_to(self.root).as_posix()
        if relative == ".":
            self.check_root()
            return "kind='file'", (str(self.root),)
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
        return clause, args

    def files(self, path: Path):
        """Stream a single target range for matching and inode accounting."""
        selected = self._range(path)
        if selected is None:
            raise StaleListing(f"measurement target changed, refresh inventory: {path}")
        clause, args = selected
        prefix = str(self.root).rstrip("/") + "/"
        for name, size, blocks, links, device, inode in self.connection.execute(
            "SELECT path,size,blocks,nlink,dev,ino FROM entries WHERE root=? AND " + clause, args
        ):
            self.check_budget(boundary=False)
            yield prefix + name, size, blocks * 512, links, device, inode

    def measure(self, path: Path) -> dict[str, int] | None:
        selected = self._range(path)
        if selected is None:
            if self.strict:
                raise StaleListing(f"measurement target changed, refresh inventory: {path}")
            return None
        clause, args = selected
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


def _binding(report: dict[str, Any]) -> tuple[Path, Path, int]:
    if (report.get("schema") != "fixmem.index/v1" or report.get("complete") is not True
            or report.get("truncated") is not False or report.get("errors") != []
            or report.get("pendingDirectories") != 0 or report.get("stoppedReason") is not None
            or type(report.get("generation")) is not int or not 0 < report["generation"] < 2**63
            or type(report.get("rootEntries")) is not int or report["rootEntries"] < 0
            or not isinstance(report.get("root"), str) or not isinstance(report.get("database"), str)):
        raise ValueError("incomplete or invalid inventory report")
    path = Path(report["database"])
    root = Path(report["root"])
    for value in (path, root):
        try:
            if not value.is_absolute() or value.resolve(strict=True) != value:
                raise ValueError("unsafe inventory path")
        except RuntimeError as error:
            raise ValueError("unsafe inventory path") from error
    if not path.is_file() or path.lstat().st_nlink != 1 or not root.is_dir():
        raise ValueError("unsafe inventory path")
    for suffix in ("-wal", "-shm", "-journal", ".lock"):
        sidecar = Path(str(path) + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and (not sidecar.is_file() or sidecar.stat().st_nlink != 1)):
            raise ValueError("unsafe inventory sidecar")
    return path, root, report["generation"]


@contextmanager
def open_snapshot(report: dict[str, Any], requested: list[Path],
                  *, budget: ScanBudget | None = None) -> Iterator[Inventory]:
    """Reuse a closed index from the CLI without creating SQLite sidecars."""
    try:
        import fcntl
    except ImportError as error:
        raise ValueError("inventory snapshots require advisory file locks") from error

    path, root, _ = _binding(report)
    if not isinstance(report.get("databaseId"), str):
        raise ValueError("inventory report lacks the database identity, run index again")
    for item in requested:
        absolute = item.absolute()
        if ".." in absolute.parts or not absolute.is_relative_to(root):
            raise ValueError(f"path outside inventory root: {item}")
        current = root
        for part in absolute.relative_to(root).parts:
            current /= part
            if current.is_symlink():
                raise ValueError(f"linked inventory request: {item}")
    with open_regular(Path(str(path) + ".lock")) as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("inventory writer active, retry after completion") from error
        for suffix in ("-wal", "-journal"):
            journal = Path(str(path) + suffix)
            if journal.exists() and journal.lstat().st_size:
                raise ValueError("inventory needs a completed SQLite checkpoint, run index again")
        with open_regular(path) as handle:
            before = os.fstat(handle.fileno())
            with _reader(report, budget, immutable=True) as inventory:
                if not os.path.samestat(path.lstat(), before):
                    raise ValueError("inventory changed during open")
                inventory.check_root()
                yield inventory


@contextmanager
def open_inventory(report: dict[str, Any], *, budget: ScanBudget | None = None) -> Iterator[Inventory]:
    """Pin a completed generation in a SQLite read transaction while allowing publication."""
    with report_limits(budget), _reader(report, budget, immutable=False) as inventory:
        yield inventory


@contextmanager
def _reader(report: dict[str, Any], budget: ScanBudget | None, *, immutable: bool) -> Iterator[Inventory]:
    path, root, generation = _binding(report)
    if not immutable:
        check_sidecars(path, regular_state(path))
    uri = path.as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
    db = sqlite3.connect(uri, uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() != (SCHEMA_VERSION,):
            raise ValueError("inventory schema requires a new scan")
        if "databaseId" in report and db.execute(
            "SELECT value FROM meta WHERE key='database-id'"
        ).fetchone() != (report["databaseId"],):
            raise ValueError("inventory database identity changed")
        if db.execute("SELECT published,total FROM roots WHERE root=?", (str(root),)).fetchone() != (
                generation, report.get("rootEntries")):
            raise ValueError("incomplete or superseded inventory generation")
        values = dict(db.execute("SELECT key,value FROM meta WHERE key IN (?,?)",
                                 (f"generation:{root}", f"complete:{root}")))
        if any(values.get(f"{name}:{root}") != str(generation) for name in ("generation", "complete")):
            raise ValueError("incomplete or superseded inventory generation")
        from . import profiles
        policy = profiles.inventory_policy()
        if (report.get("profileVersion") != profiles.PROFILE_VERSION or report.get("policySha256") != policy
                or db.execute("SELECT value FROM meta WHERE key=?", (f"policy:{root}",)).fetchone() != (policy,)):
            raise StaleListing("inventory policy changed, refresh inventory")
        reason = None
        if budget is not None:
            def check_sql() -> int:
                nonlocal reason
                reason = budget.stop(report=True)
                return int(reason is not None)

            db.set_progress_handler(check_sql, 10000)
        try:
            yield Inventory(db, root, generation, budget, strict=immutable)
        except sqlite3.OperationalError as error:
            if reason:
                raise BudgetExceeded(reason) from error
            raise
    finally:
        db.close()
