"""Sandboxed regeneration verification for declared cache paths."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from .regeneration import fingerprint

SANDBOX_SKIP = (".git", ".fixmem", ".worktrees", ".subactor")
OUTPUT_LIMIT = 4000


def _safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value.replace("\\", "/"))
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() in {".", ".cache"}:
        raise ValueError(f"unsafe sandbox path: {value}")
    if any(part in SANDBOX_SKIP for part in path.parts):
        raise ValueError(f"excluded sandbox path: {value}")
    return path


def _validate_sandbox_base(root: Path, base: Path) -> None:
    try:
        relative = base.relative_to(root)
    except ValueError:
        return
    if not relative.parts or relative.parts[0] != ".fixmem":
        raise ValueError("sandbox root inside the project must be under .fixmem/")


def _target(sandbox: Path, relative: PurePosixPath) -> Path:
    path = sandbox / relative
    try:
        resolved = path.resolve()
    except RuntimeError as error:
        raise ValueError(f"linked sandbox target: {relative}") from error
    if resolved != path or not path.is_relative_to(sandbox):
        raise ValueError(f"linked sandbox target: {relative}")
    return path


def _digest(sandbox: Path, relative: PurePosixPath) -> str | None:
    try:
        return fingerprint(_target(sandbox, relative))
    except (OSError, ValueError, RuntimeError):
        return None


def _copy_filter(folder: str, names: list[str]) -> list[str]:
    # The copy must not leave project links pointing back to original files.
    skipped = []
    for name in names:
        mode = (Path(folder) / name).lstat().st_mode
        if name in SANDBOX_SKIP or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            skipped.append(name)
    return skipped


def _remove_in_sandbox(sandbox: Path, relative: PurePosixPath) -> dict[str, Any]:
    target = _target(sandbox, relative)
    if not os.path.lexists(target):
        return {"path": relative.as_posix(), "removed": False, "reason": "not-found"}
    try:
        if target.is_symlink() or not target.is_dir():
            target.unlink()
        else:
            shutil.rmtree(target)
    except OSError as error:
        return {"path": relative.as_posix(), "removed": False, "reason": str(error)}
    return {"path": relative.as_posix(), "removed": True}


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
    for relative in checked:
        _target(root, relative)
    base = Path(sandbox_root).expanduser().absolute() if sandbox_root else root / ".fixmem"
    if base.resolve() != base:
        raise ValueError("sandbox root must not contain links or parent traversal")
    _validate_sandbox_base(root, base)
    base.mkdir(parents=True, exist_ok=True)
    sandbox = Path(tempfile.mkdtemp(prefix="repro-", dir=base))
    try:
        shutil.copytree(root, sandbox, symlinks=True, ignore=_copy_filter, dirs_exist_ok=True)
        original = _digest(root, checked[0]) if len(checked) == 1 else None
        removed = [_remove_in_sandbox(sandbox, relative) for relative in checked]
        started = time.monotonic()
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
        duration = time.monotonic() - started
        regenerated = []
        for relative in checked:
            try:
                target = _target(sandbox, relative)
                exists = target.is_dir() or target.is_file()
            except (OSError, ValueError, RuntimeError):
                exists = False
            regenerated.append({"path": relative.as_posix(), "regenerated": exists})
        removal_failed = any(not item.get("removed") and item.get("reason") != "not-found" for item in removed)
        passed = (
            exit_code == 0 and not timed_out and error is None and not removal_failed
            and all(item["regenerated"] for item in regenerated)
        )
        verified = bool(passed and original and removed[0]["removed"]
                        and original == _digest(sandbox, checked[0]))
        return {
            "schema": "fixmem.reproduce/v1",
            "contentVerified": verified,
            "contentSha256": original if verified else None,
            "root": str(root),
            "command": list(command),
            "removePaths": [item.as_posix() for item in checked],
            "removed": removed,
            "exitCode": exit_code,
            "timedOut": timed_out,
            "error": error,
            "durationSeconds": round(duration, 9),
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
