"""Bounded local reads for discovery and diagnostics."""

import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path

PINNED_READS = (
    hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.scandir in os.supports_fd
    and all(function in os.supports_dir_fd for function in (os.open, os.stat))
)


def linked(info: os.stat_result) -> bool:
    """Include junctions and other reparse points on path-only platforms."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def check_parents(path: Path) -> None:
    for folder in reversed(path.absolute().parents):
        if linked(folder.lstat()):
            raise OSError(f"linked parent directory: {folder}")


@contextmanager
def open_regular(path: Path, *, dir_fd=None):
    """Reject links, devices and changes between inspection and opening."""
    if dir_fd is None and not PINNED_READS:
        check_parents(path)
    before = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if linked(before) or not stat.S_ISREG(before.st_mode):
        raise OSError(f"not a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        if linked(opened) or not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise OSError(f"file changed during open: {path}")
        if dir_fd is None and not PINNED_READS:
            check_parents(path)
            current = path.lstat()
            if linked(current) or not os.path.samestat(opened, current):
                raise OSError(f"file changed during open: {path}")
        yield stream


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


def atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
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
            os.replace(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass
            raise
        os.fsync(parent)
