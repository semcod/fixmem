"""Storage measurement, .cache matching and explicit receipted cleanup."""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from . import cachefile, safety


def _safe_relative(root: Path, relative: str) -> Path | None:
    """Return the path itself, never the target of a symlink on the way to it."""
    if not relative or relative.startswith("/") or ".." in relative.split("/"):
        return None
    candidate = root / relative
    if candidate == root or candidate.parent.resolve() != candidate.parent:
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


DISCOVERY_SKIP = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", ".tox", ".nox",
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "work", "runs",
    "build", "dist", ".worktrees", ".subactor",
}


PROJECT_MARKERS = (
    ".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod",
    "composer.json", "pom.xml", "build.gradle", "build.gradle.kts", "Makefile",
    "setup.py", "setup.cfg",
)


def _is_project_directory(path: Path) -> bool:
    cache = path / ".cache"
    try:
        if cache.is_file() or cache.is_symlink():
            return True
    except OSError:
        pass
    for marker in PROJECT_MARKERS:
        try:
            if (path / marker).exists() or (path / marker).is_symlink():
                return True
        except OSError:
            continue
    return False


def _has(path: Path, name: str) -> bool:
    try:
        return os.path.lexists(path / name)
    except OSError:
        return False


def _has_cache(path: Path) -> bool:
    cache = path / ".cache"
    return cache.is_file() or cache.is_symlink()


def discover_projects(root: Path, *, max_depth: int = 4, require_cache: bool = True) -> list[Path]:
    """Find project roots.

    With ``require_cache=True`` only directories with a regular .cache are
    returned.  With ``require_cache=False`` Git repositories and projects with
    common manifests are included even when they have no .cache yet.  A folder
    with a manifest that only groups such projects is not a project itself.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")

    def walk(current: Path, depth: int) -> list[Path]:
        if _has_cache(current):
            return [current]
        if _has(current, ".git") and (depth or not require_cache):
            return [] if require_cache else [current]
        found: list[Path] = []
        if depth <= max_depth:
            try:
                entries = sorted(current.iterdir(), key=lambda item: item.name)
            except OSError:
                entries = []
            for entry in entries:
                if entry.name.startswith(".") or entry.name in DISCOVERY_SKIP:
                    continue
                try:
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                except OSError:
                    continue
                found += walk(entry, depth + 1)
        if not require_cache and _is_project_directory(current) and not any(
                _has(item, ".git") or _has_cache(item) for item in found):
            return [current]
        return found

    return walk(root, 0)


def scan_workspace(root: Path, *, max_depth: int = 4) -> dict[str, Any]:
    root = Path(root).resolve()
    projects = discover_projects(root, max_depth=max_depth)
    results = []
    for project in projects:
        result = scan_project(project)
        result["projectRoot"] = str(project)
        results.append(result)
    return {
        "schema": "fixmem.workspace-scan/v1",
        "root": str(root),
        "passed": all(item.get("passed") for item in results) if results else True,
        "projects": results,
        "projectCount": len(results),
        "totals": {
            "matches": sum(item.get("totals", {}).get("matches", 0) for item in results),
            "logical_bytes": sum(item.get("totals", {}).get("logical_bytes", 0) for item in results),
            "allocated_bytes": sum(item.get("totals", {}).get("allocated_bytes", 0) for item in results),
            "owned_allocated_bytes": sum(item.get("totals", {}).get("owned_allocated_bytes", 0) for item in results),
        },
        "read_only": True,
    }


def cleanup_workspace_plan(root: Path, *, max_depth: int = 4, include_manual: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    projects = discover_projects(root, max_depth=max_depth)
    results = []
    for project in projects:
        plan = cleanup_plan(project, include_manual=include_manual)
        plan["projectRoot"] = str(project)
        results.append(plan)
    return {
        "schema": "fixmem.workspace-cleanup-plan/v1",
        "root": str(root),
        "passed": all(item.get("passed", False) for item in results) if results else True,
        "projects": results,
        "projectCount": len(results),
        "potential_owned_allocated_bytes": sum(
            item.get("potential_owned_allocated_bytes", 0) for item in results
        ),
        "dry_run": True,
    }


def apply_workspace_cleanup(root: Path, *, confirmed: bool = False, max_depth: int = 4,
                            include_manual: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    if not confirmed:
        raise ValueError("apply requires explicit confirmation (--yes)")
    projects = discover_projects(root, max_depth=max_depth)
    receipts = []
    for project in projects:
        try:
            receipts.append(apply_cleanup(project, confirmed=True, include_manual=include_manual))
        except (OSError, ValueError) as error:
            receipts.append({
                "schema": "fixmem.cleanup-receipt/v1", "root": str(project),
                "dry_run": False, "removed": [], "failed": [{"error": str(error)}],
                "freed_owned_allocated_bytes": 0,
            })
    return {
        "schema": "fixmem.workspace-cleanup-receipt/v1",
        "recordedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": str(root),
        "dry_run": False,
        "projects": receipts,
        "projectCount": len(receipts),
        "removed": sum(len(item.get("removed", [])) for item in receipts),
        "failed": sum(len(item.get("failed", [])) for item in receipts),
        "freed_owned_allocated_bytes": sum(
            item.get("freed_owned_allocated_bytes", 0) for item in receipts
        ),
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


def _strictest(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick the most protective of the entries that match one path."""
    def rank(entry: dict[str, Any]) -> int:
        if entry["disposition"] not in {"temporary", "generated"}:
            return 0
        if entry["cleanup"] != "after-success":
            return 1
        return 2 if entry["disposition"] == "temporary" else 3

    return min(entries, key=rank)


def cleanup_plan(root: Path, *, include_manual: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    try:
        document = cachefile.load_cache(root)
    except (OSError, ValueError) as error:
        return {"schema": "fixmem.cleanup-plan/v1", "root": str(root), "passed": False,
                "error": str(error), "candidates": [], "skipped": []}
    matches: dict[str, list[dict[str, Any]]] = {}
    for match in cachefile.match_entries(root, document):
        matches.setdefault(match["path"], []).append(match["entry"])
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    warnings: list[str] = []
    opened, hidden = safety.open_paths()
    if hidden:
        warnings.append(f"open files of {hidden} processes of other users are not visible")
    ordered = sorted(opened)
    git = safety.GitIndex()
    images: safety.DiskImages | None = None
    for relative, entries in matches.items():
        entry = _strictest(entries)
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
        reason = safety.check_candidate(path, relative, entry, git=git, opened=ordered)
        if reason is None:
            images = images or safety.DiskImages(root)
            reason = images.problem(path)
        if reason:
            skipped.append({"path": relative, "reason": reason})
            continue
        usage = measure_path(path)
        if entry["cleanup"] != "after-success" and not include_manual:
            skipped.append({"path": relative, "reason": "manual-review", **usage})
            continue
        try:
            info = os.lstat(path)
            observation = {"dev": info.st_dev, "ino": info.st_ino,
                           "mtimeNs": info.st_mtime_ns, "bytes": info.st_size}
        except OSError:
            observation = None
        candidates.append({
            "path": relative,
            "pattern": entry["pattern"],
            "disposition": entry["disposition"],
            "cleanup": entry["cleanup"],
            "reason": entry["reason"],
            "observation": observation,
            **usage,
        })
    if images and images.unreadable:
        warnings.append(f"{len(images.unreadable)} unreadable paths may hold disk images, first: {images.unreadable[0]}")
    # Removing a folder would also remove every path inside it that has to stay.
    holders = {parent.as_posix() for item in skipped for parent in Path(item["path"]).parents}
    kept: list[dict[str, Any]] = []
    kept_paths: set[str] = set()
    for item in sorted(candidates, key=lambda row: (len(Path(row["path"]).parts), row["path"])):
        if item["path"] in holders:
            skipped.append({"path": item["path"], "reason": "contains-skipped-path"})
        elif any(parent.as_posix() in kept_paths for parent in Path(item["path"]).parents):
            skipped.append({"path": item["path"], "reason": "covered-by-parent"})
        else:
            kept.append(item)
            kept_paths.add(item["path"])
    return {
        "schema": "fixmem.cleanup-plan/v1",
        "root": str(root),
        "passed": True,
        "candidates": kept,
        "skipped": skipped,
        "warnings": warnings,
        "potential_owned_allocated_bytes": sum(item["owned_allocated_bytes"] for item in kept),
        "dry_run": True,
    }


def _write_receipt(path: Path, receipt: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _remove(root: Path, item: dict[str, Any]) -> str | None:
    """Remove one planned path; return the error when it stays."""
    path = _safe_relative(root, item["path"])
    if path is None:
        return "unsafe-path"
    try:
        current = os.lstat(path)
        before = item["observation"]
        if before is None or (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size) != (
                before["dev"], before["ino"], before["mtimeNs"], before["bytes"]):
            return "path changed after plan"
        if stat.S_ISDIR(current.st_mode):
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError as error:
        return str(error)
    return None


def apply_cleanup(root: Path, *, confirmed: bool = False, include_manual: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    if not confirmed:
        raise ValueError("apply requires explicit confirmation (--yes)")
    plan = cleanup_plan(root, include_manual=include_manual)
    if not plan.get("passed"):
        return plan
    now = time.gmtime()
    receipt: dict[str, Any] = {
        "schema": "fixmem.cleanup-receipt/v1",
        "recordedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", now),
        "root": str(root),
        "dry_run": False,
        "status": "started",
        "planned": [item["path"] for item in plan["candidates"]],
        "removed": [],
        "failed": [],
        "skipped": plan["skipped"],
        "warnings": plan["warnings"],
        "freed_owned_allocated_bytes": 0,
    }
    path = root / ".fixmem" / "receipts" / f"{time.strftime('%Y%m%dT%H%M%SZ', now)}-{os.getpid()}.json"

    def record() -> None:
        try:
            _write_receipt(path, receipt)
            receipt["receipt"] = str(path.relative_to(root))
        except OSError as error:
            # A full disk is the main reason to clean, so it must not stop the cleanup.
            receipt["warnings"].append(f"receipt not written: {error}")

    record()
    try:
        for item in plan["candidates"]:
            error = _remove(root, item)
            if error:
                receipt["failed"].append({"path": item["path"], "error": error})
            else:
                receipt["removed"].append({**item, "removed": True})
                receipt["freed_owned_allocated_bytes"] += item["owned_allocated_bytes"]
        receipt["status"] = "finished"
    finally:
        if receipt["status"] != "finished":
            receipt["status"] = "interrupted"
        record()
    return receipt
