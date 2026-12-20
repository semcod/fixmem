"""Reproduce selected project outputs inside a private Linux filesystem."""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from . import inputs, mounts, safety
from .fileio import pinned_directory
from .isolation import worker
from .regeneration import DigestBudget, fingerprint

SANDBOX_SKIP = {".git", ".hg", ".svn", ".fixmem", ".worktrees", ".subactor",
                ".ssh", ".gnupg", ".aws", ".netrc", ".npmrc", ".pypirc", "credentials"}


def _excluded(name):
    return name in SANDBOX_SKIP or name.startswith(".env") or safety.protected_name(name)


def _safe_relative(value: str) -> PurePosixPath:
    if any(c in value for c in "\\\x00\r\n:"):
        raise ValueError(f"unsafe sandbox path: {value}")
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() == ".cache":
        raise ValueError(f"unsafe sandbox path: {value}")
    if any(_excluded(part) for part in path.parts):
        raise ValueError(f"excluded sandbox path: {value}")
    return path


def _digest(fd, path, budget):
    try:
        with pinned_directory(path.parent, fd) as parent:
            return fingerprint(Path(path.name), dir_fd=parent, budget=budget, mount=mounts.descriptor_mount(fd))
    except FileNotFoundError:
        return None


def _copy(source, destination, omit, remaining, prefix=PurePosixPath(), *, mount=None):
    if mount is None:
        mount = mounts.descriptor_mount(source)
    with os.scandir(source) as entries:
        for entry in entries:
            name = entry.name
            path = prefix / name
            remaining[1] -= 1
            if remaining[1] < 0:
                raise ValueError("repro copy entry limit exceeded")
            if _excluded(name) or path in omit:
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                os.mkdir(name, 0o700, dir_fd=destination)
                with pinned_directory(Path(name), source) as src, pinned_directory(Path(name), destination) as dst:
                    mounts.require_mount(src, mount)
                    if not os.path.samestat(info, os.fstat(src)):
                        raise ValueError("directory changed during copy")
                    _copy(src, dst, omit, remaining, path, mount=mount)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                if info.st_size > remaining[0]:
                    raise ValueError("repro copy byte limit exceeded")
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(name, flags, dir_fd=source), "rb") as stream:
                    mounts.require_mount(stream.fileno(), mount)
                    opened = os.fstat(stream.fileno())
                    if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                        raise ValueError("source changed during copy")
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    mode = 0o700 if info.st_mode & 0o111 else 0o600
                    with os.fdopen(os.open(name, flags, mode, dir_fd=destination), "wb") as target:
                        while block := stream.read(65536):
                            remaining[0] -= len(block)
                            if remaining[0] < 0:
                                raise ValueError("repro copy byte limit exceeded")
                            target.write(block)
                        if stream.tell() != info.st_size or os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
                            raise ValueError("source changed during copy")


def run_repro(root: Path, remove_paths: Sequence[str], command: Sequence[str], *,
              sandbox_root: Path | None = None, timeout: float | None = None,
              keep_sandbox: bool = False, max_copy_bytes: int = 128 << 20,
              max_entries: int = 100000, input_paths: Sequence[str] = (),
              require_cgroup: bool = False) -> dict[str, Any]:
    root = Path(root).absolute()
    if not command or not remove_paths:
        raise ValueError("repro requires --remove PATH and a command after --")
    if max_copy_bytes < 0 or max_entries < 1:
        raise ValueError("invalid repro byte or entry limit")
    checked = [_safe_relative(item) for item in remove_paths]
    if len(checked) > 1024:
        raise ValueError("repro output limit exceeded")
    targets = set(checked)
    if len(targets) != len(checked) or any(set(item.parents) & targets for item in targets):
        raise ValueError("duplicate or overlapping reproduction targets")
    base = Path(sandbox_root).expanduser().absolute() if sandbox_root else root / ".fixmem"
    if base.is_relative_to(root) and not base.is_relative_to(root / ".fixmem"):
        raise ValueError("sandbox root inside the project must be under .fixmem/")
    if ".." in base.parts:
        raise ValueError("parent traversal in sandbox root")
    sandbox = None
    paths = list(map(str, checked))
    with worker(command, 60 if timeout is None else timeout, require_cgroup=require_cgroup) as (work, executable, run):
        with pinned_directory(root) as project:
            identity = os.fstat(project)
            try:
                with pinned_directory(base):
                    pass
            except FileNotFoundError:
                pass
            budget = DigestBudget(max_copy_bytes, max_entries)
            originals = [_digest(project, path, budget) for path in checked]
            _copy(project, work, targets, [max_copy_bytes, max_entries])
            evidence = inputs.describe(work, command, input_paths, paths, executable=executable)
            if evidence != inputs.describe(project, command, input_paths, paths, executable=executable):
                raise ValueError("reproduction inputs changed during copy")
        result = run()
        outputs = []
        statuses = []
        budget = DigestBudget(max_copy_bytes, max_entries)
        for path, original in zip(checked, originals):
            before = budget.bytes_left
            try:
                output = _digest(work, path, budget)
            except (ValueError, OSError):
                output = None
                status = "unreadable"
            else:
                if original is None:
                    status = "no-original"
                elif output is None:
                    status = "missing"
                elif output != original:
                    status = "different"
                else:
                    # A producer can create a directory or placeholder without
                    # rebuilding data. Require payload bytes for each output.
                    status = "empty" if before == budget.bytes_left else "matched"
            outputs.append(output)
            statuses.append(status)
        if keep_sandbox:
            with pinned_directory(base, create=True) as parent:
                name = "repro-" + secrets.token_hex(12)
                os.mkdir(name, 0o700, dir_fd=parent)
                with pinned_directory(Path(name), parent) as export:
                    _copy(work, export, set(), [max_copy_bytes, max_entries])
                sandbox = str(base / name)
    stable = inputs.current(root, {"root": str(root), "command": list(command), "executable": executable,
                                   "inputs": evidence, "removePaths": paths})
    try:
        with pinned_directory(root) as project:
            budget = DigestBudget(max_copy_bytes, max_entries)
            unchanged = os.path.samestat(identity, os.fstat(project)) and all(
                previous == _digest(project, path, budget) for previous, path in zip(originals, checked)
            )
    except (ValueError, OSError):
        unchanged = False
    passed = (result["exitCode"] == 0 and all(status == "matched" for status in statuses)
              and stable and unchanged)
    return {
        "schema": "fixmem.reproduce/v1", **result, "passed": passed,
        "isolation": "bubblewrap", "executable": executable,
        "inputs": evidence, "inputsUnchanged": stable, "originalsUnchanged": unchanged,
        "contentVerified": passed, "contentSha256": originals[0] if passed and len(checked) == 1 else None,
        "outputChecks": [{"path": path, "status": status, "contentSha256": digest if passed else None}
                         for path, status, digest in zip(paths, statuses, originals)],
        "root": str(root), "command": list(command), "removePaths": paths,
        "removed": [{"path": str(path), "removed": bool(digest)} for path, digest in zip(checked, originals)],
        "regenerated": [{"path": str(path), "regenerated": bool(digest)} for path, digest in zip(checked, outputs)],
        "allRegenerated": all(outputs), "sandboxPath": sandbox, "sandboxKept": keep_sandbox,
        "projectReadOnly": True,
    }
