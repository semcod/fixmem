"""Hard safety checks applied before a declared cache path may be removed."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import time
from bisect import bisect_left
from functools import cached_property
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from . import fileio, xdg
from .budget import BudgetExceeded, ScanBudget, active_budget, checkpoint
from .fileio import open_regular, pinned_directory
from .gitfiles import Listing, Listings, limited_command
from .removal import CheckedTree, stamp

PROTECTED_PARTS = {
    ".git", ".hg", ".svn", ".worktrees", ".subactor", ".ssh", ".gnupg",
    "localhistory", "backup", "backups", "snapshots",
    ".cache", ".cache.json", ".fixmem", ".planfile", ".koru", ".env", ".netrc", ".aws",
    ".npmrc", ".pypirc", "credentials", ".azure", ".kube", ".password-store", ".docker",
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
    name = name.casefold().rstrip(". ")
    return name in PROTECTED_PARTS or name.startswith(".env.")


def _git(root: Path, *arguments: str, stdin: bytes | None = None,
         success: tuple[int, ...] = (0,), stdout: BinaryIO | None = None,
         budget: ScanBudget | None = None) -> bytes | None:
    # A hook exports GIT_DIR and similar, which would point at another repository.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    budget = budget or active_budget()
    timeout = 30.0
    command = ["git", "-C", str(root), "-c", "core.fsmonitor=false",
               "-c", "core.untrackedCache=false", *arguments]
    headroom = None
    if budget:
        budget.check_report()
        headroom = budget.helper_memory_bytes()
        if headroom is not None:
            command = limited_command(command, headroom)
        if budget.deadline is not None:
            timeout = min(timeout, max(0.0, budget.deadline - time.monotonic()))
    try:
        result = subprocess.run(command,
                                stdout=stdout if stdout is not None else subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=False,
                                env=environment, input=stdin)
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if budget:
            budget.check_report()
    if result.returncode in success:
        return result.stdout or b""
    if headroom is not None:
        # A non-zero result alone cannot distinguish ENOMEM from a Git error.
        raise BudgetExceeded("git-limited-query-failed")
    return None


def has_git_repository_marker(root: Path) -> bool:
    marker = Path(root) / ".git"
    try:
        info = marker.lstat()
        if fileio.linked(info) or not stat.S_ISDIR(info.st_mode):
            return True
        # A placeholder directory is not a repository. A damaged repository
        # with a missing HEAD must still block a cleanup decision.
        for name in ("HEAD", "index", "config", "commondir", "objects"):
            try:
                (marker / name).lstat()
                return True
            except FileNotFoundError:
                continue
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def git_tracked_paths(root: Path, *, listings: Listings | None = None, names: tuple[str, ...] = (),
                      budget: ScanBudget | None = None) -> set[str] | Listing | None:
    """Keep the original set API for callers requesting a materialized snapshot."""
    budget = budget or active_budget()
    if not has_git_repository_marker(Path(root)):
        return set()
    try:
        marker = root / ".git"
        info = marker.lstat()
        if fileio.linked(info):
            return None
        if stat.S_ISDIR(info.st_mode):
            for name in ("HEAD", "config", "index"):
                try:
                    item = (marker / name).lstat()
                except FileNotFoundError:
                    if name == "HEAD":
                        return None
                    continue
                if fileio.linked(item) or not stat.S_ISREG(item.st_mode):
                    return None
                if name == "index" and budget:
                    headroom = budget.helper_memory_bytes()
                    if headroom is not None and item.st_size > headroom:
                        raise BudgetExceeded("max-memory")
        elif not stat.S_ISREG(info.st_mode):
            return None
        output = listings.file if listings is not None else None
        start = output.seek(0, os.SEEK_END) if output is not None else 0
        raw = _git(root, "--literal-pathspecs", "ls-files", "-z", "--", *names, stdout=output, budget=budget)
        if raw is None:
            return None
        if listings is not None:
            return listings.index(start, budget)
        return {os.fsdecode(item) for item in raw.split(b"\0") if item}
    except (OSError, ValueError):
        return None


def _covered(path: str, ordered: list[str]) -> bool:
    """Tell whether a sorted list holds the path or anything below it."""
    index = bisect_left(ordered, path)
    if index < len(ordered) and ordered[index] == path:
        return True
    prefix = path.rstrip("/") + "/"
    index = bisect_left(ordered, prefix)
    return index < len(ordered) and ordered[index].startswith(prefix)


def git_tracked(root: Path, relative: str, tracked: set[str] | Listing | None = None) -> bool:
    if tracked is None:
        return GitIndex().tracks(root / relative)
    if isinstance(tracked, Listing):
        return tracked.covers(relative)
    return _covered(relative, sorted(tracked))


class GitIndex:
    """Answer tracking questions from all repositories enclosing each path."""

    def __init__(self) -> None:
        self._repositories: dict[Path, Path | None] = {}
        self._tracked: dict[Path, set[str] | Listing | None] = {}
        self._listings: Listings | None = None

    def listing(self, repository: Path, names: tuple[str, ...] = (),
                budget: ScanBudget | None = None) -> set[str] | Listing | None:
        try:
            if self._listings is None:
                self._listings = Listings()
            return git_tracked_paths(repository, listings=self._listings, names=names, budget=budget)
        except OSError:
            return None

    def _repository(self, folder: Path) -> Path | None:
        if folder not in self._repositories:
            if has_git_repository_marker(folder):
                self._repositories[folder] = folder
            else:
                self._repositories[folder] = None if folder == folder.parent else self._repository(folder.parent)
        return self._repositories[folder]

    def repositories(self, folder: Path) -> Iterator[Path]:
        repository = self._repository(folder)
        while repository is not None:
            yield repository
            if repository == repository.parent:
                break
            repository = self._repository(repository.parent)

    def tracks(self, path: Path) -> bool:
        for repository in self.repositories(path.parent):
            if repository not in self._tracked:
                self._tracked[repository] = self.listing(repository)
            tracked = self._tracked[repository]
            try:
                if tracked is None or git_tracked(repository, path.relative_to(repository).as_posix(), tracked):
                    return True
            except OSError:
                return True
        return False


def _is_database(path: str, *, dir_fd: int | None = None) -> bool:
    name = os.path.basename(path)
    if os.path.splitext(name)[1].casefold() in DATABASE_SUFFIXES or name == "PG_VERSION":
        return True
    with open_regular(Path(path), dir_fd=dir_fd) as stream:
        return stream.read(16) == b"SQLite format 3\0"


def content_problem(path: Path, *, allow_databases: bool = False,
                    manifest: CheckedTree | None = None,
                    protected_inodes: frozenset[tuple[int, int]] = frozenset()) -> str | None:
    """Check the actual nodes and optionally record exactly what was examined."""
    use_fds = fileio.PINNED_READS

    def visit(folder: Path, relative: str, expected: os.stat_result, fd: int | None) -> str | None:
        if fd is None and (folder.resolve(strict=True) != folder or stamp(folder.lstat()) != stamp(expected)):
            return "directory-changed"
        if fd is not None and stamp(os.fstat(fd)) != stamp(expected):
            return "directory-changed"
        with os.scandir(fd if fd is not None else folder) as entries:
            for entry in entries:
                checkpoint()
                name = entry.name
                if name == ".git":
                    return "nested-repository"
                if protected_name(name):
                    return "protected-path"
                info = fileio.entry_metadata(entry)
                if (info.st_dev, info.st_ino) in protected_inodes:
                    return "protected-path"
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
        if (info.st_dev, info.st_ino) in protected_inodes:
            return "protected-path"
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
                checkpoint()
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
            for current, dirs, files in fileio.walk_live(root, onerror=failed):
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

# Even in NUL-delimited output lsof quotes bytes in names. Decode the
# filesystem bytes before applying the platform's filename encoding.
_LSOF_ESCAPES = {b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"\\": b"\\"}
_LSOF_ESCAPE = re.compile(rb"\\(x[0-9a-fA-F]{2}|.?)", re.DOTALL)
_LSOF_CARET = re.compile(rb"\^([A-_])")
_LSOF_QUOTE = re.compile(rb"[\x01-\x1f\\\x7f-\xff]")
_LSOF_SPELLING = {bytes([i]): bytes([ord("^"), i + 64]) for i in range(1, 32)}
_LSOF_SPELLING.update({value: b"\\" + key for key, value in _LSOF_ESCAPES.items()})


def _lsof_names(raw: bytes) -> tuple[set[bytes], bool]:
    certain = True

    def unquote(match: re.Match[bytes]) -> bytes:
        nonlocal certain
        token = match[1]
        if token in _LSOF_ESCAPES:
            return _LSOF_ESCAPES[token]
        if len(token) == 3:
            value = int(token[1:], 16)
            if value not in (0, ord("/")):
                return bytes([value])
        certain = False
        return match[0]

    literal = _LSOF_ESCAPE.sub(unquote, raw)
    if not _LSOF_CARET.search(raw):
        return {literal}, certain
    # A printable "^A" and byte 1 look identical. Keep both spellings
    # and treat the query as incomplete even if lsof exited successfully.
    controls = _LSOF_CARET.sub(lambda match: bytes([match[1][0] - 64]), raw)
    return {literal, _LSOF_ESCAPE.sub(unquote, controls), raw}, False


def _open_in_tree(path: Path, ordered: list[str]) -> bool:
    value = str(path)
    if _covered(value, ordered):
        return True
    # /proc/PID/maps leaves literal backslashes intact but quotes newlines.
    # Match the kernel spelling for names containing both kinds of character.
    mapped = value.replace("\n", "\\012")
    if mapped != value and _covered(mapped, ordered):
        return True
    # A name can mix any number of literal carets and control bytes.
    # Compare its C-locale spelling instead of expanding every permutation.
    spelling = os.fsdecode(_LSOF_QUOTE.sub(
        lambda m: _LSOF_SPELLING.get(m[0]) or b"\\x%02x" % m[0][0], os.fsencode(value)
    ))
    return spelling != value and _covered(spelling, ordered)


def _open_paths_lsof() -> tuple[set[str], int]:
    if os.name != "posix":
        return set(), 1
    executable = shutil.which("lsof", path=os.defpath + ":/usr/sbin:/sbin")
    if not executable:
        return set(), 1
    try:
        completed = subprocess.run(
            [executable, "-nP", "-F0n"],
            capture_output=True, timeout=15, check=False, env=dict(os.environ, LC_ALL="C"),
        )
    except (OSError, subprocess.SubprocessError):
        return set(), 1
    result: set[str] = set()
    certain = completed.stdout.rstrip(b"\n").endswith(b"\0")
    for field in completed.stdout.split(b"\0"):
        field = field.lstrip(b"\n")
        if field.startswith(b"n/"):
            names, clear = _lsof_names(field[1:])
            certain &= clear
            for name in names:
                path = os.fsdecode(name)
                result.add(path)
                result.add(os.path.realpath(path))
    # A successful query may still expose only the current user's processes.
    verified = (getattr(os, "geteuid", lambda: None)() == 0 and completed.returncode == 0
                and not completed.stderr and bool(result) and certain)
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
    if sys.platform != "linux" or not PROC_PATH.is_dir():
        return _open_paths_lsof()
    result: set[str] = set()
    hidden = int(_restricted_proc())
    try:
        processes = [item for item in PROC_PATH.iterdir() if item.name.isdecimal()]
    except OSError:
        return result, 1
    if not processes:
        return result, 1

    def remember(target: str) -> None:
        if target.startswith("/") and target not in result:
            result.add(target)
            result.add(os.path.realpath(target))

    for entry in processes:
        checkpoint()
        incomplete = False
        links = [entry / "cwd", entry / "exe"]
        try:
            links.extend((entry / "fd").iterdir())
        except (FileNotFoundError, ProcessLookupError):
            pass
        except OSError:
            incomplete = True
        for link in links:
            checkpoint()
            try:
                target = os.readlink(link)
            except (FileNotFoundError, ProcessLookupError):
                continue  # descriptor was closed during the snapshot
            except OSError:
                incomplete = True
                continue
            remember(target)
        # A mapping can outlive the file descriptor used to create it.
        # cmdline is also writable by a process, so an empty cmdline cannot
        # establish that there are no open files.
        try:
            with (entry / "maps").open("rb") as mappings:
                for line in mappings:
                    checkpoint()
                    fields = line.rstrip(b"\n").split(None, 5)
                    if len(fields) != 6 or not fields[5].startswith(b"/"):
                        continue
                    name = fields[5]
                    remember(os.fsdecode(name))
                    # The kernel escapes newlines as a literal backslash-012.
                    # Preserve both spellings because original names can
                    # contain those characters too.
                    if b"\\012" in name:
                        remember(os.fsdecode(name.replace(b"\\012", b"\n")))
        except (FileNotFoundError, ProcessLookupError):
            pass
        except OSError:
            incomplete = True
        hidden += int(incomplete)
    return result, hidden


class ProcessSnapshot:
    """Share one visibility check across a diagnostic request, only when needed."""

    @cached_property
    def observed(self) -> tuple[set[str], int]:
        return open_paths()

    @cached_property
    def ordered(self) -> list[str]:
        return sorted(self.observed[0])

    @property
    def visibility(self) -> str:
        return "incomplete" if self.observed[1] else "complete"

    def in_use(self, path: Path) -> bool | None:
        if _open_in_tree(path, self.ordered):
            return True
        return None if self.observed[1] else False


def is_tool_cache(path: Path, disposition: str) -> bool:
    return disposition == "generated" and (path.name in TOOL_CACHE_NAMES or path.suffix == ".pyc")


def check_candidate(path: Path, relative: str, entry: dict[str, Any], *, git: GitIndex,
                    opened: list[str], manifest: CheckedTree | None = None) -> str | None:
    """Return why a path must stay. ``opened`` must be sorted."""
    if is_protected_path(relative):
        return "protected-path"
    if reason := xdg.retention_reason(path):
        return reason
    if git.tracks(path):
        return "git-tracked"
    if _open_in_tree(path, opened):
        return "open-by-process"
    root = path.parents[len(Path(relative).parts) - 1]
    protected_inodes = set()
    for name in (".cache", ".cache.json"):
        try:
            info = (root / name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return "unreadable-content"
        protected_inodes.add((info.st_dev, info.st_ino))
    reason = content_problem(path, allow_databases=is_tool_cache(path, entry["disposition"]),
                             manifest=manifest, protected_inodes=frozenset(protected_inodes))
    if reason is None and entry["disposition"] == "temporary" and entry["cleanup"] == "after-success":
        reason = run_result(path)
    return reason
