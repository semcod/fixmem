"""Bounded local reads for discovery and diagnostics."""

import hashlib
import os
import secrets
import stat
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .budget import BudgetExceeded, active_budget, checkpoint

PINNED_READS = (
    hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.scandir in os.supports_fd
    and all(function in os.supports_dir_fd for function in (os.open, os.stat))
)
PINNED_REMOVAL = PINNED_READS and all(
    function in os.supports_dir_fd for function in (os.mkdir, os.unlink, os.rmdir)
)


def linked(info: os.stat_result) -> bool:
    """Include junctions and other reparse points on path-only platforms."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def entry_metadata(entry: os.DirEntry) -> os.stat_result:
    """Windows DirEntry.stat omits device, inode and link count."""
    if os.name == "nt":
        return os.lstat(entry.path)
    return entry.stat(follow_symlinks=False)


def check_parents(path: Path) -> None:
    for folder in reversed(path.absolute().parents):
        if linked(folder.lstat()):
            raise OSError(f"linked parent directory: {folder}")


def checked_path(path: Path, *, allow_missing: bool = False) -> Path:
    """Reject links before normalizing '..', including on creation paths."""
    path = Path(path).absolute()
    current = Path(path.anchor)
    for pos, part in enumerate(path.parts[1:], 1):
        if part == "..":
            current = current.parent
            continue
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not allow_missing or ".." in path.parts[pos + 1:]:
                raise
            return current.joinpath(*path.parts[pos + 1:])
        if linked(info):
            raise ValueError(f"linked path component: {current}")
        if pos < len(path.parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(str(current))
    return current


@contextmanager
def open_regular(path: Path, *, dir_fd=None):
    """Reject links, devices and changes between inspection and opening."""
    if dir_fd is None and PINNED_READS:
        # Reject absent markers and non-regular nodes before opening anything.
        original = path.lstat()
        if linked(original) or not stat.S_ISREG(original.st_mode):
            raise OSError(f"not a regular file: {path}")
        with ExitStack() as stack:
            try:
                parent = stack.enter_context(pinned_directory(path.parent))
            except ValueError as error:
                raise OSError(str(error)) from error
            with open_regular(Path(path.name), dir_fd=parent) as stream:
                if not os.path.samestat(original, os.fstat(stream.fileno())):
                    raise OSError(f"file changed during open: {path}")
                yield stream
        return
    if dir_fd is None:
        check_parents(path)
    elif len(path.parts) != 1 or path.name == "..":
        raise OSError("expected a direct child of the pinned directory")
    before = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if linked(before) or not stat.S_ISREG(before.st_mode):
        raise OSError(f"not a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        if linked(opened) or not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise OSError(f"file changed during open: {path}")
        if dir_fd is None:
            check_parents(path)
            current = path.lstat()
            if linked(current) or not os.path.samestat(opened, current):
                raise OSError(f"file changed during open: {path}")
        yield stream


def json_bytes(stream, *, limit: int | None = None) -> bytes:
    """Reserve room for UTF-8 decoding, JSON objects and validation before reading."""
    info = os.fstat(stream.fileno())
    size = info.st_size
    if limit is not None and size > limit:
        raise ValueError(f"JSON input exceeds {limit} bytes")
    budget = active_budget()
    if budget is not None:
        budget.check_report()
        available = budget.helper_memory_bytes()
        # A dense array of small containers can occupy many times its wire size.
        if available is not None and size > available // 32:
            raise BudgetExceeded("max-memory")
    raw = stream.read(size + 1)
    if len(raw) != size or os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
        raise ValueError("JSON input changed while reading")
    if budget is not None:
        budget.check_report()
    return raw


def checked_read(path: Path, size: int, expected: os.stat_result) -> bytes:
    """Keep an open failure distinct from a genuinely empty source."""
    with open_regular(path) as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(expected, before) or expected.st_ctime_ns != before.st_ctime_ns:
            raise OSError(f"file changed before reading: {path}")
        data = stream.read(size)
        after = os.fstat(stream.fileno())
        if (len(data) != min(before.st_size, size) or before.st_size != after.st_size
                or before.st_ctime_ns != after.st_ctime_ns or before.st_mtime_ns != after.st_mtime_ns):
            raise OSError(f"file changed during read: {path}")
        return data


def regular_header(path: Path, size: int) -> bytes:
    """Read only regular files, including when a link or FIFO replaces a file."""
    try:
        with open_regular(path) as stream:
            return stream.read(size)
    except OSError:
        return b""


@contextmanager
def pinned_directory(path, parent=None, *, create=False):
    """Pin each component, without resolving links."""
    if not PINNED_READS:
        raise ValueError("this operation requires no-follow directory descriptors")
    if parent is None:
        path = Path(path).absolute()
    elif path.is_absolute():
        raise ValueError("expected a relative directory under the pinned parent")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags) if parent is None else os.dup(parent)
    try:
        for part in path.parts:
            if part == "/":
                continue
            if part == "..":
                raise ValueError("parent traversal in directory path")
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except NotADirectoryError as exc:
                raise ValueError(f"linked or invalid directory: {part}") from exc
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def listing(directory: Path):
    """Open a read-only listing, returning the identity used to start the scan."""
    if PINNED_READS:
        with pinned_directory(directory) as fd, os.scandir(fd) as entries:
            yield os.fstat(fd), entries
    else:
        # A private scan can recheck names before and after a listing. This
        # fallback is never an anchor for creating, moving or removing data.
        try:
            path = checked_path(directory)
        except ValueError as error:
            raise OSError(str(error)) from error
        info = path.lstat()
        if linked(info) or not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(str(path))
        with os.scandir(path) as entries:
            yield info, entries
        try:
            current = checked_path(path).lstat()
        except ValueError as error:
            raise OSError(str(error)) from error
        if linked(current) or not os.path.samestat(info, current):
            raise OSError(f"directory changed during listing: {path}")


def directory_entries(directory: Path) -> Generator[tuple[str, bool, bool], None, None]:
    """Yield names with directory and link flags, without following a directory alias."""
    if PINNED_READS:
        try:
            with pinned_directory(directory) as fd, os.scandir(fd) as entries:
                for entry in entries:
                    checkpoint()
                    yield entry.name, entry.is_dir(follow_symlinks=False), entry.is_symlink()
        except ValueError as error:
            raise OSError(str(error)) from error
    else:
        check_parents(directory)
        if linked(directory.lstat()):
            raise OSError(f"refusing linked directory: {directory}")
        with os.scandir(directory) as entries:
            for entry in entries:
                checkpoint()
                info = entry_metadata(entry)
                is_link = linked(info)
                yield entry.name, stat.S_ISDIR(info.st_mode) and not is_link, is_link


def walk_live(root: Path, *, onerror: Callable[[OSError], None] | None = None, include_links: bool = False
              ) -> Iterator[tuple[Path, list[str], list[str]]]:
    """Offer one prunable subdirectory or at most 512 file names at a time."""
    stack = [(root, directory_entries(root))]
    files = []
    try:
        while stack:
            current, entries = stack[-1]
            try:
                item = next(entries, None)
            except OSError as error:
                if onerror is None:
                    raise
                onerror(error)
                item = None
            if item is None:
                stack.pop()
                if files:
                    yield current, [], files
                    files = []
                continue
            name, folder, is_link = item
            if is_link and not include_links:
                continue
            if is_link or not folder:
                files.append(name)
                if len(files) == 512:
                    yield current, [], files
                    files = []
                continue
            descend = [name]
            yield current, descend, files
            files = []
            if descend:
                child = current / name
                stack.append((child, directory_entries(child)))
    finally:
        for _, entries in reversed(stack):
            entries.close()


def file_revision(path: Path, *, dir_fd=None) -> str | None:
    """Hash a regular file in bounded chunks, distinguishing an absent file."""
    try:
        with open_regular(path, dir_fd=dir_fd) as source:
            digest = hashlib.sha256()
            for block in iter(lambda: source.read(65536), b""):
                digest.update(block)
            return digest.hexdigest()
    except FileNotFoundError:
        return None


UNCHECKED = object()


def atomic_write(path: Path, text: str, mode: int = 0o600, *, expected_sha256=UNCHECKED) -> None:
    """Replace a declaration or receipt relative to the verified parent directory."""
    with pinned_directory(path.absolute().parent, create=True) as parent:
        temporary = ".fixmem-" + secrets.token_hex(12)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o600, dir_fd=parent)
        try:
            try:
                pending = memoryview(text.encode("utf-8"))
                while pending:
                    written = os.write(fd, pending)
                    if written <= 0:
                        raise OSError("short write")
                    pending = pending[written:]
                os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
            if expected_sha256 is None:
                # link cannot overwrite a concurrent creator. Both names refer to
                # the complete, synced file until the private name is unlinked.
                try:
                    os.link(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                except FileExistsError as error:
                    raise ValueError(f"declaration changed during creation: {path}") from error
                os.unlink(temporary, dir_fd=parent)
            else:
                if (expected_sha256 is not UNCHECKED
                        and expected_sha256 != file_revision(Path(path.name), dir_fd=parent)):
                    raise ValueError(f"declaration changed during write: {path}")
                os.replace(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass
            raise
        os.fsync(parent)
