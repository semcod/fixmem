"""Persistent incremental SQLite inventory index."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from . import observe

SCHEMA_VERSION = "1"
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
        "ino INTEGER NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (root, path))"
    )
    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    connection.commit()
    return connection


def _signature(info: dict[str, Any]) -> tuple[Any, ...]:
    return (info["kind"], int(info["size"]), int(info["mtimeNs"]), int(info["dev"]), int(info["ino"]))


def build_index(root: Path, *, db_path: Path | None = None, max_files: int = DEFAULT_MAX_FILES,
                reset: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    database = Path(db_path).expanduser().resolve() if db_path else root / INDEX_RELATIVE_PATH
    started = time.time()
    entries, truncated, errors = observe.snapshot(root, max_files=max_files)
    connection = _connect(database)
    try:
        if reset:
            connection.execute("DELETE FROM entries WHERE root = ?", (str(root),))
        previous = {
            row[0]: (row[1], int(row[2]), int(row[3]), int(row[4]), int(row[5]))
            for row in connection.execute(
                "SELECT path, kind, size, mtime_ns, dev, ino FROM entries WHERE root = ?",
                (str(root),),
            )
        }
        added = changed = reused = 0
        now = time.time()
        updates: list[tuple[Any, ...]] = []
        for path, info in entries.items():
            signature = _signature(info)
            old = previous.get(path)
            if old is None:
                added += 1
            elif old != signature:
                changed += 1
            else:
                reused += 1
            if old != signature:
                updates.append((str(root), path, signature[0], signature[1], signature[2],
                                signature[3], signature[4], now))
        removed = 0
        deletes: list[tuple[str, str]] = []
        if not truncated:
            for path in previous.keys() - entries.keys():
                deletes.append((str(root), path))
                removed += 1
        with connection:
            connection.executemany(
                "INSERT OR REPLACE INTO entries"
                "(root, path, kind, size, mtime_ns, dev, ino, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                updates,
            )
            connection.executemany(
                "DELETE FROM entries WHERE root = ? AND path = ?",
                deletes,
            )
        total = connection.execute(
            "SELECT COUNT(*) FROM entries WHERE root = ?", (str(root),)
        ).fetchone()[0]
    finally:
        connection.close()
    complete = not truncated and not errors
    return {
        "schema": "fixmem.index/v1",
        "root": str(root),
        "database": str(database),
        "complete": complete,
        "truncated": truncated,
        "errors": errors,
        "scanned": len(entries),
        "added": added,
        "changed": changed,
        "reused": reused,
        "removed": removed,
        "rootEntries": int(total),
        "durationSeconds": round(time.time() - started, 3),
        "indexedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "projectDataReadOnly": True,
    }
