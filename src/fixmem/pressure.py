"""Finite, foreground, aggregate-only host pressure snapshots."""

from __future__ import annotations

import math
import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from . import memory
from .fileio import checked_path
from .inventory import open_snapshot
from .regeneration import read_json_report


def _index(root: Path, report: Path | None, now: datetime, max_age: float) -> dict[str, Any]:
    if report is None:
        return {"status": "not-supplied", "stale": None}
    try:
        data = read_json_report(report, limit=1 << 20)
        if data.get("schema") != "fixmem.index/v1":
            raise ValueError("unexpected schema")
        if data.get("complete") is False:
            return {"status": "incomplete", "stale": True}
        stamp = datetime.strptime(data["indexedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age = int((now - stamp).total_seconds())
        if age < 0:
            raise ValueError("future index timestamp")
    except (OSError, KeyError, TypeError, ValueError):
        return {"status": "unavailable", "stale": None}
    try:
        with open_snapshot(data, [root]) as snapshot:
            if root != snapshot.root:
                snapshot.check_project(root)
            stale = age > max_age
            return {"status": "expired" if stale else "current", "stale": stale,
                    "ageSeconds": age, "generation": snapshot.generation}
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        # A writer may have the lock or the report may have been superseded.
        return {"status": "refresh-required", "stale": True}


def _used(total: int | None, free: int | None) -> float | None:
    if total and free is not None and 0 <= free <= total:
        return round(100 * (total - free) / total, 2)
    return None


def _psi(resource: str, kind: str = "full") -> float | None:
    value = memory.read_pressure(resource, kind)
    return value if value is not None and 0 <= value <= 100 else None


def capture(root: Path, *, inventory: Path | None = None, max_age: float = 3600) -> dict[str, Any]:
    """Collect aggregate signals without examining processes or recommending changes."""
    now = datetime.now(timezone.utc)
    mem = memory.read_meminfo()
    total, available = mem.get("MemTotal"), mem.get("MemAvailable")
    swap, free = mem.get("SwapTotal"), mem.get("SwapFree")
    limit, committed = mem.get("CommitLimit"), mem.get("Committed_AS")
    try:
        disk = shutil.disk_usage(root)
        capacity, space = disk.total, disk.free
    except OSError:
        capacity = space = None
    try:
        stats = os.statvfs(root)
        inodes = _used(stats.f_files, stats.f_favail)
    except (AttributeError, OSError):
        inodes = None
    return {
        "schema": "fixmem.pressure/v1", "sampledAt": now.isoformat(), "readOnly": True,
        "host": {
            "ramPercent": _used(total, available), "swapPercent": _used(swap, free),
            "storagePercent": _used(capacity, space), "inodePercent": inodes,
            "commitPercent": round(100 * committed / limit, 2) if limit and committed is not None else None,
            "memoryPressureFull": _psi("memory"), "ioPressureFull": _psi("io"),
            "cpuPressureSome": _psi("cpu", "some"),
        },
        "ram": {"totalBytes": total, "availableBytes": available},
        "swap": {"totalBytes": swap, "freeBytes": free, "sources": memory.read_swap_sources()},
        "disk": {"totalBytes": capacity, "availableBytes": space},
        "index": _index(root, inventory, now, max_age),
    }


def samples(root: Path, *, count: int, interval: float, inventory: Path | None,
            max_age: float) -> Iterator[dict[str, Any]]:
    if not 1 <= count <= 1000 or not 0 < interval <= 86400 or not math.isfinite(max_age) or max_age < 0:
        raise ValueError("expected 1–1000 samples, a positive interval up to one day and nonnegative index age")
    root = checked_path(root)
    if not root.is_dir():
        raise ValueError("pressure requires a directory")
    for number in range(1, count + 1):
        if number > 1:
            time.sleep(interval)
        yield {"sequence": number, **capture(root, inventory=inventory, max_age=max_age)}
