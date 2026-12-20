"""Bounded local reads for discovery and diagnostics."""

from contextlib import contextmanager
import os
import stat
from pathlib import Path


def regular_header(path: Path, size: int) -> bytes:
    """Read only regular files, including when a link or FIFO replaces a file."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return b""
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            return os.read(fd, size) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
        finally:
            os.close(fd)
    except OSError:
        return b""


@contextmanager
def pinned_directory(path, parent=None, *, create=False):
    """Pin each component, without resolving links."""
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
