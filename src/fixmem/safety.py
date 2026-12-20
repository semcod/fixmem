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

from . import fileio, xdg
from .fileio import open_regular, pinned_directory
from .removal import CheckedTree, stamp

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


def _is_database(path: str, *, dir_fd: int | None = None) -> bool:
    name = os.path.basename(path)
    if os.path.splitext(name)[1].casefold() in DATABASE_SUFFIXES or name == "PG_VERSION":
        return True
    with open_regular(Path(path), dir_fd=dir_fd) as stream:
        return stream.read(16) == b"SQLite format 3\0"


def content_problem(path: Path, *, allow_databases: bool = False,
                    manifest: CheckedTree | None = None) -> str | None:
    """Check the actual nodes and optionally record exactly what was examined."""
    use_fds = fileio.PINNED_READS

    def visit(folder: Path, relative: str, expected: os.stat_result, fd: int | None) -> str | None:
        if fd is None and (folder.resolve(strict=True) != folder or stamp(folder.lstat()) != stamp(expected)):
            return "directory-changed"
        if fd is not None and stamp(os.fstat(fd)) != stamp(expected):
            return "directory-changed"
        with os.scandir(fd if fd is not None else folder) as entries:
            for entry in entries:
                name = entry.name
                if name == ".git":
                    return "nested-repository"
                if protected_name(name):
                    return "protected-path"
                info = entry.stat(follow_symlinks=False)
                if info.st_dev != expected.st_dev:
                    return "foreign-mount"
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    return "reparse-point"
                if manifest is not None:
                    manifest.add(relative, name, info)
                if stat.S_ISDIR(info.st_mode):
                    nested = os.path.join(relative, name)
                    if fd is None:
                        problem = visit(folder / name, nested, info, None)
                    else:
                        with pinned_directory(Path(name), fd) as child:
                            problem = visit(folder / name, nested, info, child)
                    if problem:
                        return problem
                elif stat.S_ISREG(info.st_mode):
                    if not allow_databases and _is_database(
                            name if fd is not None else str(folder / name), dir_fd=fd):
                        return "database-file"
                elif not stat.S_ISLNK(info.st_mode):
                    return "special-file"
        after = os.fstat(fd) if fd is not None else folder.lstat()
        return None if stamp(after) == stamp(expected) else "directory-changed"

    try:
        info = path.lstat()
        if info.st_dev != path.parent.lstat().st_dev:
            return "foreign-mount"
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return "reparse-point"
        if stat.S_ISDIR(info.st_mode):
            if use_fds:
                with pinned_directory(path) as fd:
                    return visit(path, "", info, fd)
            return visit(path, "", info, None)
        if stat.S_ISLNK(info.st_mode):
            return "symlink"
        if not stat.S_ISREG(info.st_mode):
            return "special-file"
        if not allow_databases and _is_database(str(path)):
            return "database-file"
    except (OSError, ValueError, RecursionError, RuntimeError):
        return "unreadable-content"
    return None


RESULT_LIMIT = 1 << 20


def _result_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ambiguous run result")
        result[key] = value
    return result


def run_result(path: Path) -> str | None:
    """Only unambiguous, bounded JSON in a live directory can establish success."""
    success = False
    try:
        if not stat.S_ISDIR(path.lstat().st_mode):
            return "success-unverified"
        with os.scandir(path) as entries:
            for entry in entries:
                if not entry.name.endswith(".json"):
                    continue
                with open_regular(Path(entry.path)) as stream:
                    raw = stream.read(RESULT_LIMIT + 1)
                if len(raw) > RESULT_LIMIT:
                    return "success-unverified"
                document = json.loads(raw, object_pairs_hook=_result_object)
                if isinstance(document, dict):
                    for key in RESULT_KEYS:
                        if key in document:
                            if not isinstance(document[key], bool):
                                return "success-unverified"
                            if document[key] is False:
                                return "run-failed"
                            success = True
    except (OSError, ValueError, RecursionError):
        return "success-unverified"
    return None if success else "success-unverified"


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
            [executable, "-nP", "-F0n"],
            capture_output=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set(), 1
    result: set[str] = set()
    for field in completed.stdout.split(b"\0"):
        field = field.lstrip(b"\n")
        if field.startswith(b"n/"):
            result.add(os.path.realpath(os.fsdecode(field[1:])))
    # A successful query may still expose only the current user's processes.
    verified = (getattr(os, "geteuid", lambda: None)() == 0 and completed.returncode == 0
                and not completed.stderr and bool(result))
    return result, 0 if verified else 1


def _restricted_proc() -> bool:
    if PROC_PATH != Path("/proc"):
        return False
    try:
        with (PROC_PATH / "self/mountinfo").open("rb") as stream:
            for line in stream:
                parts = line.split()
                if len(parts) > 6 and parts[4] == b"/proc":
                    options = parts[5].split(b",") + parts[-1].split(b",")
                    return any(option.startswith(b"hidepid=") and option not in (b"hidepid=0", b"hidepid=off")
                               for option in options)
    except OSError:
        pass
    return True


def open_paths() -> tuple[set[str], int]:
    """Return paths held by processes and the number of processes not visible to us."""
    if not PROC_PATH.is_dir():
        return _open_paths_lsof()
    result: set[str] = set()
    hidden = int(_restricted_proc())
    try:
        processes = [item for item in PROC_PATH.iterdir() if item.name.isdecimal()]
    except OSError:
        return result, 1
    if not processes:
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
                    opened: list[str], manifest: CheckedTree | None = None) -> str | None:
    """Return why a path must stay. ``opened`` must be sorted."""
    if is_protected_path(relative):
        return "protected-path"
    if xdg.is_durable_path(path):
        return "xdg-durable"
    if git.tracks(path):
        return "git-tracked"
    if _covered(str(path), opened):
        return "open-by-process"
    reason = content_problem(path, allow_databases=is_tool_cache(path, entry["disposition"]), manifest=manifest)
    if reason is None and entry["disposition"] == "temporary" and entry["cleanup"] == "after-success":
        reason = run_result(path)
    return reason
