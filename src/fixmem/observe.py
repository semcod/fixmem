"""Observe filesystem changes made by a command without deleting anything."""

from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Sequence

from . import audit, correlation

OBSERVE_SKIP = {".git", ".hg", ".svn", ".fixmem", ".subactor", ".worktrees"}
DEFAULT_MAX_FILES = 200_000


def rss_bytes() -> int:
    """Return current resident set size in bytes when the OS exposes it."""
    try:
        pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return 0


def budget_stop(*, max_files: int | None = None, count: int = 0,
                deadline: float | None = None,
                max_memory_mb: float | None = None) -> str | None:
    if max_files is not None and count >= max_files:
        return "max-files"
    if deadline is not None and time.monotonic() >= deadline:
        return "max-seconds"
    if max_memory_mb is not None and rss_bytes() > max_memory_mb * 1024 * 1024:
        return "max-memory"
    return None


def snapshot_detail(root: Path, *, max_files: int | None = DEFAULT_MAX_FILES,
                    max_seconds: float | None = None,
                    max_memory_mb: float | None = None
                    ) -> tuple[dict[str, dict[str, Any]], bool, list[str], str | None]:
    """Return snapshot metadata, truncation, unreadable paths and stop reason."""
    root = Path(root).resolve()
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    entries: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    stopped_reason: str | None = None
    stack = [root]
    while stack and stopped_reason is None:
        stopped_reason = budget_stop(max_files=max_files, count=len(entries),
                                     deadline=deadline, max_memory_mb=max_memory_mb)
        if stopped_reason:
            break
        current = stack.pop()
        try:
            iterator = os.scandir(current)
        except OSError as error:
            errors.append(str(error))
            continue
        with iterator:
            for entry in iterator:
                stopped_reason = budget_stop(max_files=max_files, count=len(entries),
                                             deadline=deadline, max_memory_mb=max_memory_mb)
                if stopped_reason:
                    break
                is_dir_link = entry.is_symlink()
                if entry.name in OBSERVE_SKIP and not is_dir_link:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                relative = Path(entry.path).relative_to(root).as_posix()
                try:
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
                entries[relative] = {
                    "kind": kind,
                    "size": info.st_size,
                    "mtimeNs": info.st_mtime_ns,
                    "ino": info.st_ino,
                    "dev": info.st_dev,
                }
                if kind == "directory":
                    stack.append(Path(entry.path))
    return entries, stopped_reason is not None, errors, stopped_reason


def snapshot(root: Path, *, max_files: int = DEFAULT_MAX_FILES,
             max_seconds: float | None = None,
             max_memory_mb: float | None = None
             ) -> tuple[dict[str, dict[str, Any]], bool, list[str]]:
    """Return a metadata snapshot of the tree, a truncation flag and unreadable paths."""
    entries, truncated, errors, _ = snapshot_detail(
        root, max_files=max_files, max_seconds=max_seconds, max_memory_mb=max_memory_mb
    )
    return entries, truncated, errors

def _candidate(path: str, kind: str, root: Path) -> dict[str, Any] | None:
    absolute = root / path
    name = Path(path).name
    if kind == "directory":
        if audit.has_cachedir_tag(absolute):
            return {
                "path": path, "kind": "directory", "suggestedPattern": path,
                "disposition": "generated", "cleanup": "manual",
                "reason": "CACHEDIR.TAG created for this cache directory",
                "confidence": "high", "source": "observed-cachedir-tag",
                "reviewRequired": True,
            }
        if name in audit.KNOWN_DIRS or name.endswith(".egg-info"):
            info = audit.KNOWN_DIRS.get(name, {
                "disposition": "generated", "cleanup": "manual",
                "reason": "Python package metadata regenerated by packaging",
            })
            review = name in audit.REVIEW_DIR_NAMES or name.endswith(".egg-info")
            return {
                "path": path, "kind": "directory", "suggestedPattern": path,
                "disposition": info["disposition"], "cleanup": info["cleanup"],
                "reason": info["reason"], "confidence": "high", "source": "observed",
                "reviewRequired": review or info["cleanup"] == "manual",
            }
    if kind == "file":
        if name == "CACHEDIR.TAG":
            parent = Path(path).parent.as_posix()
            if parent == "." or not audit.has_cachedir_tag(absolute.parent):
                return None
            return {
                "path": parent, "kind": "directory", "suggestedPattern": parent,
                "disposition": "generated", "cleanup": "manual",
                "reason": "CACHEDIR.TAG created for this directory",
                "confidence": "high", "source": "observed-cachedir-tag",
                "reviewRequired": True,
            }
        if name in audit.KNOWN_FILES:
            info = audit.KNOWN_FILES[name]
            return {
                "path": path, "kind": "file", "suggestedPattern": path,
                "disposition": info["disposition"], "cleanup": info["cleanup"],
                "reason": info["reason"], "confidence": "high", "source": "observed",
                "reviewRequired": info["cleanup"] == "manual",
            }
        if name.endswith((".pyc", ".pyo")) and "__pycache__" not in Path(path).parts:
            return {
                "path": path, "kind": "file", "suggestedPattern": path,
                "disposition": "generated", "cleanup": "after-success",
                "reason": "Compiled Python bytecode created during the command",
                "confidence": "high", "source": "observed", "reviewRequired": False,
            }
    return None


def classify_created(created: list[str], after: dict[str, Any], root: Path) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    covered: set[str] = set()
    for path in sorted(created, key=lambda item: (len(Path(item).parts), item)):
        if path in covered or any(part.as_posix() in covered for part in Path(path).parents):
            continue
        row = after[path]
        kind = row if isinstance(row, str) else row["kind"]
        candidate = _candidate(path, kind, root)
        if candidate is None:
            continue
        candidates.append(candidate)
        if candidate["kind"] == "directory":
            covered.add(candidate["path"])
    return candidates


def run_observe(root: Path, command: Sequence[str], *, max_files: int = DEFAULT_MAX_FILES,
                timeout: float | None = None, max_seconds: float | None = None,
                max_memory_mb: float | None = None, command_stdout=None) -> dict[str, Any]:
    root = Path(root).resolve()
    if not command:
        raise ValueError("observe requires a command after --")
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    # Use a private database so observation cannot mutate a persistent
    # inventory, even when the command edits the watched project itself.
    from .watch import InventoryWatch

    limits = dict(max_files=max_files, max_seconds=max_seconds, max_memory_mb=max_memory_mb)
    with InventoryWatch(root, _private=True) as session:
        before = session.refresh(**limits)
        started = time.time()
        timed_out = False
        error: str | None = None
        returncode: int | None = None
        try:
            completed = subprocess.run(list(command), cwd=root, timeout=timeout, check=False,
                                       stdout=command_stdout)
            returncode = completed.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            returncode = 124
            error = f"command timed out after {timeout}s"
        except OSError as failure:
            returncode = 127
            error = str(failure)
        duration = time.time() - started
        after = session.refresh(**limits, capture_changes=before["complete"])

    delta = after.get("changes") or {}
    reason = before["stoppedReason"] or after["stoppedReason"] or delta.get("stoppedReason")
    complete = before["complete"] and after["complete"] and not reason
    # Never infer creation or deletion from a missing half of the comparison.
    made = delta.get("created", {}) if complete else {}
    created = sorted(made)
    deleted = sorted(delta.get("deleted", [])) if complete else []
    modified = sorted(delta.get("modified", [])) if complete else []
    candidates = classify_created(created, made, root)
    recognized = {item["path"] for item in candidates}
    truncated = before["truncated"] or after["truncated"] or bool(delta.get("stoppedReason"))
    return {
        "schema": "fixmem.observe/v1",
        "root": str(root),
        "command": list(command),
        "exitCode": returncode,
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "durationSeconds": round(duration, 3),
        "timedOut": timed_out,
        "error": error,
        "complete": complete,
        "truncated": truncated,
        "stoppedReason": reason,
        "before": {"entries": before["rootEntries"], "errors": before["errors"],
                   "stoppedReason": before["stoppedReason"]},
        "after": {"entries": after["rootEntries"], "errors": after["errors"],
                  "stoppedReason": after["stoppedReason"]},
        "incremental": after["incremental"],
        "filesystemEvents": after["filesystemEvents"],
        "watchFallback": after["watchFallback"],
        **correlation.observation_stamps(root, created, modified),
        "created": created,
        "modified": modified,
        "deleted": deleted,
        "candidates": candidates,
        "unknownCreated": [path for path in created if path not in recognized],
        "observerReadOnly": True,
    }
