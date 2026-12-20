"""Refresh a published inventory within the lifetime of a continuous event stream."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import index, index_store, observe, profiles
from .budget import ScanBudget, active_budget
from .events import Events
from .fileio import pinned_directory


class _Rescan(Exception):
    """The event stream cannot be applied to this generation safely."""


class InventoryWatch:
    """Use as a context manager. Independent processes always need a fresh baseline."""

    def __init__(self, root: Path, *, db_path: Path | None = None, _private: bool = False):
        self.root = Path(root).absolute()
        self.database = Path(db_path).expanduser().absolute() if db_path else self.root / index.INDEX_RELATIVE_PATH
        if self.database.is_relative_to(self.root) and not self.database.is_relative_to(self.root / ".fixmem"):
            raise ValueError("use a database under .fixmem or outside the watched tree")
        self._private = _private
        self.temporary: sqlite3.Connection | None = None
        self.stream: Events | None = None
        self._active = False
        self._base = None
        self._events: list[dict] = []
        self._fallback: str | None = None
        self._incremental = False

    def __enter__(self) -> InventoryWatch:
        if self._active:
            raise ValueError("inventory watch already active")
        if self._private:
            # SQLite owns the temporary file. No project directory or index is created.
            self.temporary = sqlite3.connect("")
            try:
                index_store.initialize(self.temporary)
            except BaseException:
                self.temporary.close()
                raise
        self._active = True
        return self

    def __exit__(self, *exc) -> None:
        self._close()
        if self.temporary:
            self.temporary.close()
            self.temporary = None
        self._active = False

    def _close(self) -> None:
        if self.stream:
            self.stream.close()
        self.stream = None
        self._base = None

    def refresh(self, *, max_files: int | None = index.DEFAULT_MAX_FILES,
                max_seconds: float | None = None, max_memory_mb: float | None = None,
                max_cpu_seconds: float | None = None, max_io_bytes: int | None = None,
                capture_changes: bool = False) -> dict[str, Any]:
        """Scan a baseline, then reconcile events or fall back to a normal full scan."""
        if not self._active:
            raise ValueError("use InventoryWatch inside a with statement")
        budget = ScanBudget(max_files, max_seconds, max_memory_mb, max_cpu_seconds, max_io_bytes)
        budget.parent = active_budget()
        self._events = []
        self._fallback = None
        self._incremental = False
        try:
            report = index.scan_with_budget(self.root, budget, db_path=self.database,
                                            watch=self, capture_changes=capture_changes)
            if report["stoppedReason"] == "cancelled":
                raise KeyboardInterrupt
        except BaseException:
            self._close()
            raise
        report.update(incremental=self._incremental, filesystemEvents=self._events,
                      watchFallback=self._fallback, watchAvailable=bool(self.stream and not self.stream.reason))
        if not report["complete"]:
            self._close()
        return report

    def _identity(self, mounts: dict[str, int], generation: int) -> tuple:
        source = self.root.lstat()
        if self.temporary:
            file_id = id(self.temporary)
        else:
            db = self.database.lstat()
            file_id = (db.st_dev, db.st_ino)
        prefix = str(self.root).rstrip("/") + "/"
        relevant = {name: mid for name, mid in mounts.items()
                    if name.startswith(prefix) or self.root.is_relative_to(name)}
        return generation, source.st_dev, source.st_ino, file_id, relevant, profiles.inventory_policy()

    def prepare(self, db: sqlite3.Connection, generation: int, mounts: dict[str, int],
                budget: ScanBudget) -> bool:
        """Return true only if all changes were applied under the writer lock."""
        self.counts = [0, 0, 0, 0]
        previous = generation - 1
        if self.stream:
            self._events = self.stream.drain()
            self._fallback = self.stream.reason
            if self._base != self._identity(mounts, previous):
                self._fallback = "baseline-changed"
            if not self._fallback:
                db.execute("SAVEPOINT event_batch")
                try:
                    self._apply(db, generation, mounts, budget)
                except (OSError, ValueError, OverflowError, _Rescan) as exc:
                    db.execute("ROLLBACK TO event_batch")
                    self._fallback = str(exc) if isinstance(exc, _Rescan) else "path-changed"
                else:
                    self._incremental = True
                finally:
                    db.execute("RELEASE event_batch")
        if not self._incremental:
            self._close()
            self.stream = Events(self.root, observe.OBSERVE_SKIP)
        self._base = self._identity(mounts, generation)
        return self._incremental

    def _apply(self, db: sqlite3.Connection, generation: int, mounts: dict[str, int], budget: ScanBudget) -> None:
        root = str(self.root)
        root_id, published = db.execute("SELECT id,published FROM roots WHERE root=?", (root,)).fetchone()
        if published != generation - 1:
            raise _Rescan("baseline-changed")
        if db.execute(
            "SELECT 1 FROM versions WHERE root_id=? AND kind='file' AND nlink>1 AND retired IS NULL LIMIT 1",
            (root_id,)
        ).fetchone():
            raise _Rescan("hard-links")
        paths = {event["path"] for event in self._events}
        # Directory metadata changes when children are created or renamed.
        paths.update({name.rpartition("/")[0] for name in paths if "/" in name})
        for path in sorted(paths):
            if budget.stop(boundary=False):
                raise _Rescan("budget")
            parent, _, name = path.rpartition("/")
            listing = index_store.Directory(db, root, parent, generation, False, False, time.time())
            old = listing.lookup(path)
            with pinned_directory(self.root / parent) as fd:
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    info = None
            if info is None:
                if old and old[2] == "directory":
                    raise _Rescan("directory-removed")
                if old:
                    listing.remove(old[0])
            else:
                signature = index.signature(info, self.root / path, mounts)
                if signature[0] == "file" and info.st_nlink > 1:
                    raise _Rescan("hard-links")
                if old and old[2] == "directory" and old[5:7] != (info.st_dev, info.st_ino):
                    raise _Rescan("directory-replaced")
                if signature[0] == "directory" and (not old or old[2] != "directory"):
                    db.execute("INSERT INTO pending(root,path) VALUES (?,?)", (root, path))
                listing.record(path, old, signature)
            listing.finish_point()
            if budget.remaining is not None:
                budget.remaining -= 1
            self.counts[0] += listing.added
            self.counts[1] += listing.changed
            self.counts[2] += listing.reused
            self.counts[3] += 1
