"""Bounded local reads for discovery and diagnostics."""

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
