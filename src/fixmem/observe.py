"""Observe filesystem changes made by a command without deleting anything."""

from __future__ import annotations

import math
import os
import stat
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Sequence

from . import audit, command_budget, correlation, fileio, profiles, safety
from .budget import checkpoint
from .fileio import checked_path
from .patterns import suggestion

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
    root = checked_path(root)
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    entries: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    stopped_reason: str | None = None
    stack = [(root, root.lstat())]
    while stack and stopped_reason is None:
        stopped_reason = budget_stop(max_files=max_files, count=len(entries),
                                     deadline=deadline, max_memory_mb=max_memory_mb)
        if stopped_reason:
            break
        current, expected = stack.pop()
        with ExitStack() as opened:
            try:
                if fileio.PINNED_READS:
                    directory = opened.enter_context(fileio.pinned_directory(current))
                    actual = os.fstat(directory)
                else:
                    directory = checked_path(current)
                    actual = directory.lstat()
                if fileio.linked(actual) or not os.path.samestat(expected, actual):
                    raise OSError(f"directory changed during snapshot: {current}")
                iterator = opened.enter_context(os.scandir(directory))
            except (OSError, ValueError) as error:
                errors.append(str(error))
                continue
            for entry in iterator:
                stopped_reason = budget_stop(max_files=max_files, count=len(entries),
                                             deadline=deadline, max_memory_mb=max_memory_mb)
                if stopped_reason:
                    break
                path = current / entry.name
                relative = path.relative_to(root).as_posix()
                try:
                    info = fileio.entry_metadata(entry)
                except OSError as error:
                    errors.append(str(error))
                    continue
                if fileio.linked(info):
                    kind = "symlink"
                elif stat.S_ISDIR(info.st_mode):
                    if entry.name in OBSERVE_SKIP:
                        continue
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
                    stack.append((path, info))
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
    if safety.is_protected_path(path):
        return None
    if kind == "file" and Path(path).name == "CACHEDIR.TAG":
        path = Path(path).parent.as_posix()
        if path == "." or not audit.has_cachedir_tag(root / path):
            return None
        kind = "directory"
    if kind == "file" and "__pycache__" in Path(path).parts:
        return None
    tagged = kind == "directory" and audit.has_cachedir_tag(root / path)
    info = profiles.identify(path, kind, tagged=tagged)
    if info is None or (Path(path).name == "work" and not tagged):
        return None
    review = Path(path).name in audit.REVIEW_DIR_NAMES or info["cleanup"] != "after-success"
    pattern = suggestion(path)
    return {**info, "path": path, "kind": kind, "suggestedPattern": pattern,
            "confidence": "high", "category": profiles.category(Path(path).name),
            "source": "observed-cachedir-tag" if tagged else "observed",
            "reviewRequired": review or pattern is None, "regenerationVerified": False}


def classify_created(created: list[str], after: dict[str, Any], root: Path) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    covered: set[str] = set()
    for path in sorted(created, key=lambda item: (len(Path(item).parts), item)):
        checkpoint()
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
                max_memory_mb: float | None = None, command_stdout=None,
                trace_writes: bool = False) -> dict[str, Any]:
    root = checked_path(root)
    if not command:
        raise ValueError("observe requires a command after --")
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("observe timeout must be finite and positive")
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    # Use a private database so observation cannot mutate a persistent
    # inventory, even when the command edits the watched project itself.
    from .watch import InventoryWatch
    from .writer_trace import WriterTrace

    trace = WriterTrace(root) if trace_writes else None
    limits = dict(max_files=max_files, max_seconds=max_seconds, max_memory_mb=max_memory_mb)
    command_budget.phase("snapshot-before")
    with InventoryWatch(root, _private=True) as session:
        before = session.refresh(**limits)
        command_budget.phase("command")
        started = time.time()
        timed_out = False
        error: str | None = None
        returncode: int | None = None
        try:
            if trace is not None:
                returncode = trace.run(command, timeout=timeout, stdout=command_stdout)
            else:
                returncode = command_budget.observe_command(list(command), root=root, timeout=timeout,
                                                            stdout=command_stdout)
        except subprocess.TimeoutExpired:
            timed_out = True
            returncode = 124
            error = f"command timed out after {timeout}s"
        except OSError as failure:
            returncode = 127
            error = str(failure)
        duration = time.time() - started
        command_budget.phase("snapshot-after", exit_code=returncode)
        after = session.refresh(**limits, capture_changes=before["complete"])

    delta = after.get("changes") or {}
    reason = before["stoppedReason"] or after["stoppedReason"] or delta.get("stoppedReason")
    if trace is not None:
        reason = reason or trace.reason
    complete = before["complete"] and after["complete"] and not reason
    # Never infer creation or deletion from a missing half of the comparison.
    made = delta.get("created", {}) if complete else {}
    created = sorted(made)
    deleted = sorted(delta.get("deleted", [])) if complete else []
    modified = sorted(delta.get("modified", [])) if complete else []
    candidates = classify_created(created, made, root)
    recognized = {item["path"] for item in candidates}
    truncated = before["truncated"] or after["truncated"] or bool(delta.get("stoppedReason")) or reason == "trace-limit"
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
        **({"writerTrace": trace.report(after["filesystemEvents"])} if trace is not None else {}),
        "watchFallback": after["watchFallback"],
        **correlation.observation_stamps(root, created, modified),
        "created": created,
        "modified": modified,
        "deleted": deleted,
        "candidates": candidates,
        "unknownCreated": [path for path in created if path not in recognized],
        "observerReadOnly": True,
    }
