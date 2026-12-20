"""Storage measurement, .cache matching and explicit receipted cleanup."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import stat
import time
from collections.abc import Sequence
from contextlib import closing, nullcontext
from pathlib import Path
from typing import Any

from . import accounting, cachefile, compose, mounts, patterns, safety
from .fileio import atomic_write, check_parents, checked_path, directory_entries, linked, pinned_directory
from .inventory import Inventory
from .removal import CheckedTree, LinkUpdates, stamp


def _safe_relative(root: Path, relative: str) -> Path | None:
    """Return the path itself, never the target of a symlink on the way to it."""
    if not relative or relative.startswith("/") or ".." in relative.split("/"):
        return None
    candidate = root / relative
    try:
        if candidate == root or candidate.parent.resolve(strict=True) != candidate.parent:
            return None
    except (OSError, RuntimeError):
        return None
    return candidate


def measure_path(path: Path) -> dict[str, int]:
    """Count names for one path, with no in-memory inode set for single-link files."""
    usage = accounting.Usage()
    try:
        for _, size, allocated, links, _, _ in accounting.live_files(Path(path).absolute()):
            usage.add(size, allocated, links)
    except (OSError, ValueError):
        pass
    return usage.report()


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
    "setup.py", "setup.cfg", *compose.FILES,
)


def has_project_marker(path: Path) -> bool:
    for marker in PROJECT_MARKERS:
        try:
            if (path / marker).exists() or (path / marker).is_symlink():
                return True
        except OSError:
            continue
    return False


def _is_project_directory(path: Path) -> bool:
    cache = path / ".cache"
    try:
        if cache.is_file() or cache.is_symlink():
            return True
    except OSError:
        pass
    return has_project_marker(path)


def _has(path: Path, name: str) -> bool:
    try:
        return os.path.lexists(path / name)
    except OSError:
        return False


def _has_cache(path: Path) -> bool:
    cache = path / ".cache"
    return cache.is_file() or cache.is_symlink()


def discover_projects(root: Path, *, max_depth: int = 4, require_cache: bool = True,
                      include_nested: bool = False, inventory: Inventory | None = None) -> list[Path]:
    """Find project roots.

    With ``require_cache=True`` only directories with a regular .cache are
    returned.  With ``require_cache=False`` Git repositories and projects with
    common manifests are included even when they have no .cache yet.  A folder
    with a manifest that only groups such projects is not a project itself.
    ``include_nested`` also returns projects inside a project or repository
    (monorepos) instead of stopping at the outer root.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")

    def walk(current: Path, depth: int) -> list[Path]:
        found: list[Path] = []
        has_cache = _has_cache(current)
        is_git = safety.has_git_repository_marker(current)
        if has_cache:
            found.append(current)
            if not include_nested:
                return found
        elif is_git and depth and require_cache and not include_nested:
            return []
        elif is_git and (depth or not require_cache):
            if not require_cache:
                found.append(current)
                if not include_nested:
                    return found
            elif not include_nested:
                return []
        if depth < max_depth:
            names = (inventory.children(current, "directory") if inventory is not None else
                     (name for name, folder, link in directory_entries(current) if folder and not link))
            for name in names:
                if name.startswith(".") or name in DISCOVERY_SKIP:
                    continue
                entry = current / name
                info = entry.lstat()
                if linked(info) or not stat.S_ISDIR(info.st_mode):
                    raise OSError(f"project directory changed during discovery: {entry}")
                found += walk(entry, depth + 1)
        if not require_cache and not has_cache and not is_git and _is_project_directory(current):
            if include_nested:
                found.insert(0, current)
            elif not any(safety.has_git_repository_marker(item) or _has_cache(item) for item in found):
                return [current]
        return found

    return sorted(walk(root, 0), key=lambda path: path.parts)

def _measure_reports(results, key, *, inventory=None, extra=()):
    groups = {Path(result["root"]): [Path(result["root"]) / item["path"] for item in result[key]]
              for result in results if result["passed"]}
    try:
        measured = accounting.measure(groups, inventory=inventory, extra=extra)
    except OSError as error:
        # Never return partial totals or actionable candidates from a failed measurement.
        for result in results:
            if result["passed"]:
                result.update(passed=False, error=f"measurement incomplete: {error}")
                result[key] = []
        return {"matches": 0, **accounting.Usage().report()}
    matches = 0
    for result in results:
        if not result["passed"]:
            continue
        project = Path(result["root"])
        for item in result[key]:
            item.update(measured.paths[project / item["path"]].report())
            if inventory is not None:
                item["inventoryGeneration"] = inventory.generation
        for item in result.get("skipped", ()):
            if item["reason"] == "manual-review":
                item.update(measured.paths[project / item["path"]].report())
        count = len(result[key])
        matches += count
        result["totals"] = {"matches": count, **measured.projects[project].report()}
    return {"matches": matches, **measured.total.report()}


def scan_workspace(root: Path, *, max_depth: int = 4, include_nested: bool = False,
                   inventory: Inventory | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    projects = discover_projects(root, max_depth=max_depth, include_nested=include_nested, inventory=inventory)
    results = []
    for project in projects:
        result = _scan_entries(project, inventory)
        result["projectRoot"] = str(project)
        results.append(result)
    totals = _measure_reports(results, "entries", inventory=inventory)
    return {
        "schema": "fixmem.workspace-scan/v1",
        "root": str(root),
        "passed": all(item.get("passed") for item in results),
        "projects": results,
        "projectCount": len(results),
        "totals": totals,
        "read_only": True,
    }


def _plan_hash(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def cleanup_workspace_plan(root: Path, *, max_depth: int = 4, include_manual: bool = False,
                           allow_hidden_processes: bool = False,
                           image_roots: Sequence[Path] = (),
                           process_snapshot: tuple[set[str], int] | None = None,
                           git_index: safety.GitIndex | None = None,
                           inventory: Inventory | None = None) -> dict[str, Any]:
    root = checked_path(root)
    projects = discover_projects(root, max_depth=max_depth, inventory=inventory)
    snapshot = process_snapshot if process_snapshot is not None else safety.open_paths()
    git = git_index if git_index is not None else safety.GitIndex()
    results = []
    for project in projects:
        plan = _eligible(project, include_manual=include_manual, image_roots=image_roots,
                         allow_hidden_processes=allow_hidden_processes,
                         process_snapshot=snapshot, git_index=git)
        plan["projectRoot"] = str(project)
        results.append(plan)
    totals = _finish_plans(results, inventory)
    payload = {
        "schema": "fixmem.workspace-cleanup-plan/v1",
        "root": str(root),
        "passed": all(item.get("passed", False) for item in results) if results else True,
        "projects": results,
        "projectCount": len(results),
        "totals": totals,
        "potential_owned_allocated_bytes": totals["owned_allocated_bytes"],
        "dry_run": True,
    }
    payload["planId"] = _plan_hash({
        "root": str(root),
        "projects": [{"root": item.get("root"), "planId": item.get("planId")} for item in results],
    })
    return payload


def apply_workspace_cleanup(root: Path, *, confirmed: bool = False, max_depth: int = 4,
                            include_manual: bool = False,
                            expected_plan_id: str | None = None,
                            allow_hidden_processes: bool = False,
                            allow_unreceipted: bool = False,
                            image_roots: Sequence[Path] = ()) -> dict[str, Any]:
    root = checked_path(root)
    if not confirmed:
        raise ValueError("apply requires explicit confirmation (--yes)")
    snapshot = safety.open_paths()
    git = safety.GitIndex()
    plan = cleanup_workspace_plan(root, max_depth=max_depth, include_manual=include_manual,
                                  image_roots=image_roots,
                                  allow_hidden_processes=allow_hidden_processes,
                                  process_snapshot=snapshot, git_index=git)
    recorded_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if expected_plan_id is not None and plan.get("planId") != expected_plan_id:
        return {
            "schema": "fixmem.workspace-cleanup-receipt/v1",
            "recordedAt": recorded_at,
            "root": str(root),
            "dry_run": False,
            "status": "plan-mismatch",
            "passed": False,
            "error": "cleanup plan changed: expected planId does not match the current plan",
            "expectedPlanId": expected_plan_id,
            "actualPlanId": plan.get("planId"),
            "projects": [],
            "projectCount": 0,
            "removed": 0,
            "failed": 0,
            "freed_owned_allocated_bytes": 0,
        }
    if not plan["passed"] or any(not item.get("planId") for item in plan["projects"]):
        return {
            "schema": "fixmem.workspace-cleanup-receipt/v1", "recordedAt": recorded_at,
            "root": str(root), "dry_run": False, "status": "incomplete-plan", "passed": False,
            "error": "workspace plan incomplete, no removals attempted",
            "projects": plan["projects"], "projectCount": plan["projectCount"],
            "removed": 0, "failed": 0, "freed_owned_allocated_bytes": 0,
        }
    receipts = []
    for project_plan in plan.get("projects", []):
        project = Path(project_plan["root"])
        try:
            receipts.append(apply_cleanup(
                project, confirmed=True, include_manual=include_manual, image_roots=image_roots,
                expected_plan_id=project_plan.get("planId"),
                allow_hidden_processes=allow_hidden_processes,
                allow_unreceipted=allow_unreceipted,
                process_snapshot=snapshot, git_index=git,
            ))
        except (OSError, ValueError) as error:
            receipts.append({
                "schema": "fixmem.cleanup-receipt/v1", "root": str(project),
                "dry_run": False, "status": "failed", "passed": False,
                "removed": [], "failed": [{"error": str(error)}],
                "freed_owned_allocated_bytes": 0,
            })
    payload = {
        "schema": "fixmem.workspace-cleanup-receipt/v1",
        "recordedAt": recorded_at,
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
    payload["passed"] = bool(receipts) and all(item.get("passed") for item in receipts)
    if not receipts:
        payload["passed"] = plan.get("passed", True)
    payload["status"] = "finished" if payload["passed"] else "failed"
    return payload


def scan_project(root: Path, *, inventory: Inventory | None = None) -> dict[str, Any]:
    result = _scan_entries(Path(root).resolve(), inventory)
    _measure_reports([result], "entries", inventory=inventory)
    return result


def _scan_entries(root: Path, inventory: Inventory | None) -> dict[str, Any]:
    try:
        document = cachefile.load_cache(root)
        matched = cachefile.match_entries(root, document, inventory=inventory)
    except (OSError, ValueError) as error:
        return {"schema": "fixmem.project-scan/v1", "root": str(root), "passed": False,
                "error": str(error), "entries": [], "matches": []}
    entries = []
    seen: set[str] = set()
    for match in matched:
        relative = match["path"]
        if relative in seen:
            continue
        seen.add(relative)
        path = _safe_relative(root, relative)
        if path is None:
            return {"schema": "fixmem.project-scan/v1", "root": str(root), "passed": False,
                    "error": f"unsafe path: {relative}", "entries": [], "matches": []}
        entries.append({
            "path": relative,
            "pattern": match["pattern"],
            "kind": match["entry"]["kind"],
            "disposition": match["entry"]["disposition"],
            "cleanup": match["entry"]["cleanup"],
            "is_symlink": match["is_symlink"],
        })
    return {
        "schema": "fixmem.project-scan/v1",
        "root": str(root),
        "passed": True,
        "project": document.get("project"),
        "entries": entries,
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


def cleanup_plan(root: Path, *, include_manual: bool = False,
                 allow_hidden_processes: bool = False,
                 image_roots: Sequence[Path] = (),
                 process_snapshot: tuple[set[str], int] | None = None,
                 git_index: safety.GitIndex | None = None,
                 inventory: Inventory | None = None) -> dict[str, Any]:
    plan = _eligible(root, include_manual=include_manual, allow_hidden_processes=allow_hidden_processes,
                     image_roots=image_roots, process_snapshot=process_snapshot, git_index=git_index)
    _finish_plans([plan], inventory)
    return plan


def _finish_plans(plans, inventory):
    manual = (Path(plan["root"]) / row["path"] for plan in plans for row in plan["skipped"]
              if row["reason"] == "manual-review")
    totals = _measure_reports(plans, "candidates", inventory=inventory, extra=manual)
    for plan in plans:
        if not plan["passed"]:
            continue
        plan["potential_owned_allocated_bytes"] = plan["totals"]["owned_allocated_bytes"]
        # Published plan identities describe the same live candidates regardless
        # of which inventory supplied their measurements.
        rows = [{key: value for key, value in item.items() if key != "inventoryGeneration"}
                for item in plan["candidates"]]
        plan["planId"] = _plan_hash({"root": plan["root"], "candidates": rows})
    return totals


class CandidateChecks:
    """Live per-project checks shared by cleanup plans and path explanations."""

    def __init__(self, root: Path, opened: set[str], *, git: safety.GitIndex | None = None,
                 image_roots: Sequence[Path] = ()):
        self.root = root
        self.opened = sorted(opened)
        self.git = git if git is not None else safety.GitIndex()
        self.image_roots = image_roots
        self.images: safety.DiskImages | None = None
        self.volumes = compose.inspect(root)
        self.mount_points = sorted(mounts.snapshot())

    def check(self, relative: str, entries: list[dict[str, Any]], *, include_manual: bool = False,
              record: bool = False) -> tuple[str | None, dict[str, Any] | None]:
        entry = _strictest(entries)
        if entry["disposition"] not in {"temporary", "generated"}:
            return f"disposition={entry['disposition']}", None
        path = _safe_relative(self.root, relative)
        if path is None:
            return "unsafe-path", None
        if path.is_symlink():
            return "symlink", None
        if not cachefile.kinds_match(path, entries):
            return "kind-mismatch", None
        if any(os.path.lexists(self.root / parent / ".cache") for parent in Path(relative).parents if parent.parts):
            return "nested-declaration", None
        if safety._covered(str(path), self.mount_points):
            return "foreign-mount", None
        try:
            before = path.lstat()
            with (closing(CheckedTree()) if record else nullcontext()) as manifest:
                reason = self.volumes.reason(path) or safety.check_candidate(
                    path, relative, entry, git=self.git, opened=self.opened, manifest=manifest
                )
                digest = manifest.digest() if manifest is not None and reason is None else None
            if reason is None and not safety.is_tool_cache(path, entry["disposition"]):
                if self.images is None:
                    self.images = safety.DiskImages(self.root, *self.image_roots)
                reason = self.images.problem(path)
            if reason:
                return reason, None
            if entry["cleanup"] != "after-success" and not include_manual:
                return "manual-review", None
            info = os.lstat(path)
            if stamp(info) != stamp(before) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                return "path-changed", None
            return None, _observation(info, digest) if digest is not None else None
        except (OSError, sqlite3.Error):
            return "unreadable-content", None


def _eligible(root: Path, *, include_manual: bool, allow_hidden_processes: bool,
              image_roots: Sequence[Path], process_snapshot: tuple[set[str], int] | None,
              git_index: safety.GitIndex | None) -> dict[str, Any]:
    root = checked_path(root)
    extra = [Path(item).resolve() for item in image_roots]
    for item in extra:
        if not item.is_dir():
            raise ValueError(f"image root is not a directory: {item}")
    try:
        document = cachefile.load_cache(root)
        if any(patterns.unrestricted(entry["pattern"]) for entry in document["entries"]):
            raise ValueError("unsafe root wildcard in declaration")
        matches: dict[str, list[dict[str, Any]]] = {}
        for match in cachefile.match_entries(root, document):
            matches.setdefault(match["path"], []).append(match["entry"])
    except (OSError, ValueError) as error:
        return {"schema": "fixmem.cleanup-plan/v1", "root": str(root), "passed": False,
                "error": str(error), "candidates": [], "skipped": []}
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    warnings: list[str] = []
    opened, hidden = process_snapshot if process_snapshot is not None else safety.open_paths()
    if hidden and not allow_hidden_processes:
        warnings.append(f"open-file verification incomplete ({hidden} processes or visibility gaps), cleanup is blocked")
        warnings.append("open-files-unverified: install permissions or run as the owner to verify open files")
    elif hidden:
        warnings.append(f"acknowledged incomplete open-file verification ({hidden} processes or visibility gaps)")
    checks = CandidateChecks(root, opened, git=git_index, image_roots=extra)
    if checks.volumes.unresolved:
        warnings.append("Compose mount verification failed for " + ", ".join(checks.volumes.unresolved))
    barriers = cachefile.retained_paths(matches, include_manual=include_manual)
    for relative, entries in matches.items():
        entry = _strictest(entries)
        if any(parent.as_posix() in barriers for parent in Path(relative).parents):
            skipped.append({"path": relative, "reason": "retained-ancestor"})
            continue
        if entry["disposition"] not in {"temporary", "generated"}:
            skipped.append({"path": relative, "reason": f"disposition={entry['disposition']}"})
            continue
        if hidden and not allow_hidden_processes:
            skipped.append({"path": relative, "reason": "open-files-unverified"})
            continue
        reason, observation = checks.check(relative, entries, include_manual=include_manual, record=True)
        if reason:
            skipped.append({"path": relative, "reason": reason})
            continue
        candidates.append({
            "path": relative,
            "pattern": entry["pattern"],
            "disposition": entry["disposition"],
            "cleanup": entry["cleanup"],
            "reason": entry["reason"],
            "observation": observation,
        })
    images = checks.images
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
    payload = {
        "schema": "fixmem.cleanup-plan/v1",
        "root": str(root),
        "passed": True,
        "candidates": kept,
        "skipped": skipped,
        "warnings": warnings,
        "dry_run": True,
    }
    return payload


def _write_receipt(path: Path, receipt: dict[str, Any]) -> None:
    try:
        if path.parent.parent.name == ".fixmem":
            with pinned_directory(path.parent.parent, create=True) as state:
                try:
                    fd = os.open(".gitignore", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                 0o600, dir_fd=state)
                except FileExistsError:
                    info = os.stat(".gitignore", dir_fd=state, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise OSError("unsafe receipt ignore file")
                else:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(b"*\n")
        atomic_write(path, json.dumps(receipt, indent=2) + "\n")
    except ValueError as error:
        raise OSError(str(error)) from error


class _CleanupLock:
    """Exclusive per-project lock on the project folder itself.

    It needs no disk space and the kernel releases it when the process ends,
    so neither a full disk nor a killed run leaves the project locked.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self._handle: int | None = None
        self._fallback_path: Path | None = None
        self._fallback_identity: os.stat_result | None = None

    def acquire(self) -> str | None:
        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl is None:
            path = self.root / ".fixmem" / "cleanup.lock"
            try:
                check_parents(path.parent)
                path.parent.mkdir(exist_ok=True)
                check_parents(path)
                handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except FileExistsError:
                return "cleanup-lock-held"
            except OSError as error:
                return f"cleanup-lock-error: {error}"
            self._fallback_path, self._fallback_identity = path, os.fstat(handle)
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(json.dumps({"pid": os.getpid()}).encode("utf-8"))
            except OSError as error:
                self.release()
                return f"cleanup-lock-error: {error}"
            return None
        try:
            with pinned_directory(self.root) as directory:
                handle = os.dup(directory)
        except (OSError, ValueError) as error:
            return f"cleanup-lock-error: {error}"
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            os.close(handle)
            return "cleanup-lock-held" if isinstance(error, BlockingIOError) else f"cleanup-lock-error: {error}"
        self._handle = handle
        return None

    def release(self) -> None:
        if self._handle is not None:
            os.close(self._handle)
            self._handle = None
        if self._fallback_path is not None and self._fallback_identity is not None:
            try:
                check_parents(self._fallback_path)
                current = self._fallback_path.lstat()
                if not linked(current) and os.path.samestat(self._fallback_identity, current):
                    self._fallback_path.unlink()
            except OSError:
                pass
            self._fallback_path = None
            self._fallback_identity = None


_DIR_FLAGS = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
              | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)


def _open_parent_fd(root: Path, relative: str) -> tuple[int, str]:
    """Walk to a path's parent using directory descriptors and O_NOFOLLOW."""
    parts = Path(relative).parts
    if not parts or ".." in parts or relative.startswith("/"):
        raise OSError("unsafe-path")
    try:
        with pinned_directory(root.joinpath(*parts[:-1])) as directory:
            return os.dup(directory), parts[-1]
    except ValueError as error:
        raise OSError("unsafe-path") from error


def _observation(info: os.stat_result, tree_digest: str, updates: LinkUpdates | None = None) -> dict[str, Any]:
    links, ctime = updates.original(info) if updates else (info.st_nlink, info.st_ctime_ns)
    return {"dev": info.st_dev, "ino": info.st_ino, "mode": info.st_mode, "links": links,
            "mtimeNs": info.st_mtime_ns, "ctimeNs": ctime, "bytes": info.st_size,
            "treeSha256": tree_digest}


def _empty_directory_fd(descriptor: int, manifest: CheckedTree, relative: str = "") -> str | None:
    """Visit only the names checked in the last live validation pass."""
    device = os.fstat(descriptor).st_dev
    for name, metadata in manifest.children(relative):
        info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        if stamp(info, manifest.links) != metadata or safety.protected_name(name):
            return "directory-changed"
        if info.st_dev != device:
            return "foreign-mount"
        if stat.S_ISDIR(info.st_mode):
            with pinned_directory(Path(name), descriptor) as child:
                if stamp(os.fstat(child)) != metadata:
                    return "directory-changed"
                if mounts.descriptor_mount(child) != mounts.descriptor_mount(descriptor):
                    return "foreign-mount"
                problem = _empty_directory_fd(child, manifest, os.path.join(relative, name))
                if problem:
                    return problem
            if not os.path.samestat(info, os.stat(name, dir_fd=descriptor, follow_symlinks=False)):
                return "directory-changed"
            os.rmdir(name, dir_fd=descriptor)
        elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            manifest.links.unlink(name, info, dir_fd=descriptor)
        else:
            return "special-file"
    return None


_HAS_DIR_FD = (
    hasattr(os, "supports_dir_fd")
    and all(function in os.supports_dir_fd for function in (os.open, os.stat, os.unlink, os.rmdir))
    and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
)


def _portable_identity(path: Path, expected: os.stat_result) -> bool:
    # Path-only systems cannot make this check atomic with the next operation.
    current = path.lstat()
    return (path.parent.resolve() == path.parent and os.path.samestat(current, expected)
            and stat.S_IFMT(current.st_mode) == stat.S_IFMT(expected.st_mode)
            and not getattr(current, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _empty_directory_portable(path: Path, expected: os.stat_result,
                              manifest: CheckedTree, relative: str = "") -> str | None:
    if not _portable_identity(path, expected):
        return "directory-changed"
    for name, metadata in manifest.children(relative):
        if not _portable_identity(path, expected):
            return "directory-changed"
        child = path / name
        info = child.lstat()
        if stamp(info, manifest.links) != metadata or safety.protected_name(name):
            return "directory-changed"
        if info.st_dev != expected.st_dev:
            return "foreign-mount"
        if stat.S_ISDIR(info.st_mode):
            problem = _empty_directory_portable(child, info, manifest, os.path.join(relative, name))
            if problem:
                return problem
        elif not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            return "special-file"
        if not _portable_identity(path, expected) or not _portable_identity(child, info):
            return "directory-changed"
        if stat.S_ISDIR(info.st_mode):
            os.rmdir(child)
        else:
            if stamp(child.lstat()) != stamp(info):
                return "directory-changed"
            manifest.links.unlink(child, info)
    return None


def _remove_portable(path: Path, current: os.stat_result, manifest: CheckedTree) -> str | None:
    if not _portable_identity(path, current) or stamp(path.lstat()) != stamp(current):
        return "path changed after plan"
    if stat.S_ISDIR(current.st_mode):
        problem = _empty_directory_portable(path, current, manifest)
        if problem:
            return problem
        if not _portable_identity(path, current):
            return "directory-changed"
        os.rmdir(path)
    else:
        manifest.links.unlink(path, current)
    return None


def _remove_fd(root: Path, relative: str, current: os.stat_result, manifest: CheckedTree) -> str | None:
    parent_fd, name = _open_parent_fd(root, relative)
    try:
        if stamp(os.stat(name, dir_fd=parent_fd, follow_symlinks=False)) != stamp(current):
            return "path changed after plan"
        if stat.S_ISDIR(current.st_mode):
            with pinned_directory(Path(name), parent_fd) as directory:
                if stamp(os.fstat(directory)) != stamp(current):
                    return "path changed after plan"
                if mounts.descriptor_mount(directory) != mounts.descriptor_mount(parent_fd):
                    return "foreign-mount"
                problem = _empty_directory_fd(directory, manifest)
                if problem:
                    return problem
            if not os.path.samestat(current, os.stat(name, dir_fd=parent_fd, follow_symlinks=False)):
                return "directory-changed"
            os.rmdir(name, dir_fd=parent_fd)
        else:
            manifest.links.unlink(name, current, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)
    return None


def _remove(root: Path, item: dict[str, Any], updates: LinkUpdates | None = None) -> str | None:
    """Revalidate the whole planned tree before removing the first entry."""
    relative = item["path"]
    path = _safe_relative(root, relative)
    if path is None or safety.is_protected_path(relative):
        return "unsafe-path"
    try:
        current = path.lstat()
        before = item.get("observation")
        if not before or _observation(current, before.get("treeSha256"), updates) != before:
            return "path changed after plan"
        if stat.S_ISLNK(current.st_mode):
            return "symlink"
        if not stat.S_ISDIR(current.st_mode) and not stat.S_ISREG(current.st_mode):
            return "special-file"
        if current.st_dev != path.parent.lstat().st_dev or safety._covered(str(path), sorted(mounts.snapshot())):
            return "foreign-mount"
        with closing(CheckedTree(updates)) as manifest:
            tool_cache = safety.is_tool_cache(path, item["disposition"])
            problem = safety.content_problem(path, allow_databases=tool_cache, manifest=manifest)
            if problem:
                return problem
            if manifest.digest() != before.get("treeSha256"):
                return "directory-changed"
            if item["disposition"] == "temporary" and item["cleanup"] == "after-success":
                problem = safety.run_result(path)
                if problem:
                    return problem
            if not _HAS_DIR_FD:
                return _remove_portable(path, current, manifest)
            return _remove_fd(root, relative, current, manifest)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        return str(error) or "unreadable-content"


def apply_cleanup(root: Path, *, confirmed: bool = False, include_manual: bool = False,
                  expected_plan_id: str | None = None,
                  allow_hidden_processes: bool = False,
                  allow_unreceipted: bool = False,
                  image_roots: Sequence[Path] = (),
                  process_snapshot: tuple[set[str], int] | None = None,
                  git_index: safety.GitIndex | None = None) -> dict[str, Any]:
    root = checked_path(root)
    if not confirmed:
        raise ValueError("apply requires explicit confirmation (--yes)")
    lock = _CleanupLock(root)
    lock_error = lock.acquire()
    if lock_error:
        return {
            "schema": "fixmem.cleanup-receipt/v1",
            "recordedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "root": str(root),
            "dry_run": False,
            "status": "locked",
            "passed": False,
            "error": lock_error,
            "planned": [], "removed": [], "failed": [], "skipped": [], "warnings": [],
            "freed_owned_allocated_bytes": 0,
        }
    try:
        plan = cleanup_plan(root, include_manual=include_manual, image_roots=image_roots,
                            allow_hidden_processes=allow_hidden_processes,
                            process_snapshot=process_snapshot, git_index=git_index)
        return _apply_locked_plan(root, plan, confirmed=confirmed, expected_plan_id=expected_plan_id,
                                  allow_unreceipted=allow_unreceipted)
    finally:
        lock.release()


def _apply_locked_plan(root: Path, plan: dict[str, Any], *, confirmed: bool,
                       expected_plan_id: str | None, allow_unreceipted: bool) -> dict[str, Any]:
    """The caller holds the project lock and supplies freshly validated operations."""
    if not confirmed:
        raise ValueError("apply requires explicit confirmation (--yes)")
    if not plan.get("passed"):
        return plan
    now = time.gmtime()
    recorded_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", now)
    if expected_plan_id is not None and plan.get("planId") != expected_plan_id:
        return {
            "schema": "fixmem.cleanup-receipt/v1",
            "recordedAt": recorded_at,
            "root": str(root),
            "dry_run": False,
            "status": "plan-mismatch",
            "passed": False,
            "error": "cleanup plan changed: expected planId does not match the current plan",
            "expectedPlanId": expected_plan_id,
            "actualPlanId": plan.get("planId"),
            "planned": [],
            "removed": [],
            "failed": [],
            "skipped": plan["skipped"],
            "warnings": plan["warnings"],
            "freed_owned_allocated_bytes": 0,
        }
    receipt: dict[str, Any] = {
        "schema": "fixmem.cleanup-receipt/v1",
        "recordedAt": recorded_at,
        "root": str(root),
        "planId": plan.get("planId"),
        "dry_run": False,
        "status": "started",
        "passed": False,
        "receiptWritten": False,
        "planned": [item["path"] for item in plan["candidates"]],
        "removed": [],
        "failed": [],
        "skipped": plan["skipped"],
        "warnings": plan["warnings"],
        "freed_owned_allocated_bytes": 0,
    }
    path = root / ".fixmem" / "receipts" / f"{time.strftime('%Y%m%dT%H%M%SZ', now)}-{os.getpid()}-{secrets.token_hex(8)}.json"
    candidates = [path]
    fallback = os.environ.get("FIXMEM_EMERGENCY_DIR")
    if fallback:
        candidates.append(Path(fallback).expanduser().absolute() / f"{root.name}-{path.name}")

    def record() -> OSError | None:
        last_error: OSError | None = None
        for candidate in sorted(candidates, key=lambda p: str(p) != receipt.get("receipt")):
            if any(candidate.is_relative_to(root / name) for name in receipt["planned"]):
                last_error = OSError("receipt would be inside a cleanup target")
                continue
            try:
                _write_receipt(candidate, receipt)
                receipt["receipt"] = str(candidate)
                receipt["receiptWritten"] = True
                return None
            except OSError as error:
                last_error = error
        receipt["receiptWritten"] = False
        receipt["warnings"].append(f"receipt not written: {last_error}")
        return last_error

    initial_error = record()
    if initial_error is not None and not allow_unreceipted:
        receipt["status"] = "receipt-failed"
        receipt["passed"] = False
        receipt["failed"].append({"path": str(path), "error": f"receipt not written: {initial_error}"})
        return receipt
    try:
        with closing(LinkUpdates()) as updates:
            for item in plan["candidates"]:
                error = _remove(root, item, updates)
                if error:
                    receipt["failed"].append({"path": item["path"], "error": error})
                else:
                    receipt["removed"].append({**item, "removed": True})
                    receipt["freed_owned_allocated_bytes"] += item["owned_allocated_bytes"]
        receipt["status"] = "completed-with-errors" if receipt["failed"] else "finished"
        receipt["passed"] = not receipt["failed"]
    finally:
        if receipt["status"] not in {"finished", "completed-with-errors"}:
            receipt["status"] = "interrupted"
            receipt["passed"] = False
        update_error = record()
        if not receipt["receiptWritten"]:
            if allow_unreceipted and update_error is not None:
                if receipt["status"] == "finished":
                    receipt["status"] = "finished-unreceipted"
                    receipt["passed"] = True
                elif receipt["status"] == "completed-with-errors":
                    receipt["passed"] = False
            elif update_error is not None:
                receipt["status"] = "receipt-update-failed"
                receipt["passed"] = False
    return receipt
