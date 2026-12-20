"""Persistent incremental SQLite inventory index with checkpoint/resume."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any

from . import observe

SCHEMA_VERSION = "4"
DEFAULT_MAX_FILES = observe.DEFAULT_MAX_FILES
INDEX_RELATIVE_PATH = Path(".fixmem") / "index.sqlite3"


def _connect(path: Path) -> sqlite3.Connection:
    for parent in reversed(path.parents):
        if parent.is_symlink():
            raise ValueError(f"symlink in index directory: {parent}")
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / ".gitignore"
    for item in (ignore, path, *(Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        try:
            mode = item.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise ValueError(f"unsafe index file: {item}")
    if not ignore.exists():
        with ignore.open("x", encoding="utf-8") as stream:
            stream.write("*\n")
    connection = sqlite3.connect(str(path), timeout=30)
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
    columns = {row[1] for row in connection.execute("PRAGMA table_info(entries)")}
    if "generation" not in columns:
        connection.execute(
            "ALTER TABLE entries ADD COLUMN generation INTEGER NOT NULL DEFAULT 0"
        )
    metadata = ("blocks", "ctime_ns", "nlink", "mount_id")
    if not set(metadata).issubset(columns):
        for name in metadata:
            if name not in columns:
                connection.execute(f"ALTER TABLE entries ADD COLUMN {name} INTEGER")
        # A pre-v4 queue cannot attest metadata for already visited directories.
        connection.execute("DELETE FROM pending")
    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    connection.commit()
    return connection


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
                    generation: int, reset: bool, mounts: dict[str, int]) -> tuple[int, int, int]:
    """Stream a directory. The caller rolls back this unit on any read error."""
    current = root / relative
    if current.resolve() != current or not current.is_relative_to(root):
        raise ValueError(f"unsafe checkpoint directory: {current}")
    added = changed = reused = 0
    now = time.time()
    mount_id = next((mounts[str(folder)] for folder in (current, *current.parents)
                     if str(folder) in mounts), None)
    with os.scandir(current) as iterator:
        for entry in iterator:
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if entry.name in observe.OBSERVE_SKIP:
                    continue
                kind = "directory"
            elif stat.S_ISLNK(info.st_mode):
                kind = "symlink"
            elif stat.S_ISREG(info.st_mode):
                kind = "file"
            else:
                kind = "other"
            path = entry.name if not relative else f"{relative}/{entry.name}"
            key = (str(root), path)
            if kind == "directory":
                connection.execute("INSERT INTO pending(root,path) VALUES (?,?)", key)
            signature = (kind, info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino,
                         info.st_blocks, info.st_ctime_ns, info.st_nlink, mounts.get(entry.path, mount_id))
            old = None if reset else connection.execute(
                "SELECT kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id "
                "FROM entries WHERE root=? AND path=?", key
            ).fetchone()
            if old == signature:
                reused += 1
                connection.execute("UPDATE entries SET generation=? WHERE root=? AND path=?",
                                   (generation, *key))
            else:
                if old is None:
                    added += 1
                else:
                    changed += 1
                connection.execute(
                    "INSERT OR REPLACE INTO entries "
                    "(root,path,kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id,updated_at,generation) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (*key, *signature, now, generation)
                )
    return added, changed, reused


def build_index(root: Path, *, db_path: Path | None = None, max_files: int = DEFAULT_MAX_FILES,
                reset: bool = False, resume: bool = False,
                max_seconds: float | None = None,
                max_memory_mb: float | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    if reset and resume:
        raise ValueError("--reset and --resume cannot be combined")
    database = Path(db_path).expanduser().absolute() if db_path else root / INDEX_RELATIVE_PATH
    started = time.time()
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    mounts = _mount_ids()
    connection = _connect(database)
    try:
        # Serialize writers. Only a committed directory may leave the queue.
        connection.execute("BEGIN IMMEDIATE")
        key = (str(root),)
        pending_sql = "SELECT id,path FROM pending WHERE root=? ORDER BY id DESC LIMIT 1"
        resumed = resume and connection.execute(pending_sql, key).fetchone() is not None
        reset_key = f"reset:{root}"
        if resumed:
            generation = int(connection.execute(
                "SELECT value FROM meta WHERE key=?", (f"generation:{root}",)
            ).fetchone()[0])
            reset = connection.execute(
                "SELECT value FROM meta WHERE key=?", (reset_key,)
            ).fetchone()[0] == "1"
        else:
            generation = _next_generation(connection, str(root))
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (reset_key, str(int(reset))))
            connection.execute("DELETE FROM pending WHERE root=?", key)
            connection.execute("INSERT INTO pending(root,path) VALUES (?, '')", key)
        added = changed = reused = removed = scanned = 0
        errors: list[str] = []
        stopped_reason = None
        directories = 0
        while row := connection.execute(pending_sql, key).fetchone():
            if max_files is not None and scanned >= max_files:
                stopped_reason = "max-files"
                break
            if deadline is not None and time.monotonic() >= deadline:
                stopped_reason = "max-seconds"
                break
            if max_memory_mb is not None and observe.rss_bytes() > max_memory_mb * 1024 * 1024:
                stopped_reason = "max-memory"
                break
            connection.execute("SAVEPOINT directory")
            try:
                counts = _scan_directory(connection, root, row[1], generation, reset, mounts)
            except OSError as error:
                connection.execute("ROLLBACK TO directory")
                connection.execute("RELEASE directory")
                errors.append(str(error))
                stopped_reason = "unreadable"
                break
            added += counts[0]
            changed += counts[1]
            reused += counts[2]
            scanned += sum(counts)
            connection.execute("DELETE FROM pending WHERE id=?", (row[0],))
            connection.execute("RELEASE directory")
            directories += 1
            # Keep durable progress even if the process exits between budget stops.
            if directories == 1 or directories % 128 == 0:
                connection.commit()
                connection.execute("BEGIN IMMEDIATE")
                latest = connection.execute(
                    "SELECT value FROM meta WHERE key=?", (f"generation:{root}",)
                ).fetchone()
                if int(latest[0]) != generation:
                    raise ValueError("index scan superseded by a newer generation")
        pending = connection.execute("SELECT COUNT(*) FROM pending WHERE root=?", key).fetchone()[0]
        truncated = stopped_reason in ("max-files", "max-seconds", "max-memory")
        complete = not pending and not errors and not truncated
        if complete:
            deleted = connection.execute(
                "DELETE FROM entries WHERE root=? AND generation!=?", (*key, generation)
            )
            removed = 0 if reset else deleted.rowcount
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",
                               (f"complete:{root}", str(generation)))
        total = connection.execute("SELECT COUNT(*) FROM entries WHERE root=?", key).fetchone()[0]
        connection.commit()
    finally:
        connection.close()
    return {
        "schema": "fixmem.index/v1",
        "root": str(root),
        "database": str(database),
        "generation": generation,
        "resumed": resumed,
        "complete": complete,
        "truncated": truncated,
        "stoppedReason": stopped_reason,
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

def benchmark(root: Path, *, max_files: int = DEFAULT_MAX_FILES,
              max_seconds: float | None = None) -> dict[str, Any]:
    """Measure cold and warm incremental index scans and clean up the benchmark DB."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    database = root / ".fixmem" / f"bench-{os.getpid()}-{time.time_ns()}.sqlite3"
    try:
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
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(str(database) + suffix).unlink()
            except OSError:
                pass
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
