"""Hard safety checks applied before a declared cache path may be removed."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

PROTECTED_PARTS = {
    ".git", ".hg", ".svn", ".worktrees", ".subactor", ".ssh", ".gnupg",
    "localhistory", "backup", "backups", "snapshots",
}
DATABASE_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".mdb", ".ibd"}


def is_protected_path(relative: str) -> bool:
    parts = {part.casefold() for part in Path(relative).parts}
    return bool(parts & {part.casefold() for part in PROTECTED_PARTS})


def is_git_repository(root: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return result.returncode == 0 and result.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def git_tracked_paths(root: Path) -> set[str] | None:
    """Return tracked paths once per project; None means Git state is unknown."""
    try:
        if not (root / ".git").exists() and not (root / ".git").is_symlink():
            return set()
    except OSError:
        return None
    if not is_git_repository(root):
        return set()
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    raw = result.stdout.decode("utf-8", errors="surrogateescape")
    return {item for item in raw.split("\0") if item}


def _path_covered(relative: str, tracked: set[str]) -> bool:
    prefix = relative.rstrip("/") + "/"
    return any(path == relative or path.startswith(prefix) for path in tracked)


def git_tracked(root: Path, relative: str, tracked: set[str] | None = None) -> bool:
    snapshot = git_tracked_paths(root) if tracked is None else tracked
    if snapshot is None:
        return True
    return _path_covered(relative, snapshot)


def contains_nested_repository(root: Path, relative: str) -> bool:
    path = root / relative
    if not path.is_dir() or path.is_symlink():
        return False
    for current, dirs, files in os.walk(path, followlinks=False):
        current_path = Path(current)
        if current_path != root and any(name == ".git" for name in dirs + files):
            return True
    return False


def has_foreign_mount(root: Path, relative: str) -> bool:
    try:
        root_device = os.lstat(root).st_dev
        path = root / relative
        if not path.exists():
            return False
        if os.lstat(path).st_dev != root_device:
            return True
        if path.is_dir() and not path.is_symlink():
            for current, dirs, files in os.walk(path, followlinks=False):
                for name in dirs:
                    child = os.path.join(current, name)
                    try:
                        if os.lstat(child).st_dev != root_device:
                            return True
                    except OSError:
                        continue
    except OSError:
        return False
    return False


def is_database_file(root: Path, relative: str) -> bool:
    path = root / relative
    if path.suffix.casefold() in DATABASE_SUFFIXES:
        return True
    if path.is_file() and not path.is_symlink():
        try:
            with path.open("rb") as stream:
                return stream.read(16) == b"SQLite format 3\0"
        except OSError:
            return False
    return False


def open_paths() -> set[str]:
    """Resolve paths currently held by processes via /proc (best effort)."""
    result: set[str] = set()
    proc = Path("/proc")
    if not proc.is_dir():
        return result
    for entry in proc.glob("[0-9]*"):
        try:
            for name in ("cwd", "exe"):
                try:
                    target = os.readlink(entry / name)
                    if target.startswith("/"):
                        result.add(os.path.realpath(target))
                except OSError:
                    pass
            for fd in (entry / "fd").iterdir():
                try:
                    target = os.readlink(fd)
                except OSError:
                    continue
                if target.startswith("/"):
                    result.add(os.path.realpath(target))
        except (OSError, PermissionError):
            continue
    return result


def path_in_use(path: Path, open_set: set[str]) -> bool:
    try:
        resolved = str(path.resolve())
    except OSError:
        return False
    if resolved in open_set:
        return True
    prefix = resolved.rstrip("/") + "/"
    return any(item.startswith(prefix) for item in open_set)


def check_candidate(root: Path, relative: str, entry: dict[str, Any], *, open_set: set[str] | None = None,
                    tracked_paths: set[str] | None = None) -> str | None:
    if is_protected_path(relative):
        return "protected-path"
    if git_tracked(root, relative, tracked_paths):
        return "git-tracked"
    if contains_nested_repository(root, relative):
        return "nested-repository"
    if has_foreign_mount(root, relative):
        return "foreign-mount"
    if is_database_file(root, relative):
        return "database-file"
    if open_set is not None and path_in_use(root / relative, open_set):
        return "open-by-process"
    return None
