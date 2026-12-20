"""Recognize SQLite recovery files before a connection can change them."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

APPLICATION_ID = 0x464D454D  # FMEM
_WAL_VERSION = 3007000


def regular_state(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"unsafe index file: {path}")
    return info


def _header(directory: int, name: str, length: int) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe SQLite state")
        return os.read(fd, length)
    finally:
        os.close(fd)


def _recognized(directory: int, name: str, shared: bool) -> bool:
    # https://sqlite.org/fileformat2.html#walformat and https://sqlite.org/walformat.html
    db = _header(directory, name, 100)
    if len(db) != 100 or not db.startswith(b"SQLite format 3\0") or db[18:20] != b"\x02\x02":
        return False
    page_size = int.from_bytes(db[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if page_size < 512 or page_size & (page_size - 1):
        return False
    wal = _header(directory, name + "-wal", 32 + 24 + 100)
    if wal:
        if (len(wal) < 32 or int.from_bytes(wal[:4], "big") not in (0x377F0682, 0x377F0683)
                or int.from_bytes(wal[4:8], "big") != _WAL_VERSION
                or int.from_bytes(wal[8:12], "big") != page_size):
            return False
    elif not shared:
        return False
    if int.from_bytes(db[68:72], "big") != APPLICATION_ID:
        # A first scan can die before page 1 reaches the main database.
        if (db[68:72] != bytes(4) or int.from_bytes(wal[32:36], "big") != 1
                or not wal[56:].startswith(b"SQLite format 3\0")
                or int.from_bytes(wal[56 + 68:56 + 72], "big") != APPLICATION_ID):
            return False
    if shared:
        shm = _header(directory, name + "-shm", 96)
        return len(shm) == 96 and any(
            int.from_bytes(shm[i:i + 4], sys.byteorder) == _WAL_VERSION and shm[i + 12] == 1
            for i in (0, 48)
        )
    return True


def _identity(info: os.stat_result | None) -> tuple | None:
    if info is not None:
        return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size
    return None


def _files(path: Path) -> tuple:
    return tuple(regular_state(Path(str(path) + suffix)) for suffix in ("-wal", "-shm", "-journal"))


def check_sidecars(path: Path, database: os.stat_result | None) -> bool:
    """Return whether a recognized WAL needs SQLite's normal recovery."""
    wal, shm, journal = _files(path)
    if not any((wal, shm, journal)):
        return False
    if (not database or not database.st_size or journal or not wal
            or (shm and (not shm.st_size or shm.st_size % 32768))):
        raise ValueError("orphaned or unrecognized index sidecar")
    before = tuple(map(_identity, (database, wal, shm, journal)))
    # Closing a descriptor in this process could release another SQLite
    # reader's POSIX locks. Only a live WAL or crash needs this short probe.
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        probe = subprocess.run(
            [sys.executable, "-ISB", __file__, str(parent), path.name, str(int(bool(shm)))],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            pass_fds=(parent,), env={}, timeout=5,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("index sidecar check timed out") from error
    finally:
        os.close(parent)
    after = tuple(map(_identity, (regular_state(path), *_files(path))))
    if probe.returncode != 0 or before != after:
        raise ValueError("unrecognized or changed index sidecar")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if _recognized(int(sys.argv[1]), sys.argv[2], sys.argv[3] == "1") else 1)
