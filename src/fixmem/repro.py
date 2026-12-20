"""Reproduce selected project outputs inside a private Linux filesystem."""

from __future__ import annotations

import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from .isolation import worker
from .regeneration import fingerprint

SANDBOX_SKIP = {".git", ".hg", ".svn", ".fixmem", ".worktrees", ".subactor",
                ".ssh", ".gnupg", ".aws", ".netrc", ".npmrc", ".pypirc", "credentials"}


def _excluded(name):
    return name in SANDBOX_SKIP or name.startswith(".env")


def _safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value.replace("\\", "/"))
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() == ".cache":
        raise ValueError(f"unsafe sandbox path: {value}")
    if any(_excluded(part) for part in path.parts):
        raise ValueError(f"excluded sandbox path: {value}")
    return path


@contextmanager
def _directory(path, parent=None, *, create=False):
    """Pin each component, including the project and any export ancestors."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags) if parent is None else os.dup(parent)
    try:
        for part in path.parts:
            if part == "/":
                continue
            if part == "..":
                raise ValueError("parent traversal in sandbox path")
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except NotADirectoryError as exc:
                raise ValueError(f"linked or invalid sandbox directory: {part}") from exc
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _digest(fd, path):
    try:
        with _directory(path.parent, fd) as parent:
            return fingerprint(Path(path.name), dir_fd=parent)
    except FileNotFoundError:
        return None


def _copy(source, destination, omit, remaining, prefix=PurePosixPath()):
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
                with _directory(Path(name), source) as src, _directory(Path(name), destination) as dst:
                    _copy(src, dst, omit, remaining, path)
            elif stat.S_ISREG(info.st_mode):
                if info.st_size > remaining[0]:
                    raise ValueError("repro copy byte limit exceeded")
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(name, flags, dir_fd=source), "rb") as stream:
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


def run_repro(root: Path, remove_paths: Sequence[str], command: Sequence[str], *,
              sandbox_root: Path | None = None, timeout: float | None = None,
              keep_sandbox: bool = False, max_copy_bytes: int = 128 << 20,
              max_entries: int = 100000) -> dict[str, Any]:
    root = Path(root).absolute()
    if not command or not remove_paths:
        raise ValueError("repro requires --remove PATH and a command after --")
    checked = [_safe_relative(item) for item in remove_paths]
    base = Path(sandbox_root).expanduser().absolute() if sandbox_root else root / ".fixmem"
    if base.is_relative_to(root) and not base.is_relative_to(root / ".fixmem"):
        raise ValueError("sandbox root inside the project must be under .fixmem/")
    if ".." in base.parts:
        raise ValueError("parent traversal in sandbox root")
    sandbox = None
    with worker(command, 60 if timeout is None else timeout) as (work, executable, run):
        with _directory(root) as project:
            try:
                with _directory(base):
                    pass
            except FileNotFoundError:
                pass
            originals = [_digest(project, path) for path in checked]
            _copy(project, work, set(checked), [max_copy_bytes, max_entries])
        result = run()
        outputs = []
        for path in checked:
            try:
                outputs.append(_digest(work, path))
            except (ValueError, OSError):
                outputs.append(None)
        if keep_sandbox:
            with _directory(base, create=True) as parent:
                name = "repro-" + secrets.token_hex(12)
                os.mkdir(name, 0o700, dir_fd=parent)
                with _directory(Path(name), parent) as export:
                    _copy(work, export, set(), [max_copy_bytes, max_entries])
                sandbox = str(base / name)
    passed = result["exitCode"] == 0 and all(originals) and originals == outputs
    return {
        "schema": "fixmem.reproduce/v1", **result, "passed": passed,
        "isolation": "bubblewrap", "executable": executable,
        "contentVerified": passed, "contentSha256": originals[0] if passed and len(checked) == 1 else None,
        "root": str(root), "command": list(command), "removePaths": list(map(str, checked)),
        "removed": [{"path": str(path), "removed": bool(digest)} for path, digest in zip(checked, originals)],
        "regenerated": [{"path": str(path), "regenerated": bool(digest)} for path, digest in zip(checked, outputs)],
        "allRegenerated": all(outputs), "sandboxPath": sandbox, "sandboxKept": keep_sandbox,
        "projectReadOnly": True,
    }
