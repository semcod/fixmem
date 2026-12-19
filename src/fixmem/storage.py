"""Storage measurement, .cache matching and explicit receipted cleanup."""

from __future__ import annotations

import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from . import cachefile, safety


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


def discover_projects(root: Path, *, max_depth: int = 4, require_cache: bool = True) -> list[Path]:
    """Find descendant project roots.

    With ``require_cache=True`` only directories with a regular .cache are
    returned.  With ``require_cache=False`` Git repositories and projects with
    common manifests are included even when they have no .cache yet.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    if require_cache:
        root_cache = root / ".cache"
        if root_cache.is_file() or root_cache.is_symlink():
            return [root]
    elif _is_project_directory(root):
        return [root]
    found: list[Path] = []

    def walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(current.iterdir(), key=lambda item: item.name)
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name in DISCOVERY_SKIP:
                continue
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
            except OSError:
                continue
            cache = entry / ".cache"
            try:
                has_cache = cache.is_file() or cache.is_symlink()
            except OSError:
                has_cache = False
            try:
                has_git = (entry / ".git").exists() or (entry / ".git").is_symlink()
            except OSError:
                has_git = False
            if require_cache:
                if has_cache:
                    found.append(entry.resolve())
                    continue
                if has_git:
                    continue
            else:
                if has_cache or has_git or _is_project_directory(entry):
                    found.append(entry.resolve())
                    continue
            walk(entry, depth + 1)

    walk(root, 0)
    return found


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


def cleanup_workspace_plan(root: Path, *, max_depth: int = 4) -> dict[str, Any]:
    root = Path(root).resolve()
    projects = discover_projects(root, max_depth=max_depth)
    results = []
    for project in projects:
        plan = cleanup_plan(project)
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


def apply_workspace_cleanup(root: Path, *, confirmed: bool = False, max_depth: int = 4) -> dict[str, Any]:
    root = Path(root).resolve()
    if not confirmed:
        raise ValueError("apply requires explicit confirmation (--yes)")
    projects = discover_projects(root, max_depth=max_depth)
    receipts = []
    for project in projects:
        try:
            receipts.append(apply_cleanup(project, confirmed=True))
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
    open_paths = safety.open_paths()
    tracked_paths = safety.git_tracked_paths(root)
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
        reason = safety.check_candidate(root, relative, entry, open_set=open_paths, tracked_paths=tracked_paths)
        if reason:
            skipped.append({"path": relative, "reason": reason})
            continue
        usage = measure_path(path)
        try:
            info = os.lstat(path)
            observation = {"dev": info.st_dev, "ino": info.st_ino,
                           "mtimeNs": info.st_mtime_ns, "bytes": info.st_size}
        except OSError:
            observation = None
        candidates.append({
            "path": relative,
            "pattern": match["pattern"],
            "disposition": entry["disposition"],
            "cleanup": entry["cleanup"],
            "reason": entry["reason"],
            "observation": observation,
            **usage,
        })
    kept: list[dict[str, Any]] = []
    kept_parts: list[tuple[str, ...]] = []
    for item in sorted(candidates, key=lambda row: (len(Path(row["path"]).parts), row["path"])):
        parts = Path(item["path"]).parts
        if any(len(parts) > len(parent) and parts[:len(parent)] == parent for parent in kept_parts):
            skipped.append({"path": item["path"], "reason": "covered-by-parent"})
            continue
        kept.append(item)
        kept_parts.append(parts)
    candidates = kept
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
            if item.get("observation"):
                current = os.lstat(path)
                before = item["observation"]
                if (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size) != (
                    before["dev"], before["ino"], before["mtimeNs"], before["bytes"]
                ):
                    receipt["failed"].append({"path": item["path"], "error": "path changed after plan"})
                    continue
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
