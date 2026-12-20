"""Persistent incremental SQLite inventory index with checkpoint/resume."""

from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import observe
from .budget import ScanBudget
from .fileio import pinned_directory
from .inventory import SCHEMA_VERSION, directory_stamp

DEFAULT_MAX_FILES = observe.DEFAULT_MAX_FILES
INDEX_RELATIVE_PATH = Path(".fixmem") / "index.sqlite3"


@contextmanager
def _writer(path: Path):
    """Keep a single writer across SQLite checkpoint commits and report updates."""
    if ".." in path.parts:
        raise ValueError("parent traversal in index path")
    with pinned_directory(path.parent, create=True) as parent:
        # Keep parent resolution fixed across lock and SQLite setup on Linux.
        anchor = Path(f"/proc/self/fd/{parent}")
        base = anchor if anchor.is_dir() else path.parent
        with _locked_database(base / path.name) as connection:
            yield connection


@contextmanager
def _locked_database(path: Path):
    lock = path.with_name(path.name + ".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError as error:
        raise ValueError(f"unsafe index lock: {lock}") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"unsafe index lock: {lock}")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("index writer already active") from error
        connection = _connect(path)
        try:
            yield connection
        finally:
            connection.close()
    finally:
        os.close(fd)


def _connect(path: Path) -> sqlite3.Connection:
    ignore = path.parent / ".gitignore"
    for item in (ignore, path, *(Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"unsafe index file: {item}")
    if not ignore.exists():
        with ignore.open("x", encoding="utf-8") as stream:
            stream.write("*\n")
    connection = sqlite3.connect(str(path), timeout=30)
    try:
        connection.execute("PRAGMA trusted_schema=OFF")
        _initialize(connection)
        return connection
    except BaseException:
        connection.close()
        raise


def _initialize(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS entries ("
        "root TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL, "
        "size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, dev INTEGER NOT NULL, "
        "ino INTEGER NOT NULL, updated_at REAL NOT NULL, generation INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (root, path))"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pending ("
        "id INTEGER PRIMARY KEY, root TEXT NOT NULL, path TEXT NOT NULL)"
    )
    connection.execute("CREATE INDEX IF NOT EXISTS pending_root ON pending(root, id)")
    connection.execute("BEGIN IMMEDIATE")
    if "stamp" not in {row[1] for row in connection.execute("PRAGMA table_info(pending)")}:
        connection.execute("ALTER TABLE pending ADD COLUMN stamp TEXT")
    if "error" not in {row[1] for row in connection.execute("PRAGMA table_info(pending)")}:
        connection.execute("ALTER TABLE pending ADD COLUMN error TEXT")
        # In-place checkpoints from older versions lack staged rows.
        connection.execute("DELETE FROM pending")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(entries)")}
    if "generation" not in columns:
        connection.execute(
            "ALTER TABLE entries ADD COLUMN generation INTEGER NOT NULL DEFAULT 0"
        )
    if "parent" not in columns:
        connection.execute("ALTER TABLE entries ADD COLUMN parent TEXT")
        # A partial v4 scan cannot provide complete directory listings.
        connection.execute("DELETE FROM pending")
    connection.execute("CREATE INDEX IF NOT EXISTS children ON entries(root,parent,kind,path)")
    metadata = ("blocks", "ctime_ns", "nlink", "mount_id")
    if not set(metadata).issubset(columns):
        for name in metadata:
            if name not in columns:
                connection.execute(f"ALTER TABLE entries ADD COLUMN {name} INTEGER")
        # A pre-v4 queue cannot attest metadata for already visited directories.
        connection.execute("DELETE FROM pending")
    connection.execute("CREATE TABLE IF NOT EXISTS staged AS SELECT * FROM entries WHERE 0")
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS staged_paths ON staged(root,path)")
    connection.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value!=excluded.value",
        (SCHEMA_VERSION,),
    )
    connection.commit()


def _next_generation(connection: sqlite3.Connection, root: str) -> int:
    key = f"generation:{root}"
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    generation = int(row[0]) + 1 if row else 1
    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(generation))
    )
    return generation


def _mount_ids() -> dict[str, int]:
    """Linux mount namespace snapshot, including bind mounts on the same device."""
    result = {}
    try:
        with open("/proc/self/mountinfo", "rb") as stream:
            for line in stream:
                fields = line.split()
                path = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), fields[4])
                result[os.fsdecode(path)] = int(fields[0])
    except (OSError, ValueError, IndexError):
        return {}
    return result


def _scan_directory(connection: sqlite3.Connection, root: Path, relative: str,
                    generation: int, reset: bool, mounts: dict[str, int],
                    budget: ScanBudget, stamp: str | None) -> tuple[int, int, int, str | None, str]:
    """Stream a directory. The caller rolls back this unit on any read error."""
    current = root / relative
    if current.resolve() != current or not current.is_relative_to(root):
        raise ValueError(f"unsafe checkpoint directory: {current}")
    initial = directory_stamp(current)
    if stamp is not None and stamp != initial:
        raise OSError(f"directory changed before resume: {current}")
    stopped = None
    added = changed = reused = 0
    now = time.time()
    mount_id = next((mounts[str(folder)] for folder in (current, *current.parents)
                     if str(folder) in mounts), None)
    with os.scandir(current) as iterator:
        for entry in iterator:
            if entry.name in observe.OBSERVE_SKIP and entry.is_dir(follow_symlinks=False):
                continue
            path = entry.name if not relative else f"{relative}/{entry.name}"
            key = (str(root), path)
            stopped = budget.stop(boundary=False)
            if stopped and stopped != "max-files":
                break
            # scandir order is not stable. Never skip by ordinal on resume.
            if stamp is not None and connection.execute(
                "SELECT 1 FROM staged WHERE root=? AND path=? AND generation=?", (*key, generation)
            ).fetchone():
                stopped = None
                continue
            if stopped:
                break
            info = entry.stat(follow_symlinks=False)
            if budget.remaining is not None:
                budget.remaining -= 1
            if stat.S_ISDIR(info.st_mode):
                kind = "directory"
            elif stat.S_ISLNK(info.st_mode):
                kind = "symlink"
            elif stat.S_ISREG(info.st_mode):
                kind = "file"
            else:
                kind = "other"
            if kind == "directory":
                connection.execute("INSERT INTO pending(root,path) VALUES (?,?)", key)
            signature = (kind, info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino,
                         info.st_blocks, info.st_ctime_ns, info.st_nlink, mounts.get(entry.path, mount_id))
            old = None if reset else connection.execute(
                "SELECT kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id,updated_at "
                "FROM entries WHERE root=? AND path=?", key
            ).fetchone()
            if old is not None and old[:-1] == signature:
                reused += 1
                updated = old[-1]
            else:
                added += int(old is None)
                changed += int(old is not None)
                updated = now
            connection.execute(
                "INSERT INTO staged "
                "(root,path,kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id,updated_at,generation,parent) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*key, *signature, updated, generation, relative)
            )
    if directory_stamp(current) != initial:
        raise OSError(f"directory changed during scan: {current}")
    return added, changed, reused, stopped, initial


def build_index(root: Path, *, db_path: Path | None = None, max_files: int | None = DEFAULT_MAX_FILES,
                reset: bool = False, resume: bool = False,
                max_seconds: float | None = None,
                max_memory_mb: float | None = None, max_cpu_seconds: float | None = None,
                max_io_bytes: int | None = None) -> dict[str, Any]:
    budget = ScanBudget(max_files, max_seconds, max_memory_mb, max_cpu_seconds, max_io_bytes)
    return scan_with_budget(root, budget, db_path=db_path, reset=reset, resume=resume)


def scan_with_budget(root: Path, budget: ScanBudget, *, db_path: Path | None = None,
                     reset: bool = False, resume: bool = False,
                     resume_report: bool = False) -> dict[str, Any]:
    root = Path(root).absolute()
    if root.resolve() != root:
        raise ValueError("linked or noncanonical index root")
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    if reset and resume:
        raise ValueError("--reset and --resume cannot be combined")
    database = Path(db_path).expanduser().absolute() if db_path else root / INDEX_RELATIVE_PATH
    started = time.time()
    mounts = _mount_ids()
    with _writer(database) as connection:
        # Bound dirty pages still waiting for the WAL when a scan stops.
        if budget.io_limit is not None:
            cache_kib = min(2048, max(32, budget.io_limit // (16 * 1024)))
            connection.execute(f"PRAGMA cache_size=-{cache_kib}")
            budget.reserve_wal = True
        # Serialize writers. Only a committed directory may leave the queue.
        connection.execute("BEGIN IMMEDIATE")
        key = (str(root),)
        # FIFO keeps an interrupted parent ahead of its newly queued children.
        pending_sql = "SELECT id,path,stamp FROM pending WHERE root=? ORDER BY id LIMIT 1"
        first = connection.execute(pending_sql, key).fetchone() if resume else None
        resumed = first is not None
        restarted = False
        reset_key = f"reset:{root}"
        stamp_key = f"root-stamp:{root}"
        root_stamp = directory_stamp(root)
        report_only = False
        if resume and resume_report and first is None:
            marker = connection.execute(
                "SELECT value FROM meta WHERE key=?", (f"audit-pending:{root}",)
            ).fetchone()
            if marker:
                current = connection.execute(
                    "SELECT count(*) FROM meta WHERE key IN (?,?) AND value=?",
                    (f"generation:{root}", f"complete:{root}", marker[0])
                ).fetchone()[0]
                report_only = resumed = current == 2
        if resumed:
            generation = int(connection.execute(
                "SELECT value FROM meta WHERE key=?", (f"generation:{root}",)
            ).fetchone()[0])
            reset = connection.execute(
                "SELECT value FROM meta WHERE key=?", (reset_key,)
            ).fetchone()[0] == "1"
            previous_stamp = connection.execute(
                "SELECT value FROM meta WHERE key=?", (stamp_key,)
            ).fetchone()
            restarted = previous_stamp != (root_stamp,)
            if not restarted and first is not None and first[2] is not None:
                try:
                    restarted = first[2] != directory_stamp(root / first[1])
                except OSError:
                    restarted = True
            resumed = not restarted
        if not resumed:
            report_only = False
            connection.execute("DELETE FROM meta WHERE key=?", (f"audit-pending:{root}",))
            generation = _next_generation(connection, str(root))
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (stamp_key, root_stamp))
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (reset_key, str(int(reset))))
            connection.execute("DELETE FROM staged WHERE root=?", key)
            connection.execute("DELETE FROM pending WHERE root=?", key)
            connection.execute("INSERT INTO pending(root,path) VALUES (?, '')", key)
        added = changed = reused = removed = scanned = 0
        stopped_reason = None
        directories = 0
        while row := connection.execute(pending_sql, key).fetchone():
            stopped_reason = budget.stop()
            if stopped_reason:
                break
            connection.execute("SAVEPOINT directory")
            try:
                new, modified, same, stopped_reason, stamp = _scan_directory(
                    connection, root, row[1], generation, reset, mounts, budget, row[2]
                )
            except OSError as error:
                connection.execute("ROLLBACK TO directory")
                connection.execute("RELEASE directory")
                connection.execute("UPDATE pending SET error=? WHERE id=?", (str(error)[:2048], row[0]))
                stopped_reason = "unreadable"
                break
            added += new
            changed += modified
            reused += same
            scanned += new + modified + same
            if stopped_reason:
                connection.execute("UPDATE pending SET stamp=? WHERE id=?", (stamp, row[0]))
                connection.execute("RELEASE directory")
                break
            connection.execute("DELETE FROM pending WHERE id=?", (row[0],))
            connection.execute("RELEASE directory")
            directories += 1
            # Keep durable progress even if the process exits between budget stops.
            if (directories == 1 or directories % 128 == 0) and connection.execute(
                    pending_sql, key).fetchone():
                connection.commit()
                connection.execute("BEGIN IMMEDIATE")
                latest = connection.execute(
                    "SELECT value FROM meta WHERE key=?", (f"generation:{root}",)
                ).fetchone()
                if int(latest[0]) != generation:
                    raise ValueError("index scan superseded by a newer generation")
        pending = connection.execute("SELECT COUNT(*) FROM pending WHERE root=?", key).fetchone()[0]
        errors = [item[0] for item in connection.execute(
            "SELECT error FROM pending WHERE root=? AND error IS NOT NULL", key
        )]
        truncated = stopped_reason is not None and stopped_reason != "unreadable"
        complete = not pending and not errors and not truncated
        if complete and not report_only:
            # Publish only after every directory has succeeded. Readers see
            # either the previous snapshot or the entire new generation.
            if not reset:
                removed = connection.execute(
                    "SELECT count(*) FROM entries e WHERE root=? AND NOT EXISTS "
                    "(SELECT 1 FROM staged s WHERE s.root=e.root AND s.path=e.path)", key
                ).fetchone()[0]
            connection.execute("DELETE FROM entries WHERE root=?", key)
            connection.execute("INSERT INTO entries SELECT * FROM staged WHERE root=?", key)
            connection.execute("DELETE FROM staged WHERE root=?", key)
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",
                               (f"complete:{root}", str(generation)))
        total = connection.execute("SELECT COUNT(*) FROM entries WHERE root=?", key).fetchone()[0]
        if not complete and not total:
            total = connection.execute("SELECT COUNT(*) FROM staged WHERE root=?", key).fetchone()[0]
        connection.commit()
    budget.reserve_wal = False
    return {
        "schema": "fixmem.index/v1",
        "root": str(root),
        "database": str(database),
        "generation": generation,
        "resumed": resumed,
        "resumedReport": report_only,
        "restartedAfterChange": restarted,
        "complete": complete,
        "truncated": truncated,
        "stoppedReason": stopped_reason,
        "resources": budget.usage(),
        "pendingDirectories": pending,
        "errors": errors,
        "scanned": scanned,
        "added": added,
        "changed": changed,
        "reused": reused,
        "removed": int(removed),
        "rootEntries": int(total),
        "durationSeconds": round(time.time() - started, 3),
        "indexedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "projectDataReadOnly": True,
    }


def report_checkpoint(scan: dict[str, Any], *, pending: bool) -> None:
    """Never update a newer writer's checkpoint after a read-only audit."""
    with _writer(Path(scan["database"])) as connection:
        connection.execute("BEGIN IMMEDIATE")
        root = scan["root"]
        generation = str(scan["generation"])
        marker = f"audit-pending:{root}"
        if pending:
            connection.execute(
                "INSERT OR REPLACE INTO meta(key,value) SELECT ?,value FROM meta WHERE key=? AND value=?",
                (marker, f"generation:{root}", generation),
            )
        else:
            connection.execute("DELETE FROM meta WHERE key=? AND value=?", (marker, generation))
        connection.commit()


def benchmark(root: Path, *, max_files: int = DEFAULT_MAX_FILES,
              max_seconds: float | None = None) -> dict[str, Any]:
    """Measure cold and warm incremental index scans and clean up the benchmark DB."""
    root = Path(root).absolute()
    state = root / ".fixmem"
    if root.resolve() != root or not root.is_dir() or state.is_symlink():
        raise ValueError(f"unsafe benchmark root: {root}")
    state.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bench-", dir=state) as folder:
        database = Path(folder) / "index.sqlite3"
        started = time.perf_counter()
        cold = build_index(root, db_path=database, max_files=max_files, max_seconds=max_seconds)
        cold_seconds = time.perf_counter() - started
        started = time.perf_counter()
        warm = build_index(root, db_path=database, max_files=max_files, max_seconds=max_seconds)
        warm_seconds = time.perf_counter() - started
        database_bytes = sum(
            Path(str(database) + suffix).stat().st_size
            for suffix in ("", "-wal", "-shm")
            if Path(str(database) + suffix).exists()
        )
    try:
        import resource
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    except (ImportError, OSError):
        peak_rss = observe.rss_bytes()
    entries = cold["rootEntries"]
    return {
        "schema": "fixmem.benchmark/v1",
        "root": str(root),
        "entries": entries,
        "coldSeconds": round(cold_seconds, 6),
        "warmSeconds": round(warm_seconds, 6),
        "coldEntriesPerSecond": round(entries / cold_seconds, 1) if cold_seconds > 0 else 0.0,
        "warmEntriesPerSecond": round(entries / warm_seconds, 1) if warm_seconds > 0 else 0.0,
        "warmReused": warm["reused"],
        "complete": cold["complete"] and warm["complete"],
        "coldStoppedReason": cold["stoppedReason"],
        "warmStoppedReason": warm["stoppedReason"],
        "databaseBytes": database_bytes,
        "peakRssBytes": peak_rss,
        "benchmarkDatabaseRemoved": True,
        "projectDataReadOnly": True,
    }
