"""Sandboxed regeneration verification for declared cache paths."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

SANDBOX_SKIP = (".git", ".fixmem", ".worktrees", ".subactor")
OUTPUT_LIMIT = 4000


def _safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value.replace("\\", "/"))
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() in {".", ".cache"}:
        raise ValueError(f"unsafe sandbox path: {value}")
    return path


def _validate_sandbox_base(root: Path, base: Path) -> None:
    try:
        relative = base.relative_to(root)
    except ValueError:
        return
    if not relative.parts or relative.parts[0] != ".fixmem":
        raise ValueError("sandbox root inside the project must be under .fixmem/")


def _remove_in_sandbox(sandbox: Path, relative: PurePosixPath) -> dict[str, Any]:
    target = sandbox / relative
    if not os.path.lexists(target):
        return {"path": relative.as_posix(), "removed": False, "reason": "not-found"}
    try:
        if target.is_symlink() or not target.is_dir():
            target.unlink()
        else:
            shutil.rmtree(target)
    except OSError as error:
        return {"path": relative.as_posix(), "removed": False, "reason": str(error)}
    return {"path": relative.as_posix(), "removed": True }


def _tail(value: str | bytes | None) -> tuple[str, bool]:
    if value is None:
        return "", False
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if len(value) > OUTPUT_LIMIT:
        return value[-OUTPUT_LIMIT:], True
    return value, False


def run_repro(root: Path, remove_paths: Sequence[str], command: Sequence[str], *,
              sandbox_root: Path | None = None, timeout: float | None = None,
              keep_sandbox: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    if not command:
        raise ValueError("repro requires a command after --")
    if not remove_paths:
        raise ValueError("repro requires at least one --remove PATH")
    checked = [_safe_relative(item) for item in remove_paths]
    base = Path(sandbox_root).expanduser().resolve() if sandbox_root else root / ".fixmem"
    _validate_sandbox_base(root, base)
    base.mkdir(parents=True, exist_ok=True)
    sandbox = base / f"repro-{os.getpid()}-{time.time_ns()}"
    try:
        shutil.copytree(root, sandbox, symlinks=True,
                        ignore=shutil.ignore_patterns(*SANDBOX_SKIP))
    except OSError:
        shutil.rmtree(sandbox, ignore_errors=True)
        raise
    try:
        removed = [_remove_in_sandbox(sandbox, relative) for relative in checked]
        started = time.time()
        timed_out = False
        error: str | None = None
        stdout = ""
        stderr = ""
        stdout_truncated = stderr_truncated = False
        try:
            completed = subprocess.run(
                list(command), cwd=sandbox, timeout=timeout, capture_output=True, text=True, check=False,
            )
            exit_code = completed.returncode
            stdout, stdout_truncated = _tail(completed.stdout)
            stderr, stderr_truncated = _tail(completed.stderr)
        except subprocess.TimeoutExpired as expired:
            exit_code = 124
            timed_out = True
            error = f"command timed out after {timeout}s"
            stdout, stdout_truncated = _tail(expired.stdout)
            stderr, stderr_truncated = _tail(expired.stderr)
        except OSError as failure:
            exit_code = 127
            error = str(failure)
        duration = time.time() - started
        regenerated = [
            {"path": relative.as_posix(), "regenerated": os.path.lexists(sandbox / relative)}
            for relative in checked
        ]
        removal_failed = any(not item.get("removed") and item.get("reason") != "not-found" for item in removed)
        passed = (
            exit_code == 0 and not timed_out and error is None and not removal_failed
            and all(item["regenerated"] for item in regenerated)
        )
        return {
            "schema": "fixmem.reproduce/v1",
            "root": str(root),
            "command": list(command),
            "removePaths": [item.as_posix() for item in checked],
            "removed": removed,
            "exitCode": exit_code,
            "timedOut": timed_out,
            "error": error,
            "durationSeconds": round(duration, 3),
            "regenerated": regenerated,
            "allRegenerated": all(item["regenerated"] for item in regenerated),
            "passed": passed,
            "stdout": stdout,
            "stderr": stderr,
            "stdoutTruncated": stdout_truncated,
            "stderrTruncated": stderr_truncated,
            "sandboxPath": str(sandbox) if keep_sandbox else None,
            "sandboxKept": keep_sandbox,
            "projectReadOnly": True,
        }
    finally:
        if not keep_sandbox:
            shutil.rmtree(sandbox, ignore_errors=True)
