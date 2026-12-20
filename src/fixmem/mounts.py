"""Mount identities for inventory records and free-space accounting."""

from __future__ import annotations

import os
import re
from pathlib import Path


def snapshot() -> dict[str, int]:
    """Linux mount namespace snapshot, including bind mounts on the same device."""
    result = {}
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
