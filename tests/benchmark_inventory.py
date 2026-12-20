"""Opt-in benchmark. Only create and clean files in a private temporary fixture."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import (
    InventoryWatch, accounting, analyze_project, audit_project, benchmark_index, build_inventory_index, discover_projects,
    open_inventory, write_cache,
)
from fixmem.benchmark import peak_rss_bytes, require_backend
from fixmem.budget import ScanBudget, storage_bytes


def peak_kibibytes() -> int:
    peak = peak_rss_bytes()
    if peak is None:
        raise RuntimeError("peak resident memory is unavailable on this system")
    return (peak + 1023) // 1024


def record(label, scan, **kwargs):
    started = time.monotonic()
    initial = storage_bytes()
    report = scan(**kwargs)
    io = storage_bytes()
    row = {name: report.get(name) for name in (
        "complete", "stoppedReason", "scanned", "added", "removed", "changed",
        "reused", "rootEntries", "incremental", "watchFallback", "generation",
    )}
    row.update(phase=label, elapsed=round(time.monotonic() - started, 6),
               cpu=report["resources"]["cpuSeconds"],
               peakKiB=peak_kibibytes(),
               databaseBytes=Path(report["database"]).stat().st_size,
               ioBytes=io - initial if initial is not None and io is not None else None)
    print(json.dumps(row, sort_keys=True), flush=True)
    if not report["complete"] or row["peakKiB"] > kwargs["max_memory_mb"] * 1024:
        raise RuntimeError(f"{label} failed the memory or completion goal")
    return report, row


def measure_usage(root: Path, directories: int, expected: int, report: dict, memory_mib: int) -> None:
    paths = [root / str(i) for i in range(directories)]
    paths.extend([root / "0/0", root / "0/new"])
    with open_inventory(report) as indexed:
        for label, inventory in (("indexed-usage", indexed), ("live-usage", None)):
            start = time.monotonic()
            figures = accounting.measure({root: paths}, inventory=inventory)
            peak_kib = peak_kibibytes()
            print(json.dumps({"phase": label, "elapsed": round(time.monotonic() - start, 6),
                              "peakKiB": peak_kib, **figures.total.report()}, sort_keys=True), flush=True)
            if (figures.total.files != expected or figures.total.logical_bytes != 10
                    or figures.paths[root / "0/0"].logical_bytes != 7 or peak_kib > memory_mib * 1024):
                raise RuntimeError(f"{label} failed the memory or accounting goal")


def measure_audit(root: Path, expected: int, report: dict, memory_mib: int) -> None:
    started = time.monotonic()
    budget = ScanBudget(max_memory_mb=memory_mib)
    with open_inventory(report, budget=budget) as inventory:
        summary = audit_project(root, inventory=inventory)
    elapsed = time.monotonic() - started
    peak_kib = peak_kibibytes()
    check, = summary["declarationChecks"]
    print(json.dumps({"phase": "indexed-audit", "elapsed": round(elapsed, 6), "peakKiB": peak_kib,
                      "matches": check["matches"], "invalid": check["invalidCount"],
                      "cpu": budget.usage()["cpuSeconds"]}, sort_keys=True), flush=True)
    if check["matches"] != expected or check["invalidCount"] or peak_kib > memory_mib * 1024:
        raise RuntimeError("indexed audit failed the memory or validation goal")
    for label, call in (
        ("live-discovery", lambda: discover_projects(root, require_cache=False, include_nested=True) == [root]),
        ("live-analysis", lambda: analyze_project(root)["complete"]),
        ("live-audit", lambda: audit_project(root)["declarationChecks"] == summary["declarationChecks"]),
    ):
        started = time.monotonic()
        passed = call()
        peak_kib = peak_kibibytes()
        print(json.dumps({"phase": label, "elapsed": round(time.monotonic() - started, 6),
                          "peakKiB": peak_kib, "passed": passed}, sort_keys=True), flush=True)
        if not passed or peak_kib > memory_mib * 1024:
            raise RuntimeError(f"{label} failed the memory or consistency goal")


def benchmark(root: Path, count: int, width: int, memory_mib: int, require_events: bool,
              measure: bool = False, audit: bool = False, isolated: bool = False,
              checkpoint: bool = False) -> None:
    directories = math.ceil(count / width)
    for folder in range(directories):
        directory = root / str(folder)
        directory.mkdir()
        fd = os.open(directory, os.O_DIRECTORY)
        try:
            for number in range(min(width, count - width * folder)):
                os.close(os.open(str(number), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd))
        finally:
            os.close(fd)
    if audit:
        write_cache(root, [{"pattern": "[0-9]*/*", "kind": "file", "disposition": "generated",
                            "cleanup": "manual", "reason": "Synthetic benchmark data"}])
    total = count + directories + int(audit)
    limits = {"max_files": total + 10, "max_memory_mb": memory_mib}
    if isolated:
        report = benchmark_index(root, **limits)
        print(json.dumps({"phase": "isolated-workers", **report}, sort_keys=True), flush=True)
        if (not report["complete"] or report["entries"] != total or report["warmReused"] != total
                or report["cold"]["pid"] == report["warm"]["pid"]):
            raise RuntimeError("cold/warm isolation, completeness, memory or cleanup gate failed")
    cold, _ = record("cold", build_inventory_index, root=root, **limits)
    if cold["added"] != total:
        raise RuntimeError("cold scan lost entries")
    if checkpoint:
        cut = build_inventory_index(root, max_files=total // 2, max_memory_mb=memory_mib)
        print(json.dumps({"phase": "checkpoint", **{k: cut[k] for k in (
            "scanned", "complete", "rootEntries", "generation", "stoppedReason", "pendingDirectories",
        )}}, sort_keys=True), flush=True)
        if (cut["complete"] or cut["scanned"] != total // 2 or cut["stoppedReason"] != "max-files"
                or cut["rootEntries"] != total or not cut["pendingDirectories"]):
            raise RuntimeError("checkpoint failed to preserve the published inventory")
        restored, _ = record("resume", build_inventory_index, root=root, resume=True, **limits)
        if (not restored["resumed"] or restored["generation"] != cut["generation"]
                or restored["rootEntries"] != total or cut["scanned"] + restored["scanned"] != total):
            raise RuntimeError("resume lost or recounted entries")
    with InventoryWatch(root) as session:
        warm, _ = record("warm", session.refresh, **limits)
        if warm["reused"] != total:
            raise RuntimeError("unchanged baseline should reuse every row")
        target = root / "0/0"
        target.write_bytes(b"changed")
        removed = root / "0/1"
        removed.unlink()
        (root / "0/new").write_bytes(b"new")
        updated, sample = record("incremental", session.refresh, capture_changes=True, **limits)
        with open_inventory(updated) as inventory:
            if (inventory.measure(target)["logical_bytes"] != 7 or inventory.measure(removed)
                    or inventory.measure(root / "0/new")["logical_bytes"] != 3):
                raise RuntimeError("incremental values differ from filesystem")
        if (updated["rootEntries"] != total or updated["changes"] != {
            "created": {"0/new": "file"}, "modified": ["0/0"], "deleted": ["0/1"], "stoppedReason": None,
        }):
            raise RuntimeError("incorrect event diff")
        if require_events and (not updated["incremental"] or sample["elapsed"] >= 5 or updated["scanned"] > 4):
            raise RuntimeError("event refresh must touch at most four entries and finish within five seconds")
    check, _ = record("full-verification", build_inventory_index, root=root, **limits)
    if check["reused"] != total or check["removed"]:
        raise RuntimeError("the independent full traversal found missed changes")
    if measure:
        measure_usage(root, directories, count, check, memory_mib)
    if audit:
        measure_audit(root, count, check, memory_mib)


def _release_fixture(parent: int, count: int, width: int) -> None:
    """Release synthetic names by number so rmtree never buffers a million entries."""
    for folder in range(math.ceil(count / width)):
        try:
            fd = os.open(str(folder), os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except FileNotFoundError:
            continue
        try:
            for number in range(min(width, count - width * folder)):
                try:
                    os.unlink(str(number), dir_fd=fd)
                except FileNotFoundError:
                    pass
            if folder == 0:
                try:
                    os.unlink("new", dir_fd=fd)
                except FileNotFoundError:
                    pass
        finally:
            os.close(fd)
        os.rmdir(str(folder), dir_fd=parent)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True, help="Existing scratch filesystem")
    parser.add_argument("--files", type=int, default=1_000_000)
    parser.add_argument("--width", type=int, default=1000)
    parser.add_argument("--memory-mib", type=int, default=64)
    parser.add_argument("--require-events", action="store_true")
    parser.add_argument("--measure", action="store_true", help="Also compare indexed and live overlap accounting")
    parser.add_argument("--audit", action="store_true", help="Validate one glob that matches every payload file")
    parser.add_argument("--isolated", action="store_true", help="Also run the independent bench workers")
    parser.add_argument("--checkpoint", action="store_true", help="Stop halfway through an unchanged inventory and resume")
    args = parser.parse_args()
    if args.files < 2 or args.width < 2 or args.memory_mib < 1:
        parser.error("need at least two files, width two and a positive memory limit")
    try:
        require_backend()
        peak_kibibytes()
    except (ValueError, RuntimeError) as error:
        parser.error(str(error))
    if args.require_events and sys.platform != "linux":
        parser.error("--require-events needs Linux inotify")
    with tempfile.TemporaryDirectory(dir=args.directory.resolve(strict=True), prefix="fixmem-benchmark-") as folder:
        parent = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            benchmark(Path(folder), args.files, args.width, args.memory_mib, args.require_events,
                      args.measure, args.audit, args.isolated, args.checkpoint)
        finally:
            try:
                _release_fixture(parent, args.files, args.width)
            finally:
                os.close(parent)
    peak_kib = peak_kibibytes()
    print(json.dumps({"phase": "after-fixture", "peakKiB": peak_kib}, sort_keys=True), flush=True)
    if peak_kib > args.memory_mib * 1024:
        raise RuntimeError("benchmark exceeded the memory goal including teardown")
