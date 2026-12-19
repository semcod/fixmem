"""RAM/swap observation and fixswap-compatible policy decisions (read-only)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

_VMSWAP = re.compile(r"^VmSwap:\s*(\d+)\s*kB\b", re.IGNORECASE | re.MULTILINE)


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
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def read_pressure(resource: str = "memory", kind: str = "full") -> float | None:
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
