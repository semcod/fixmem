"""RAM/swap observation and fixswap-compatible policy decisions (read-only)."""

from __future__ import annotations

import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

_VMSWAP = re.compile(r"^VmSwap:\s*(\d+)\s*kB\b", re.IGNORECASE | re.MULTILINE)


def normalize_peak(value: int, system: str) -> int | None:
    """Convert the platform's getrusage high-water mark to bytes."""
    if value <= 0:
        return None
    if system == "darwin":
        return value
    if system.startswith(("linux", "freebsd")):
        return value * 1024
    return None


@lru_cache(maxsize=1)
def _working_set_query():
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        # PROCESS_MEMORY_COUNTERS starts with two DWORDs and eight SIZE_Ts.
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                    ("peak", ctypes.c_size_t), ("current", ctypes.c_size_t),
                    ("quota_and_pagefile", ctypes.c_size_t * 6)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    query = kernel.K32GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    query.restype = wintypes.BOOL

    def sample():
        counters = Counters(cb=ctypes.sizeof(Counters))
        if not query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return 0, 0
        return counters.current, counters.peak

    return sample


def _working_set() -> tuple[int, int]:
    try:
        return _working_set_query()()
    except (AttributeError, ImportError, OSError):
        return 0, 0


def peak_rss_bytes() -> int | None:
    """Prefer the Linux high-water mark since exec, independent of the launcher."""
    if sys.platform == "win32":
        return _working_set()[1] or None
    if sys.platform == "linux":
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
                if line.startswith("VmHWM:"):
                    return normalize_peak(int(line.split()[1]), sys.platform)
        except (OSError, ValueError, IndexError):
            pass
    try:
        import resource
        return normalize_peak(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, sys.platform)
    except (ImportError, OSError):
        return None


def resident_bytes() -> int:
    """Sample current RSS or use a conservative peak where only that is known."""
    if sys.platform == "win32":
        return _working_set()[0]
    if sys.platform == "linux":
        try:
            pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1])
            return pages * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError, IndexError):
            pass
    return peak_rss_bytes() or 0


def parse_proc_status_vmswap_bytes(text: str) -> int:
    match = _VMSWAP.search(text or "")
    if not match:
        return 0
    try:
        return max(0, int(match.group(1)) * 1024)
    except ValueError:
        return 0


def read_meminfo(path: Path = Path("/proc/meminfo")) -> dict[str, int]:
    values: dict[str, int] = {}
    if sys.platform != "linux" and path == Path("/proc/meminfo"):
        return values
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            key, sep, rest = line.partition(":")
            if not sep:
                continue
            fields = rest.split()
            if fields and fields[0].isdigit():
                values[key.strip()] = int(fields[0]) * 1024
    except OSError:
        pass
    return values


def read_swappiness(path: Path = Path("/proc/sys/vm/swappiness")) -> int | None:
    if sys.platform != "linux" and path == Path("/proc/sys/vm/swappiness"):
        return None
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def read_swap_sources(path: Path = Path("/proc/swaps")) -> dict[str, int] | None:
    """Aggregate /proc/swaps into zRAM vs non-zRAM bytes (read-only, no device paths exported)."""
    if sys.platform != "linux" and path == Path("/proc/swaps"):
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    zram_total = zram_used = non_zram_total = non_zram_used = 0
    for line in lines[1:]:
        fields = line.split()
        if len(fields) < 4:
            continue
        try:
            size_bytes = int(fields[2]) * 1024
            used_bytes = int(fields[3]) * 1024
        except ValueError:
            continue
        if re.fullmatch(r"/dev/zram[0-9]+", fields[0]):
            zram_total += size_bytes
            zram_used += used_bytes
        else:
            non_zram_total += size_bytes
            non_zram_used += used_bytes
    return {
        "zramTotalBytes": zram_total,
        "zramUsedBytes": zram_used,
        "nonZramTotalBytes": non_zram_total,
        "nonZramUsedBytes": non_zram_used,
    }


def read_pressure(resource: str = "memory", kind: str = "full") -> float | None:
    if sys.platform != "linux":
        return None
    try:
        for line in Path("/proc/pressure").joinpath(resource).read_text().splitlines():
            if line.startswith(kind + " "):
                for field in line.split()[1:]:
                    if field.startswith("avg10="):
                        return float(field.split("=", 1)[1])
    except (OSError, ValueError):
        return None
    return None


def capture_memory_snapshot() -> dict[str, Any]:
    info = read_meminfo()
    total = info.get("MemTotal", 0)
    available = info.get("MemAvailable", 0)
    swap_total = info.get("SwapTotal", 0)
    swap_free = info.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)
    return {
        "ram_total_bytes": total,
        "ram_available_bytes": available,
        "ram_used_bytes": max(0, total - available),
        "ram_percent": round(100.0 * (total - available) / total, 1) if total else 0.0,
        "swap_total_bytes": swap_total,
        "swap_used_bytes": swap_used,
        "swap_percent": round(100.0 * swap_used / swap_total, 1) if swap_total else 0.0,
        "memory_pressure_full_avg10": read_pressure("memory", "full"),
        "swappiness": read_swappiness(),
    }


def fixswap_policy(snapshot: dict[str, Any], reserve: float = 20.0, current: int = 10,
                   low: int = 1, high: int = 60, hysteresis: float = 5.0) -> dict[str, Any]:
    total = int(snapshot.get("ram_total_bytes") or 0)
    available = int(snapshot.get("ram_available_bytes") or 0)
    percent = 100.0 * available / total if total else 0.0
    if percent < reserve:
        target = high
    elif percent >= reserve + hysteresis:
        target = low
    else:
        target = current
    return {
        "available_percent": round(percent, 2),
        "current": current,
        "target": target,
        "apply_authorized": False,
        "note": "fixswap owns swappiness writes; fixmem reports the compatible preference only",
    }


def _read_int(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return 0


def scan_process_memory(limit: int = 25) -> list[dict[str, Any]]:
    rows = []
    if sys.platform != "linux":
        return rows
    proc = Path("/proc")
    for entry in proc.glob("[0-9]*"):
        pid = entry.name
        try:
            status = (entry / "status").read_text(encoding="utf-8", errors="replace")
            name = ""
            for line in status.splitlines():
                if line.startswith("Name:"):
                    name = line.split(":", 1)[1].strip()
                    break
            rss = 0
            for line in status.splitlines():
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) * 1024
                    break
            swap = parse_proc_status_vmswap_bytes(status)
            if rss or swap:
                rows.append({"pid": int(pid), "name": name, "rss_bytes": rss, "vmswap_bytes": swap,
                             "total_memory_bytes": rss + swap})
        except (OSError, ValueError):
            continue
    rows.sort(key=lambda row: (-row["total_memory_bytes"], row["pid"]))
    return rows[:max(1, limit)]


def memory_status(limit: int = 10) -> dict[str, Any]:
    snapshot = capture_memory_snapshot()
    current = snapshot.get("swappiness")
    policy = fixswap_policy(snapshot, current=current if isinstance(current, int) else 10)
    return {
        "schema": "fixmem.memory-status/v1",
        "snapshot": snapshot,
        "policy": policy,
        "top_processes": scan_process_memory(limit),
        "read_only": True,
    }
