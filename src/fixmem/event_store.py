"""Bounded local append and read transactions for the optional fixmem stream."""

from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path

from .fileio import checked_path, pinned_directory

MAX_LINE = 2048
MAX_EVENTS = 4096


def _private(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("expected a private, unlinked regular event file")


def _open(directory: int, name: str, write: bool):
    flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDWR | os.O_APPEND if write else os.O_RDONLY)
    try:
        prior = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        if not write:
            raise
        return os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    _private(prior)
    fd = os.open(name, flags, dir_fd=directory)
    if not os.path.samestat(prior, os.fstat(fd)):
        os.close(fd)
        raise ValueError("event file changed during open")
    return fd


class Stream:
    def __init__(self, path, file):
        self.path = path
        self.file = file
        self.info = os.fstat(file.fileno())
        self._check()

    def _check(self):
        actual = os.fstat(self.file.fileno())
        _private(actual)
        if (checked_path(self.path) != self.path or not os.path.samestat(actual, self.path.lstat())
                or actual.st_ctime_ns != self.info.st_ctime_ns or actual.st_size != self.info.st_size):
            raise ValueError("event file changed during use")

    def lines(self):
        if self.info.st_size > MAX_EVENTS * MAX_LINE:
            raise ValueError("event log exceeds its byte limit")
        for number in range(MAX_EVENTS + 1):
            line = self.file.readline(MAX_LINE + 1)
            if not line:
                break
            if number >= MAX_EVENTS or len(line) > MAX_LINE or not line.endswith(b"\n"):
                raise ValueError("truncated or oversized event stream")
            yield line
        self._check()

    def append(self, line: bytes):
        self._check()
        if len(line) > MAX_LINE or not line.endswith(b"\n"):
            raise ValueError("invalid event record size")
        if self.file.write(line) != len(line):
            raise OSError("incomplete event write")
        self.file.flush()
        os.fsync(self.file.fileno())
        updated = os.fstat(self.file.fileno())
        if updated.st_size != self.info.st_size + len(line):
            raise ValueError("concurrent event write")
        self.info = updated
        self._check()


@contextmanager
def locked(path: Path, *, project: Path | None = None):
    """Queries never create a file. Writers must name an external private stream."""
    try:
        import fcntl
    except ImportError as error:
        raise ValueError("event streams require advisory file locks") from error
    path = path.absolute()
    if path.name != "fixmem.jsonl" or ".." in path.parts:
        raise ValueError("expected a canonical path to fixmem.jsonl")
    write = project is not None
    if write and path.is_relative_to(checked_path(project)):
        raise ValueError("store the event log outside the operation root")
    with pinned_directory(path.parent) as directory:
        if write and os.fstat(directory).st_mode & 0o022:
            raise ValueError("event directory must not allow group or other writes")
        fd = _open(directory, path.name, write)
        with os.fdopen(fd, "r+b" if write else "rb") as file:
            try:
                fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("event stream busy") from error
            stream = Stream(path, file)
            if write:
                os.fsync(directory)
            yield stream
