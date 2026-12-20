"""Persistent incremental SQLite inventory index with checkpoint/resume."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import observe
from .inventory import SCHEMA_VERSION, directory_stamp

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
    if "stamp" not in {row[1] for row in connection.execute("PRAGMA table_info(pending)")}:
        connection.execute("ALTER TABLE pending ADD COLUMN stamp TEXT")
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


@dataclass
class _Budget:
    remaining: int | None
    deadline: float | None
    memory_mb: float | None

    def stop(self, *, sample_memory: bool = True) -> str | None:
        if self.remaining is not None and self.remaining <= 0:
            return "max-files"
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return "max-seconds"
        if sample_memory and self.memory_mb is not None and observe.rss_bytes() > self.memory_mb * 1024 * 1024:
            return "max-memory"
        return None


def _scan_directory(connection: sqlite3.Connection, root: Path, relative: str,
                    generation: int, reset: bool, mounts: dict[str, int],
                    budget: _Budget, stamp: str | None) -> tuple[int, int, int, str | None, str]:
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
        for position, entry in enumerate(iterator):
            if entry.name in observe.OBSERVE_SKIP and entry.is_dir(follow_symlinks=False):
                continue
            path = entry.name if not relative else f"{relative}/{entry.name}"
            key = (str(root), path)
            stopped = budget.stop(sample_memory=position > 0 and position % 128 == 0)
            if stopped and stopped != "max-files":
                break
            # scandir order is not stable. Never skip by ordinal on resume.
            if stamp is not None and connection.execute(
                "SELECT 1 FROM entries WHERE root=? AND path=? AND generation=?", (*key, generation)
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
                "SELECT kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id,parent "
                "FROM entries WHERE root=? AND path=?", key
            ).fetchone()
            if old is not None and old[:-1] == signature:
                reused += 1
                if old[-1] is None:  # Upgrade a v4 row during its first complete traversal.
                    connection.execute("UPDATE entries SET parent=? WHERE root=? AND path=?", (relative, *key))
                connection.execute("UPDATE entries SET generation=? WHERE root=? AND path=?", (generation, *key))
            else:
                if old is None:
                    added += 1
                else:
                    changed += 1
                connection.execute(
                    "INSERT OR REPLACE INTO entries "
                    "(root,path,kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id,updated_at,generation,parent) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*key, *signature, now, generation, relative)
                )
    if directory_stamp(current) != initial:
        raise OSError(f"directory changed during scan: {current}")
    return added, changed, reused, stopped, initial


def build_index(root: Path, *, db_path: Path | None = None, max_files: int | None = DEFAULT_MAX_FILES,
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
        # FIFO keeps an interrupted parent ahead of its newly queued children.
        pending_sql = "SELECT id,path,stamp FROM pending WHERE root=? ORDER BY id LIMIT 1"
        first = connection.execute(pending_sql, key).fetchone() if resume else None
        resumed = first is not None
        restarted = False
        reset_key = f"reset:{root}"
        stamp_key = f"root-stamp:{root}"
        root_stamp = directory_stamp(root)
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
            if not restarted and first[2] is not None:
                try:
                    restarted = first[2] != directory_stamp(root / first[1])
                except OSError:
                    restarted = True
            resumed = not restarted
        if not resumed:
            generation = _next_generation(connection, str(root))
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (stamp_key, root_stamp))
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (reset_key, str(int(reset))))
            connection.execute("DELETE FROM pending WHERE root=?", key)
            connection.execute("INSERT INTO pending(root,path) VALUES (?, '')", key)
        added = changed = reused = removed = scanned = 0
        errors: list[str] = []
        stopped_reason = None
        directories = 0
        budget = _Budget(max_files, deadline, max_memory_mb)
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
                errors.append(str(error))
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
        "restartedAfterChange": restarted,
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
