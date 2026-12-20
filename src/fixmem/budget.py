"""Cooperative resource limits shared by inventory scans and report generation."""

from __future__ import annotations

import math
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path


class BudgetExceeded(Exception):
    """Report construction stopped at a checkpoint."""


_active: ContextVar[ScanBudget | None] = ContextVar("fixmem_report_budget", default=None)


def active_budget() -> ScanBudget | None:
    return _active.get()


@contextmanager
def report_limits(budget: ScanBudget | None):
    """Share one deadline through synchronous helpers, restoring the caller on exit."""
    token = _active.set(budget)
    try:
        if budget is not None:
            budget.check_report()
        yield
        if budget is not None:
            budget.check_report()
    finally:
        _active.reset(token)


def checkpoint() -> None:
    """Sample long live traversals, including entries filtered before reporting."""
    budget = _active.get()
    if budget is not None:
        budget.check_report(boundary=False)


def storage_bytes() -> int | None:
    """Linux process storage accounting, excluding cached reads and character I/O."""
    if sys.platform != "linux":
        return None
    try:
        counters = dict(line.split(": ", 1) for line in
                        Path("/proc/self/io").read_text(encoding="ascii").splitlines())
        return int(counters["read_bytes"]) + int(counters["write_bytes"])
    except (OSError, KeyError, ValueError):
        return None


class ScanBudget:
    def __init__(self, max_files: int | None = None, max_seconds: float | None = None,
                 max_memory_mb: float | None = None, max_cpu_seconds: float | None = None,
                 max_io_bytes: int | None = None):
        if max_files is not None and (not isinstance(max_files, int) or max_files < 0):
            raise ValueError("file budget must be a nonnegative entry count")
        for limit in (max_seconds, max_memory_mb, max_cpu_seconds):
            if limit is not None and (not math.isfinite(limit) or limit < 0):
                raise ValueError("time and memory budgets must be finite and nonnegative")
        if max_io_bytes is not None and (not isinstance(max_io_bytes, int) or max_io_bytes < 0):
            raise ValueError("I/O budget must be a nonnegative byte count")
        self.remaining = max_files
        self.parent: ScanBudget | None = None
        self.deadline = time.monotonic() + max_seconds if max_seconds is not None else None
        self.memory_mb = max_memory_mb
        self.cpu_start = time.process_time()
        self.cpu_limit = max_cpu_seconds
        self.helper_cpu = 0.0
        self.io_start = storage_bytes() if max_io_bytes is not None else None
        self.io_limit = max_io_bytes
        self.io_used = None
        self.reserve_wal = False
        self.interval = 128
        self.until_sample = 0

    def stop(self, *, boundary: bool = True, report: bool = False) -> str | None:
        if self.parent is not None:
            self.parent.check_report(boundary=boundary)
        if not report and self.remaining is not None and self.remaining <= 0:
            return "max-files"
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return "max-seconds"
        if self.cpu_limit is not None and time.process_time() - self.cpu_start + self.helper_cpu >= self.cpu_limit:
            return "max-cpu"
        if not boundary and self.until_sample > 0:
            self.until_sample -= 1
            return None
        if self.memory_mb is not None:
            from .observe import rss_bytes

            rss = rss_bytes()
            if rss <= 0:
                return "memory-unavailable"
            if rss >= self.memory_mb * 1024**2:
                return "max-memory"
        if self.io_limit is not None:
            current = storage_bytes()
            if self.io_start is None or current is None or current < self.io_start:
                return "io-unavailable"
            used = current - self.io_start
            delta = used - (self.io_used or 0)
            self.io_used = used
            # WAL pages can be written again on the final database checkpoint.
            threshold = self.io_limit // 2 if self.reserve_wal else self.io_limit
            if used >= threshold:
                return "max-io"
            # Sample more often as the remaining budget approaches a recent burst.
            if delta > 0:
                self.interval = max(1, min(128, self.interval * (threshold - used) // (2 * delta)))
            else:
                self.interval = min(128, self.interval * 2)
        self.until_sample = self.interval - 1
        return None

    def check_report(self, *, boundary: bool = True) -> None:
        reason = self.stop(boundary=boundary, report=True)
        if reason:
            raise BudgetExceeded(reason)

    def helper_memory_bytes(self) -> int | None:
        """Bound a sequential helper by the headroom at the time of launch."""
        if self.memory_mb is None:
            return None
        from .observe import rss_bytes

        used = rss_bytes()
        if used <= 0:
            raise BudgetExceeded("memory-unavailable")
        remaining = int(self.memory_mb * 1024**2) - used
        if remaining <= 0:
            raise BudgetExceeded("max-memory")
        return remaining

    def usage(self) -> dict:
        usage = {"cpuSeconds": round(time.process_time() - self.cpu_start + self.helper_cpu, 9)}
        if self.io_limit is not None:
            current = storage_bytes()
            usage["storageIoBytes"] = (current - self.io_start
                                       if current is not None and self.io_start is not None
                                       and current >= self.io_start else None)
        return usage
