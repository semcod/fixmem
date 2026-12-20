"""Independent cold and warm scan workers for a private benchmark database."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

from .budget import ScanBudget, storage_bytes
from .fileio import checked_path, pinned_directory


def normalize_peak(value: int, system: str) -> int | None:
    if value <= 0:
        return None
    if system == "darwin":
        return value
    if system.startswith(("linux", "freebsd")):
        return value * 1024
    return None


def peak_rss_bytes() -> int | None:
    """On Linux use the high-water mark since exec, independent of the launcher."""
    if sys.platform == "linux":
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
                if line.startswith("VmHWM:"):
                    return normalize_peak(int(line.split()[1]), sys.platform)
        except (OSError, ValueError, IndexError):
            pass
    try:
        import resource
        return normalize_peak(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, sys.platform)
    except (ImportError, OSError):
        return None


def worker() -> None:
    from .index import build_index

    root, database, limits = sys.argv[2:]
    options = json.loads(limits)
    initial = storage_bytes()
    start = time.perf_counter()
    try:
        report = build_index(Path(root), db_path=Path(database), **options)
        result = {key: report[key] for key in ("complete", "stoppedReason", "scanned", "added", "changed",
                                                "removed", "reused", "rootEntries", "resources", "generation")}
        if report["errors"]:
            result["errors"] = report["errors"][:4]
    except (OSError, ValueError, sqlite3.Error) as error:
        result = {"complete": False, "stoppedReason": "worker-error", "errors": [str(error)[:1024]]}
    duration = time.perf_counter() - start
    final = storage_bytes()
    peak = peak_rss_bytes()
    limit = options["max_memory_mb"]
    if result["complete"] and (peak is None or (limit is not None and peak > limit * 1024**2)):
        result.update(complete=False, stoppedReason="peak-unavailable" if peak is None else "max-memory")
    result.update(seconds=round(duration, 6), pid=os.getpid(), peakRssBytes=peak,
                  storageIoBytes=final - initial if initial is not None and final is not None else None)
    print(json.dumps(result))


def _scan(root: Path, database: Path, limits: dict) -> dict:
    # Trust the installed package location only. Neither cwd nor PYTHONPATH
    # should let a benchmark fixture inject Python modules into the worker.
    launcher = "import sys; sys.path.insert(0,sys.argv[1]); from fixmem.benchmark import worker; worker()"
    args = [sys.executable, "-ISB", "-c", launcher, str(Path(__file__).resolve().parents[1]),
            str(root), str(database), json.dumps(limits)]
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if not result.returncode:
            return json.loads(result.stdout)
        error = f"index worker exited with status {result.returncode}"
    except (ValueError, OSError) as exc:
        error = str(exc)
    return {"complete": False, "stoppedReason": "worker-error", "errors": [error[:1024]]}


def _rate(phase):
    if not phase or not phase["complete"] or not phase.get("seconds"):
        return None
    return round(phase["scanned"] / phase["seconds"], 1)


def _members(directory: int) -> dict[str, os.stat_result]:
    """Only the five names owned by this benchmark can be removed."""
    entries = {}
    for suffix in ("", ".lock", "-journal", "-wal", "-shm"):
        name = "index.sqlite3" + suffix
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("unsafe benchmark sidecar")
        entries[name] = info
    return entries


def _release(state: int, name: str, directory: int) -> None:
    if not os.path.samestat(os.fstat(directory), os.stat(name, dir_fd=state, follow_symlinks=False)):
        raise OSError("benchmark directory was replaced")
    for member, info in _members(directory).items():
        if not os.path.samestat(info, os.stat(member, dir_fd=directory, follow_symlinks=False)):
            raise OSError("benchmark member was replaced")
        os.unlink(member, dir_fd=directory)
    os.rmdir(name, dir_fd=state)


def measure(root: Path, **limits) -> dict:
    ScanBudget(**limits)  # Reject invalid budgets before allocating state.
    root = checked_path(root)
    if not root.is_dir():
        raise ValueError(f"unsafe benchmark root: {root}")
    name = "bench-" + secrets.token_hex(12)
    folder = root / ".fixmem" / name
    database = folder / "index.sqlite3"
    removed = False
    cleanup_error = None
    warm = None
    size = 0
    with pinned_directory(folder.parent, create=True) as state:
        os.mkdir(name, 0o700, dir_fd=state)
        with pinned_directory(Path(name), state) as directory:
            try:
                cold = _scan(root, database, limits)
                if cold["complete"]:
                    warm = _scan(root, database, limits)
                size = sum(info.st_size for info in _members(directory).values())
            finally:
                try:
                    _release(state, name, directory)
                    try:
                        os.stat(name, dir_fd=state, follow_symlinks=False)
                    except FileNotFoundError:
                        removed = True
                    else:
                        cleanup_error = "benchmark directory remains after cleanup"
                except OSError as error:
                    cleanup_error = str(error)

    peak = max((row.get("peakRssBytes") or 0 for row in (cold, warm) if row), default=0) or None
    stable = bool(warm and warm["complete"] and warm["reused"] == cold["rootEntries"]
                  and cold["rootEntries"] == warm["rootEntries"])
    return {
        "schema": "fixmem.benchmark/v1", "root": str(root), "entries": cold.get("rootEntries", 0),
        "cold": cold, "warm": warm, "coldSeconds": cold.get("seconds"),
        "warmSeconds": warm.get("seconds") if warm else None,
        "coldEntriesPerSecond": _rate(cold), "warmEntriesPerSecond": _rate(warm),
        "warmReused": warm.get("reused", 0) if warm else 0,
        "complete": stable and removed,
        "coldStoppedReason": cold["stoppedReason"],
        "warmStoppedReason": warm["stoppedReason"] if warm else "cold-incomplete",
        "databaseBytes": size, "peakRssBytes": peak, "stableInventory": stable,
        "benchmarkDatabaseRemoved": removed, "cleanupError": cleanup_error,
        "remainingDirectory": None if removed else str(folder), "projectDataReadOnly": True,
    }
