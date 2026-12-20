"""Hard safety checks applied before a declared cache path may be removed."""

from __future__ import annotations

import json
import os
import shutil
import stat
import struct
import subprocess
from bisect import bisect_left
from pathlib import Path
from typing import Any

from . import xdg
from .fileio import open_regular

PROTECTED_PARTS = {
    ".git", ".hg", ".svn", ".worktrees", ".subactor", ".ssh", ".gnupg",
    "localhistory", "backup", "backups", "snapshots",
    ".cache", ".fixmem", ".planfile", ".koru", ".env", ".netrc", ".aws",
    ".npmrc", ".pypirc", "credentials",
}
DATABASE_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".mdb", ".ibd"}
# Tools keep their own, rebuildable databases in these folders.
TOOL_CACHE_NAMES = {"__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
IMAGE_SUFFIXES = {".qcow2", ".qcow", ".raw", ".img", ".vmdk", ".vdi", ".vhdx"}
QCOW2_MAGIC = b"QFI\xfb"
RESULT_KEYS = ("passed", "ok", "success")


def is_protected_path(relative: str) -> bool:
    return any(protected_name(part) for part in Path(relative).parts)


def protected_name(name: str) -> bool:
    name = name.casefold()
    return name in PROTECTED_PARTS or name.startswith(".env.")


def _git(root: Path, *arguments: str, stdin: bytes | None = None,
         success: tuple[int, ...] = (0,)) -> bytes | None:
    # A hook exports GIT_DIR and similar, which would point at another repository.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        result = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True,
                                timeout=30, check=False, env=environment, input=stdin)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode in success else None


def has_git_repository_marker(root: Path) -> bool:
    marker = Path(root) / ".git"
    if not os.path.lexists(marker):
        return False
    if marker.is_dir():
        return os.path.lexists(marker / "HEAD")
    return marker.is_file() or marker.is_symlink()


def git_tracked_paths(root: Path) -> set[str] | None:
    """Return paths tracked by the repository at root; None means unknown."""
    if not has_git_repository_marker(Path(root)):
        return set()
    raw = _git(root, "ls-files", "-z")
    if raw is None:
        return None
    return {item for item in raw.decode("utf-8", errors="surrogateescape").split("\0") if item}


def _covered(path: str, ordered: list[str]) -> bool:
    """Tell whether a sorted list holds the path or anything below it."""
    index = bisect_left(ordered, path)
    if index < len(ordered) and ordered[index] == path:
        return True
    prefix = path.rstrip("/") + "/"
    index = bisect_left(ordered, prefix)
    return index < len(ordered) and ordered[index].startswith(prefix)


def git_tracked(root: Path, relative: str, tracked: set[str] | None = None) -> bool:
    snapshot = git_tracked_paths(root) if tracked is None else tracked
    return True if snapshot is None else _covered(relative, sorted(snapshot))


class GitIndex:
    """Answer tracking questions from the repository that encloses each path."""

    def __init__(self) -> None:
        self._repositories: dict[Path, Path | None] = {}
        self._tracked: dict[Path, list[str] | None] = {}

    def _repository(self, folder: Path) -> Path | None:
        if folder not in self._repositories:
            if has_git_repository_marker(folder):
                self._repositories[folder] = folder
            else:
                self._repositories[folder] = None if folder == folder.parent else self._repository(folder.parent)
        return self._repositories[folder]

    def tracks(self, path: Path) -> bool:
        repository = self._repository(path.parent)
        if repository is None:
            return False
        if repository not in self._tracked:
            tracked = git_tracked_paths(repository)
            self._tracked[repository] = None if tracked is None else sorted(tracked)
        ordered = self._tracked[repository]
        return True if ordered is None else _covered(path.relative_to(repository).as_posix(), ordered)


def _is_database(path: str) -> bool:
    name = os.path.basename(path)
    if os.path.splitext(name)[1].casefold() in DATABASE_SUFFIXES or name == "PG_VERSION":
        return True
    with open_regular(Path(path)) as stream:
        return stream.read(16) == b"SQLite format 3\0"


def content_problem(path: Path, *, allow_databases: bool = False) -> str | None:
    """Look through the whole path for content that must not be removed."""
    unreadable: list[OSError] = []
    try:
        device = os.lstat(path.parent).st_dev
        if os.lstat(path).st_dev != device:
            return "foreign-mount"
        if not path.is_dir():
            walk: Any = [(str(path.parent), [], [path.name])]
        else:
            walk = os.walk(path, followlinks=False, onerror=unreadable.append)
        for current, dirs, files in walk:
            if ".git" in dirs or ".git" in files:
                return "nested-repository"
            for name in dirs:
                if protected_name(name):
                    return "protected-path"
                if os.lstat(os.path.join(current, name)).st_dev != device:
                    return "foreign-mount"
            for name in files:
                if protected_name(name):
                    return "protected-path"
                item = os.path.join(current, name)
                info = os.lstat(item)
                if info.st_dev != device:
                    return "foreign-mount"
                if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                    return "special-file"
                if not allow_databases and stat.S_ISREG(info.st_mode) and _is_database(item):
                    return "database-file"
    except OSError:
        return "unreadable-content"
    return "unreadable-content" if unreadable else None


def run_result(path: Path) -> str | None:
    """Check the success recorded by JSON files directly inside a run folder."""
    results: list[bool] = []
    try:
        for item in sorted(path.glob("*.json")) if path.is_dir() else []:
            try:
                with open_regular(item) as stream:
                    document = json.load(stream)
            except (ValueError, RecursionError):
                continue
            if isinstance(document, dict):
                results += [document[key] for key in RESULT_KEYS if isinstance(document.get(key), bool)]
    except OSError:
        return "success-unverified"
    if False in results:
        return "run-failed"
    return None if results else "success-unverified"


def _filenames(value: Any) -> list[str]:
    if isinstance(value, dict):
        found = [item for key, item in value.items()
                 if key.rsplit(".", 1)[-1] == "filename" and isinstance(item, str)]
        return found + [name for item in value.values() for name in _filenames(item)]
    if isinstance(value, list):
        return [name for item in value for name in _filenames(item)]
    return []


def _backing_names(stream: Any, header: bytes) -> list[str]:
    offset, size = struct.unpack(">QI", header[8:20])
    if not offset or not size:
        return []
    stream.seek(offset)
    name = os.fsdecode(stream.read(min(size, 4096)))
    if name.startswith("json:"):
        try:
            names = _filenames(json.loads(name[5:]))
        except ValueError:
            names = []
        return names or [name]
    return [name]


class DiskImages:
    """Disk images below the given folders and the base images that they need."""

    def __init__(self, *roots: Path) -> None:
        self.unreadable: list[str] = []
        self._images: list[str] = []
        self._links: list[tuple[str, str]] = []
        self._missing: list[tuple[str, str]] = []

        def failed(error: OSError) -> None:
            self.unreadable.append(str(error.filename))

        for root in roots:
            for current, dirs, files in os.walk(root, followlinks=False, onerror=failed):
                dirs[:] = [name for name in dirs if name != ".git"]
                for name in files:
                    self._read(os.path.join(current, name))
        self._images.sort()

    def _read(self, path: str) -> None:
        names: list[str] = []
        image = os.path.splitext(path)[1].casefold() in IMAGE_SUFFIXES
        try:
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size < 512:
                return
            with open_regular(Path(path)) as stream:
                header = stream.read(20)
                if header[:4] == QCOW2_MAGIC:
                    image = True
                    names = _backing_names(stream, header)
        except OSError:
            self.unreadable.append(path)
        if image:
            self._images.append(path)
        for name in names:
            name = name.removeprefix("file:")
            base = os.path.realpath(os.path.join(os.path.dirname(path), name))
            if os.path.exists(base):
                self._links.append((path, base))
            else:
                # Recorded in a container or before a move: only the name is left to compare.
                self._missing.append((path, os.path.basename(name)))

    def problem(self, path: Path) -> str | None:
        own = str(path)
        prefix = own + "/"

        def inside(item: str) -> bool:
            return item == own or item.startswith(prefix)

        if any(inside(base) and not inside(image) for image, base in self._links):
            return "disk-image-in-use"
        index = bisect_left(self._images, own)
        images = []
        while index < len(self._images) and self._images[index].startswith(own):
            if inside(self._images[index]):
                images.append(self._images[index])
            index += 1
        if not images:
            return None
        names = {os.path.basename(item) for item in images}
        if self.unreadable or any(name in names and not inside(image) for image, name in self._missing):
            return "disk-image-unverified"
        return None


PROC_PATH = Path("/proc")


def _open_paths_lsof() -> tuple[set[str], int]:
    executable = shutil.which("lsof")
    if not executable:
        return set(), 1
    try:
        completed = subprocess.run(
            [executable, "-w", "-F", "n", "-d", "cwd,fd"],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set(), 1
    result: set[str] = set()
    for line in completed.stdout.splitlines():
        if line.startswith("n") and len(line) > 1:
            target = line[1:]
            if target.startswith("/"):
                result.add(os.path.realpath(target))
    return result, 0 if completed.returncode == 0 else 1


def open_paths() -> tuple[set[str], int]:
    """Return paths held by processes and the number of processes not visible to us."""
    if not PROC_PATH.is_dir():
        return _open_paths_lsof()
    result: set[str] = set()
    hidden = 0
    try:
        processes = [item for item in PROC_PATH.iterdir() if item.name.isdecimal()]
    except OSError:
        return result, 1
    for entry in processes:
        try:
            with (entry / "cmdline").open("rb") as command:
                if not command.read(1):
                    continue  # kernel thread or finished process
            links = [entry / "cwd", entry / "exe", *(entry / "fd").iterdir()]
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            hidden += 1
            continue
        incomplete = False
        for link in links:
            try:
                target = os.readlink(link)
            except (FileNotFoundError, ProcessLookupError):
                continue  # descriptor was closed during the snapshot
            except OSError:
                incomplete = True
                continue
            if target.startswith("/"):
                result.add(os.path.realpath(target))
        hidden += int(incomplete)
    return result, hidden


def is_tool_cache(path: Path, disposition: str) -> bool:
    return disposition == "generated" and (path.name in TOOL_CACHE_NAMES or path.suffix == ".pyc")


def check_candidate(path: Path, relative: str, entry: dict[str, Any], *, git: GitIndex,
                    opened: list[str]) -> str | None:
    """Return why a path must stay. ``opened`` must be sorted."""
    if is_protected_path(relative):
        return "protected-path"
    if xdg.is_durable_path(path):
        return "xdg-durable"
    if git.tracks(path):
        return "git-tracked"
    if _covered(str(path), opened):
        return "open-by-process"
    reason = content_problem(path, allow_databases=is_tool_cache(path, entry["disposition"]))
    if reason is None and entry["disposition"] == "temporary" and entry["cleanup"] == "after-success":
        reason = run_result(path)
    return reason
