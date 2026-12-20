"""Reproduce selected project outputs inside a private Linux filesystem."""

from __future__ import annotations

import os
import secrets
import stat
import time
from contextlib import nullcontext
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from . import command_budget, inputs, mounts, safety
from .budget import checkpoint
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
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() in {".cache", ".cache.json"}:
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


class _Space:
    """Conservative block and inode estimate in the destination filesystem."""

    def __init__(self, destination):
        state = os.fstatvfs(destination)
        self.block = state.f_frsize or state.f_bsize
        self.blocks = state.f_bavail
        self.inodes = state.f_favail if state.f_files else None
        self.estimated_bytes = 0

    def include(self, size):
        blocks = (size + self.block - 1) // self.block
        self.blocks -= blocks
        self.estimated_bytes += blocks * self.block
        if self.inodes is not None:
            self.inodes -= 1
        if self.blocks < 0 or (self.inodes is not None and self.inodes < 0):
            raise ValueError("insufficient free space or inodes for repro copy")


def _preflight(source, destination, omit, max_bytes, max_entries):
    space = _Space(destination)
    space.include(space.block)
    _copy(source, None, omit, [max_bytes, max_entries], space=space)
    return space.estimated_bytes


def _copy(source, destination, omit, remaining, prefix=PurePosixPath(), *, mount=None, space=None):
    if mount is None:
        mount = mounts.descriptor_mount(source)
    with os.scandir(source) as entries:
        for entry in entries:
            checkpoint()
            name = entry.name
            path = prefix / name
            remaining[1] -= 1
            if remaining[1] < 0:
                raise ValueError("repro copy entry limit exceeded")
            if _excluded(name) or path in omit:
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if space is not None:
                    space.include(space.block)
                    child = nullcontext()
                else:
                    os.mkdir(name, 0o700, dir_fd=destination)
                    child = pinned_directory(Path(name), destination)
                with pinned_directory(Path(name), source) as src, child as dst:
                    mounts.require_mount(src, mount)
                    if not os.path.samestat(info, os.fstat(src)):
                        raise ValueError("directory changed during copy")
                    _copy(src, dst, omit, remaining, path, mount=mount, space=space)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                if info.st_size > remaining[0]:
                    raise ValueError("repro copy byte limit exceeded")
                if space is not None:
                    space.include(info.st_size)
                    remaining[0] -= info.st_size
                    continue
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
                            checkpoint()
                            remaining[0] -= len(block)
                            if remaining[0] < 0:
                                raise ValueError("repro copy byte limit exceeded")
                            target.write(block)
                        if stream.tell() != info.st_size or os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
                            raise ValueError("source changed during copy")


def _export(work, base: Path, max_bytes: int, max_entries: int) -> dict[str, Any]:
    result = {"status": "incomplete", "path": None, "partialPath": None, "error": None}
    command_budget.phase("export", export=result)
    try:
        with pinned_directory(base, create=True) as parent:
            result["estimatedBytes"] = _preflight(work, parent, set(), max_bytes, max_entries)
            name = "repro-" + secrets.token_hex(12)
            partial = name + ".partial"
            os.mkdir(partial, 0o700, dir_fd=parent)
            result["partialPath"] = str(base / partial)
            with pinned_directory(Path(partial), parent) as export:
                _copy(work, export, set(), [max_bytes, max_entries])
                with pinned_directory(base) as current:
                    if (not os.path.samestat(os.fstat(current), os.fstat(parent))
                            or not os.path.samestat(os.fstat(export),
                                                   os.stat(partial, dir_fd=parent, follow_symlinks=False))):
                        raise ValueError("export directory changed during copy")
                try:
                    os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    os.rename(partial, name, src_dir_fd=parent, dst_dir_fd=parent)
                else:
                    raise ValueError("export destination already exists")
            result.update(status="complete", path=str(base / name), partialPath=None)
    except (OSError, ValueError, RecursionError) as error:
        result["error"] = str(error)
    return result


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
    export = {"status": "not-requested", "path": None, "partialPath": None, "error": None}
    paths = list(map(str, checked))
    command_budget.phase("isolation")
    with worker(command, 60 if timeout is None else timeout, require_cgroup=require_cgroup) as (work, executable, run):
        command_budget.phase("copy")
        with pinned_directory(root) as project:
            identity = os.fstat(project)
            try:
                with pinned_directory(base):
                    pass
            except FileNotFoundError:
                pass
            budget = DigestBudget(max_copy_bytes, max_entries)
            originals = [_digest(project, path, budget) for path in checked]
            estimated = _preflight(project, work, targets, max_copy_bytes, max_entries)
            _copy(project, work, targets, [max_copy_bytes, max_entries])
            evidence = inputs.describe(work, command, input_paths, paths, executable=executable)
            if evidence != inputs.describe(project, command, input_paths, paths, executable=executable):
                raise ValueError("reproduction inputs changed during copy")
        command_budget.phase("command")
        result = run()
        command_budget.phase("verification", exit_code=result["exitCode"])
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
            export = _export(work, base, max_copy_bytes, max_entries)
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
              and stable and unchanged and export["status"] != "incomplete")
    return {
        "schema": "fixmem.reproduce/v1", **result, "passed": passed,
        "verifiedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if passed else None,
        "isolation": "bubblewrap", "executable": executable,
        "inputs": evidence, "inputsUnchanged": stable, "originalsUnchanged": unchanged,
        "contentVerified": passed, "contentSha256": originals[0] if passed and len(checked) == 1 else None,
        "outputChecks": [{"path": path, "status": status, "contentSha256": digest if passed else None}
                         for path, status, digest in zip(paths, statuses, originals)],
        "root": str(root), "command": list(command), "removePaths": paths,
        "removed": [{"path": str(path), "removed": bool(digest)} for path, digest in zip(checked, originals)],
        "regenerated": [{"path": str(path), "regenerated": bool(digest)} for path, digest in zip(checked, outputs)],
        "allRegenerated": all(outputs), "sandboxPath": export["path"], "sandboxKept": export["status"] == "complete",
        "estimatedCopyBytes": estimated, "export": export,
        "projectReadOnly": True,
    }
