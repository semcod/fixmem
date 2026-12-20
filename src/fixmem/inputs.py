"""Bounded evidence about the local inputs available to a trusted offline rebuild."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import mounts, safety
from .fileio import pinned_directory

MANIFESTS = frozenset({
    "Makefile", "GNUmakefile", "makefile", "pyproject.toml", "requirements.txt",
    "setup.cfg", "setup.py", "uv.lock", "poetry.lock", "Pipfile.lock",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "Cargo.lock", "Cargo.toml", "go.sum", "go.mod", "pom.xml", "composer.lock",
})
INPUT_LIMIT = 128 << 20
MAX_DECLARED = 32


def _relative(value: str) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 512
            or any(c in value for c in "\\\x00\r\n:") or safety.is_protected_path(value)):
        raise ValueError("unsafe reproduction input")
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts or path.as_posix() != value:
        raise ValueError("expected a canonical project-relative input")
    return value


def _script(command: Sequence[str]) -> str | None:
    if command[0].startswith("/work/"):
        return _relative(command[0][6:])
    if "/" in command[0] and not command[0].startswith("/"):
        return _relative(command[0].removeprefix("./"))
    if len(command) < 2:
        return None
    executable = Path(command[0]).name
    if not re.fullmatch(r"python(?:3(?:\.\d+)?)?|node|bash|sh|ruby|perl|php", executable):
        return None
    for index, value in enumerate(command[1:], 1):
        if value == "--" and index + 1 < len(command):
            return _relative(command[index + 1].removeprefix("./"))
        if value in ("-c", "-m", "-e", "--", "-") or (
                executable in {"sh", "bash"} and value.startswith("-") and "c" in value):
            break
        if value in ("-X", "-W", "-r", "--require", "--import", "-I") and not (
                value == "-I" and executable.startswith("python")):
            # Options with values, preload directives and module entry points
            # are ambiguous. Additional sources can be declared explicitly.
            return None
        if not value.startswith("-"):
            return _relative(value.removeprefix("./"))
    return None


def _tool(executable: str) -> dict[str, Any]:
    """Identify the first executable visible at the worker's fixed PATH."""
    if not executable or "\x00" in executable:
        raise ValueError("invalid reproduction executable")
    if executable.startswith("/work/") or ("/" in executable and not executable.startswith("/")):
        # The project executable is already hashed as an ordinary input.
        return {"kind": "project"}
    path = Path(executable) if "/" in executable else Path("/usr/bin") / executable
    if path.parent == Path("/bin"):
        path = Path("/usr/bin") / path.name
    if path.parent not in (Path("/usr/bin"), Path("/usr/sbin"), Path("/usr/local/bin")):
        return {"kind": "unverified"}
    try:
        actual = path.resolve(strict=True)
        if not actual.is_relative_to("/usr"):
            return {"kind": "unverified"}
        info = actual.lstat()
    except (OSError, RuntimeError):
        return {"kind": "unverified"}
    if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111:
        return {"kind": "unverified"}
    return {"kind": "system", "path": str(actual), "device": info.st_dev, "inode": info.st_ino,
            "bytes": info.st_size, "ctimeNs": info.st_ctime_ns, "mtimeNs": info.st_mtime_ns}


def _signature(parent: int, relative: str, remaining: int, check_budget, *, executable=False) -> tuple[str, int]:
    path = Path(relative)
    with pinned_directory(path.parent, parent) as folder:
        info = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("reproduction inputs must be single-link regular files")
        if executable and not info.st_mode & 0o111:
            raise ValueError("local reproduction program is not executable")
        if info.st_size > remaining:
            raise ValueError("reproduction input byte limit exceeded")
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(path.name, flags, dir_fd=folder), "rb") as stream:
            mounts.require_mount(stream.fileno(), mounts.descriptor_mount(parent))
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                raise ValueError("reproduction input changed during open")
            digest = hashlib.sha256()
            count = 0
            for block in iter(lambda: stream.read(131072), b""):
                count += len(block)
                if count > remaining:
                    raise ValueError("reproduction input byte limit exceeded")
                if check_budget is not None:
                    check_budget(boundary=False)
                digest.update(block)
            if info.st_size != count or os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
                raise ValueError("reproduction input changed while reading")
    return digest.hexdigest(), count


def describe(parent: int, command: Sequence[str], declared: Sequence[str], targets: Sequence[str],
             *, executable: str | None = None, check_budget=None) -> dict[str, Any]:
    """Describe only selected files. Do not copy arguments, environment values or file contents."""
    if len(declared) > MAX_DECLARED:
        raise ValueError(f"at most {MAX_DECLARED} reproduction inputs are supported")
    if not command or not all(isinstance(part, str) and "\x00" not in part for part in command):
        raise ValueError("expected a command with string arguments")
    tool = executable if executable is not None else command[0]
    identity = _tool(tool)
    inputs = {_relative(value) for value in declared}
    names = {path: "manifest" for path in MANIFESTS}
    names.update(dict.fromkeys(inputs, "declared-source"))
    script = _script(command)
    if identity["kind"] == "project" and (tool != command[0] or not script):
        raise ValueError("project executable does not match the recorded command")
    if script:
        names[script] = "script"
    output = []
    remaining = INPUT_LIMIT
    for name, role in sorted(names.items()):
        if any(name == path or name.startswith(path + "/") for path in targets):
            if role == "manifest":
                continue
            raise ValueError("an output cannot also be a reproduction input")
        try:
            digest, size = _signature(parent, name, remaining, check_budget,
                                      executable=identity["kind"] == "project" and name == script)
        except FileNotFoundError:
            if role == "manifest":
                continue
            raise ValueError(f"missing reproduction input: {name}") from None
        remaining -= size
        output.append({"path": name, "role": role, "sha256": digest, "bytes": size})
    invocation = json.dumps([tool, list(command)], separators=(",", ":")).encode("ascii")
    return {"schema": "fixmem.reproduction-inputs/v1", "declared": sorted(inputs),
            "files": output, "network": "isolated", "tool": identity,
            "invocationSha256": hashlib.sha256(invocation).hexdigest()}


def current(root: Path, report: dict[str, Any], *, check_budget=None) -> bool:
    """Compare only after the caller has bound the report to a locally selected project."""
    if report.get("root") != str(root):
        return False
    expected = report.get("inputs")
    command = report.get("command")
    executable = report.get("executable")
    targets = report.get("removePaths")
    if (not isinstance(expected, dict) or not isinstance(expected.get("declared"), list)
            or not isinstance(executable, str) or not isinstance(expected.get("tool"), dict)
            or expected["tool"].get("kind") not in ("system", "project")
            or not isinstance(command, list) or not isinstance(targets, list)
            or not all(isinstance(path, str) for path in targets)):
        return False
    try:
        with pinned_directory(root) as project:
            return expected == describe(project, command, expected["declared"], targets,
                                        executable=executable, check_budget=check_budget)
    except (OSError, ValueError):
        return False
