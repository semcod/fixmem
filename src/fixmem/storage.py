"""Storage measurement, .cache matching and explicit receipted cleanup."""

from __future__ import annotations

import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from . import cachefile


def _safe_relative(root: Path, relative: str) -> Path | None:
    if not relative or relative.startswith("/") or ".." in relative.split("/"):
        return None
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        return None
    return candidate


def measure_path(path: Path) -> dict[str, int]:
    path = Path(path)
    try:
        info = os.lstat(path)
    except OSError:
        return {"files": 0, "logical_bytes": 0, "allocated_bytes": 0, "owned_allocated_bytes": 0}
    if stat.S_ISLNK(info.st_mode):
        return {"files": 1, "logical_bytes": info.st_size, "allocated_bytes": info.st_blocks * 512,
                "owned_allocated_bytes": info.st_blocks * 512 if info.st_nlink == 1 else 0}
    if not stat.S_ISDIR(info.st_mode):
        return {"files": 1, "logical_bytes": info.st_size, "allocated_bytes": info.st_blocks * 512,
                "owned_allocated_bytes": info.st_blocks * 512 if info.st_nlink == 1 else 0}
    files = logical = allocated = owned = 0
    seen: set[tuple[int, int]] = set()
    for current, dirs, names in os.walk(path, followlinks=False):
        for name in names:
            file_path = Path(current) / name
            try:
                child = os.lstat(file_path)
            except OSError:
                continue
            if not stat.S_ISREG(child.st_mode):
                continue
            files += 1
            logical += child.st_size
            allocated += child.st_blocks * 512
            key = (child.st_dev, child.st_ino)
            if key not in seen:
                seen.add(key)
                if child.st_nlink == 1:
                    owned += child.st_blocks * 512
    return {"files": files, "logical_bytes": logical, "allocated_bytes": allocated,
            "owned_allocated_bytes": owned}


def storage_status(root: Path) -> dict[str, Any]:
    root = Path(root).resolve()
    usage = shutil.disk_usage(root)
    return {
        "schema": "fixmem.storage-status/v1",
        "root": str(root),
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "percent": round(100.0 * usage.used / usage.total, 1) if usage.total else 0.0,
        "read_only": True,
    }


def scan_project(root: Path) -> dict[str, Any]:
    root = Path(root).resolve()
    try:
        document = cachefile.load_cache(root)
    except (OSError, ValueError) as error:
        return {"schema": "fixmem.project-scan/v1", "root": str(root), "passed": False,
                "error": str(error), "entries": [], "matches": []}
    entries = []
    seen: set[str] = set()
    for match in cachefile.match_entries(root, document):
        relative = match["path"]
        if relative in seen:
            continue
        seen.add(relative)
        path = root / relative
        usage = measure_path(path)
        entries.append({
            "path": relative,
            "pattern": match["pattern"],
            "kind": match["entry"]["kind"],
            "disposition": match["entry"]["disposition"],
            "cleanup": match["entry"]["cleanup"],
            "is_symlink": match["is_symlink"],
            **usage,
        })
    return {
        "schema": "fixmem.project-scan/v1",
        "root": str(root),
        "passed": True,
        "project": document.get("project"),
        "entries": entries,
        "totals": {
            "matches": len(entries),
            "logical_bytes": sum(item["logical_bytes"] for item in entries),
            "allocated_bytes": sum(item["allocated_bytes"] for item in entries),
            "owned_allocated_bytes": sum(item["owned_allocated_bytes"] for item in entries),
        },
        "read_only": True,
    }


def explicit_cleanup_audit(root: Path, days: int = 7, store_depth: int = 5) -> dict[str, Any]:
    from .state_retention import scan_state_retention

    stores = scan_state_retention(days, roots=[Path.home() / ".local/state", Path.home() / ".local/share"])
    return {
        "schema": "fixmem.state-retention/v1",
        "roots": [str(Path.home() / ".local/state"), str(Path.home() / ".local/share")],
        "stores": [
            {"path": str(store.path), "reclaimable_bytes": store.reclaimable_bytes,
             "old_days": len(store.old_days), "kept_days": store.kept_days}
            for store in stores
        ],
        "days": days,
        "read_only": True,
    }


def cleanup_plan(root: Path) -> dict[str, Any]:
    root = Path(root).resolve()
    try:
        document = cachefile.load_cache(root)
    except (OSError, ValueError) as error:
        return {"schema": "fixmem.cleanup-plan/v1", "root": str(root), "passed": False,
                "error": str(error), "candidates": [], "skipped": []}
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in cachefile.match_entries(root, document):
        relative = match["path"]
        entry = match["entry"]
        if relative in seen:
            continue
        seen.add(relative)
        if entry["disposition"] not in {"temporary", "generated"}:
            skipped.append({"path": relative, "reason": f"disposition={entry['disposition']}"})
            continue
        path = _safe_relative(root, relative)
        if path is None:
            skipped.append({"path": relative, "reason": "unsafe-path"})
            continue
        if path.is_symlink():
            skipped.append({"path": relative, "reason": "symlink"})
            continue
        if any(part in {".git", ".subactor", ".worktrees"} for part in Path(relative).parts):
            skipped.append({"path": relative, "reason": "protected-prefix"})
            continue
        usage = measure_path(path)
        candidates.append({
            "path": relative,
            "pattern": match["pattern"],
            "disposition": entry["disposition"],
            "cleanup": entry["cleanup"],
            "reason": entry["reason"],
            **usage,
        })
    return {
        "schema": "fixmem.cleanup-plan/v1",
        "root": str(root),
        "passed": True,
        "candidates": candidates,
        "skipped": skipped,
        "potential_owned_allocated_bytes": sum(item["owned_allocated_bytes"] for item in candidates),
        "dry_run": True,
    }


def apply_cleanup(root: Path, *, confirmed: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    if not confirmed:
        raise ValueError("apply requires explicit confirmation (--yes)")
    plan = cleanup_plan(root)
    if not plan.get("passed"):
        return plan
    receipt = {
        "schema": "fixmem.cleanup-receipt/v1",
        "recordedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": str(root),
        "dry_run": False,
        "removed": [],
        "failed": [],
    }
    for item in plan["candidates"]:
        path = _safe_relative(root, item["path"])
        if path is None:
            receipt["failed"].append({"path": item["path"], "error": "unsafe-path"})
            continue
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            else:
                continue
            receipt["removed"].append({**item, "removed": True})
        except OSError as error:
            receipt["failed"].append({"path": item["path"], "error": str(error)})
    receipt["freed_owned_allocated_bytes"] = sum(
        item.get("owned_allocated_bytes", 0) for item in receipt["removed"]
    )
    receipt_path = root / ".fixmem" / "receipts" / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + ".json")
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(__import__("json").dumps(receipt, indent=2) + "\n", encoding="utf-8")
    receipt["receipt"] = str(receipt_path.relative_to(root))
    return receipt
