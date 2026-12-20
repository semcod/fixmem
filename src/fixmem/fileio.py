"""Bounded local reads for discovery and diagnostics."""

from contextlib import contextmanager
import os
import secrets
import stat
from pathlib import Path


@contextmanager
def open_regular(path: Path, *, dir_fd=None):
    """Reject links, devices and changes between inspection and opening."""
    before = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise OSError(f"not a regular file: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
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
