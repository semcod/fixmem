"""Mount identities for inventory records and free-space accounting."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def snapshot() -> dict[str, int]:
    """Linux mount namespace snapshot, including bind mounts on the same device."""
    result = {}
    if sys.platform != "linux":
        return result
    try:
        with open("/proc/self/mountinfo", "rb") as stream:
            for line in stream:
                fields = line.split()
                path = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), fields[4])
                result[os.fsdecode(path)] = int(fields[0])
    except (OSError, ValueError, IndexError):
        return {}
    return result


def identity(path: Path, mounts: dict[str, int]) -> int | None:
    return next((mounts[str(folder)] for folder in (path, *path.parents) if str(folder) in mounts), None)


def descriptor_mount(fd: int) -> int | None:
    """Linux reports the actual mount of a pinned descriptor, including bind mounts."""
    if sys.platform != "linux":
        return None
    with open(f"/proc/self/fdinfo/{fd}", "rb") as stream:
        for line in stream:
            if line.startswith(b"mnt_id:"):
                return int(line.split()[1])
    raise ValueError("cannot identify the reproduction filesystem")


def require_mount(fd: int, expected: int | None) -> None:
    if expected is not None and descriptor_mount(fd) != expected:
        raise ValueError("reproduction cannot cross a mount boundary")
