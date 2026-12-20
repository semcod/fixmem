"""Persistent incremental SQLite inventory index with checkpoint/resume."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any

from . import observe

SCHEMA_VERSION = "2"
DEFAULT_MAX_FILES = observe.DEFAULT_MAX_FILES
INDEX_RELATIVE_PATH = Path(".fixmem") / "index.sqlite3"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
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
        "CREATE TABLE IF NOT EXISTS scan_state ("
        "root TEXT PRIMARY KEY, generation INTEGER NOT NULL, stack TEXT NOT NULL, "
        "started_at REAL NOT NULL)"
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(entries)")}
    if "generation" not in columns:
        connection.execute(
            "ALTER TABLE entries ADD COLUMN generation INTEGER NOT NULL DEFAULT 0"
        )
    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    connection.commit()
    return connection


def _signature(info: dict[str, Any]) -> tuple[Any, ...]:
    return (info["kind"], int(info["size"]), int(info["mtimeNs"]), int(info["dev"]), int(info["ino"]))


def _next_generation(connection: sqlite3.Connection, root: str) -> int:
    key = f"generation:{root}"
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    generation = int(row[0]) + 1 if row else 1
    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(generation))
    )
    connection.commit()
    return generation


def _scan_directory(root: Path, relative: str) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    current = root / relative if relative else root
    entries: dict[str, dict[str, Any]] = {}
    children: list[str] = []
    errors: list[str] = []
    try:
        with os.scandir(current) as iterator:
            items = sorted(iterator, key=lambda item: item.name)
    except OSError as error:
        return {}, [], [str(error)]
    for entry in items:
        try:
            is_link = entry.is_symlink()
            if entry.name in observe.OBSERVE_SKIP and not is_link and entry.is_dir(follow_symlinks=False):
                continue
            relative_path = entry.name if not relative else f"{relative}/{entry.name}"
            info = entry.stat(follow_symlinks=False)
        except OSError as error:
            errors.append(str(error))
            continue
        if stat.S_ISLNK(info.st_mode):
            kind = "symlink"
        elif stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISREG(info.st_mode):
            kind = "file"
        else:
            kind = "other"
        entries[relative_path] = {
            "kind": kind, "size": info.st_size, "mtimeNs": info.st_mtime_ns,
            "ino": info.st_ino, "dev": info.st_dev,
        }
        if kind == "directory":
            children.append(relative_path)
    return entries, children, errors


def build_index(root: Path, *, db_path: Path | None = None, max_files: int = DEFAULT_MAX_FILES,
                reset: bool = False, resume: bool = False,
                max_seconds: float | None = None,
                max_memory_mb: float | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    if reset and resume:
        raise ValueError("--reset and --resume cannot be combined")
    database = Path(db_path).expanduser().resolve() if db_path else root / INDEX_RELATIVE_PATH
    started = time.time()
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    connection = _connect(database)
    try:
        state_row = connection.execute(
            "SELECT generation, stack FROM scan_state WHERE root = ?", (str(root),)
        ).fetchone()
        if resume and state_row is not None:
            generation = int(state_row[0])
            stack = json.loads(state_row[1])
            resumed = True
        else:
            if reset:
                with connection:
                    connection.execute("DELETE FROM entries WHERE root = ?", (str(root),))
                    connection.execute("DELETE FROM scan_state WHERE root = ?", (str(root),))
            generation = _next_generation(connection, str(root))
            stack = [""]
            resumed = False
        previous = {
            row[0]: (row[1], int(row[2]), int(row[3]), int(row[4]), int(row[5]))
            for row in connection.execute(
                "SELECT path, kind, size, mtime_ns, dev, ino FROM entries WHERE root = ?",
                (str(root),),
            )
        }
        with connection:
            connection.execute(
                "INSERT OR REPLACE INTO scan_state(root, generation, stack, started_at) "
                "VALUES(?, ?, ?, ?)",
                (str(root), generation, json.dumps(stack), started),
            )
        added = changed = reused = removed = scanned = 0
        errors: list[str] = []
        truncated = False
        stopped_reason: str | None = None
        if max_files is not None and max_files <= 0:
            truncated = True
            stopped_reason = "max-files"
        elif max_memory_mb is not None and observe.rss_bytes() > max_memory_mb * 1024 * 1024:
            truncated = True
            stopped_reason = "max-memory"
        while stack and not truncated:
            if deadline is not None and time.monotonic() >= deadline:
                truncated = True
                stopped_reason = "max-seconds"
                break
            if max_memory_mb is not None and observe.rss_bytes() > max_memory_mb * 1024 * 1024:
                truncated = True
                stopped_reason = "max-memory"
                break
            current = stack.pop()
            directory_entries, children, directory_errors = _scan_directory(root, current)
            errors.extend(directory_errors)
            stack.extend(children)
            updates: list[tuple[Any, ...]] = []
            touched: list[tuple[Any, ...]] = []
            now = time.time()
            for path, info in directory_entries.items():
                scanned += 1
                signature = _signature(info)
                old = previous.get(path)
                if old is None:
                    added += 1
                elif old != signature:
                    changed += 1
                else:
                    reused += 1
                if old != signature:
                    updates.append((
                        str(root), path, signature[0], signature[1], signature[2],
                        signature[3], signature[4], now, generation,
                    ))
                else:
                    touched.append((generation, str(root), path))
                previous[path] = signature
            with connection:
                if updates:
                    connection.executemany(
                        "INSERT OR REPLACE INTO entries"
                        "(root, path, kind, size, mtime_ns, dev, ino, updated_at, generation) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        updates,
                    )
                if touched:
                    connection.executemany(
                        "UPDATE entries SET generation = ? WHERE root = ? AND path = ?",
                        touched,
                    )
                connection.execute(
                    "INSERT OR REPLACE INTO scan_state(root, generation, stack, started_at) "
                    "VALUES(?, ?, ?, ?)",
                    (str(root), generation, json.dumps(stack), started),
                )
            if max_files is not None and (scanned > max_files or (scanned >= max_files and stack)):
                truncated = True
                stopped_reason = "max-files"
                break
        complete = False
        if not truncated and not stack and not errors:
            removed = connection.execute(
                "SELECT COUNT(*) FROM entries WHERE root = ? AND generation != ?",
                (str(root), generation),
            ).fetchone()[0]
            with connection:
                connection.execute(
                    "DELETE FROM entries WHERE root = ? AND generation != ?",
                    (str(root), generation),
                )
                connection.execute("DELETE FROM scan_state WHERE root = ?", (str(root),))
            complete = True
        elif not truncated and not stack and errors:
            stopped_reason = "unreadable"
            with connection:
                connection.execute("DELETE FROM scan_state WHERE root = ?", (str(root),))
        elif truncated:
            stopped_reason = stopped_reason or "truncated"
        total = connection.execute(
            "SELECT COUNT(*) FROM entries WHERE root = ?", (str(root),)
        ).fetchone()[0]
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
        "pendingDirectories": len(stack),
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
