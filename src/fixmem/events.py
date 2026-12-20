"""Bounded in-process Linux filesystem notifications for local inventory refreshes."""

from __future__ import annotations

import ctypes
import os
import struct
import sys
from pathlib import Path

from .fileio import pinned_directory

_HEADER = struct.Struct("=iIII")
_OPERATIONS = {
    0x0002: "modify", 0x0004: "attribute", 0x0008: "close-write",
    0x0040: "moved-from", 0x0080: "moved-to", 0x0100: "create", 0x0200: "delete",
}
_DELETE_SELF = 0x0400
_MOVE_SELF = 0x0800
_UNMOUNT = 0x2000
_OVERFLOW = 0x4000
_IGNORED = 0x8000
_ONLYDIR = 0x01000000
_ISDIR = 0x40000000
_MASK = sum(_OPERATIONS) | _DELETE_SELF | _MOVE_SELF | _ONLYDIR


class Events:
    """One watch per directory. Lost notifications always invalidate the fast path."""

    def __init__(self, root: Path, skip: set[str]):
        self.root = root
        self.skip = skip
        self.paths: dict[int, str] = {}
        self.fd = -1
        self.reason: str | None = None
        self.path_bytes = 0
        if sys.platform != "linux":
            self.reason = "unsupported-platform"
            return
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            self._add = libc.inotify_add_watch
            self._add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
            self.fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        except (OSError, AttributeError):
            self.fd = -1
        if self.fd < 0:
            self.reason = "inotify-unavailable"

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
        self.paths.clear()

    def invalidate(self, reason: str) -> None:
        self.reason = reason
        self.close()

    def watch(self, relative: str) -> None:
        if self.fd < 0:
            return
        if Path(relative).is_absolute() or ".." in Path(relative).parts:
            self.invalidate("watch-failed")
            return
        path = self.root / relative
        self.path_bytes += len(os.fsencode(path))
        if len(self.paths) >= 32768 or self.path_bytes > 4 * 1024**2:
            self.invalidate("watch-limit")
            return
        # Follow only our own live descriptor. A final-component inotify
        # flag cannot protect the intermediate directories of a pathname.
        try:
            with pinned_directory(path) as directory:
                wd = self._add(self.fd, os.fsencode(f"/proc/self/fd/{directory}"), _MASK)
        except (ValueError, OSError):
            self.invalidate("watch-failed")
            return
        if wd < 0:
            self.invalidate("watch-failed")
        elif wd in self.paths and self.paths[wd] != relative:
            self.invalidate("ambiguous-watch")
        else:
            self.paths[wd] = relative

    def drain(self) -> list[dict]:
        """Coalesce bursts, retaining transient writes as evidence without claiming a PID."""
        changes: dict[str, int] = {}
        length = 0
        while self.fd >= 0:
            try:
                block = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            except OSError:
                self.invalidate("watch-read-error")
                break
            length += len(block)
            if not block or length > 4 * 1024**2:
                self.invalidate("event-limit")
                break
            offset = 0
            while offset < len(block):
                wd, mask, _, size = _HEADER.unpack_from(block, offset)
                offset += _HEADER.size
                name = os.fsdecode(block[offset:offset + size].partition(b"\0")[0])
                offset += size
                if mask & _OVERFLOW:
                    self.invalidate("queue-overflow")
                    break
                if wd not in self.paths or mask & (_IGNORED | _UNMOUNT | _DELETE_SELF | _MOVE_SELF):
                    self.invalidate("watch-lost")
                    break
                if mask & _ISDIR and name in self.skip:
                    continue
                parent = self.paths[wd]
                path = "/".join(part for part in (parent, name) if part)
                if path:
                    changes[path] = changes.get(path, 0) | mask
                if len(changes) > 4096:
                    self.invalidate("event-limit")
                    break
        if self.reason:
            return []
        return [
            {"path": path, "operations": [name for flag, name in _OPERATIONS.items() if mask & flag],
             "directory": bool(mask & _ISDIR)}
            for path, mask in sorted(changes.items())
        ]
