"""Cooperative monitoring for the single operator command in observe and repro."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .budget import BudgetExceeded, ScanBudget, active_budget, storage_bytes

_SAMPLE_SECONDS = 0.025
_MAX_TASKS = 512


def _tree_usage(pid: int, read_io: bool) -> tuple[float, int, int]:
    """Sample the unreaped child and descendants visible in Linux procfs."""
    work = [(pid, os.getpid())]
    visited = set()
    ticks = pages = disk = tasks = 0
    while work:
        current, expected_parent = work.pop()
        if current in visited:
            continue
        visited.add(current)
        folder = Path("/proc") / str(current)
        try:
            # The command name may contain spaces and closing parentheses.
            fields = (folder / "stat").read_bytes().rsplit(b") ", 1)[1].split()
            if int(fields[1]) != expected_parent:
                continue
            ticks += sum(map(int, fields[11:15]))  # Includes waited-for descendants.
            pages += int(fields[21])
            if read_io:
                values = dict(line.split(": ", 1) for line in (folder / "io").read_text().splitlines())
                disk += int(values["read_bytes"]) + int(values["write_bytes"])
            with os.scandir(folder / "task") as threads:
                for thread in threads:
                    tasks += 1
                    if tasks > _MAX_TASKS:
                        raise BudgetExceeded("command-task-limit")
                    try:
                        with (Path(thread.path) / "children").open("rb") as stream:
                            children = stream.read(8192).split()
                    except FileNotFoundError:
                        continue
                    if len(work) + len(children) > _MAX_TASKS:
                        raise BudgetExceeded("command-task-limit")
                    work.extend((int(child), current) for child in children)
        except (FileNotFoundError, ProcessLookupError):
            continue  # Exited during this sample.
    return ticks / os.sysconf("SC_CLK_TCK"), pages * os.sysconf("SC_PAGE_SIZE"), disk


class CommandBudget(ScanBudget):
    """Retain the last phase without persisting command text or secret arguments."""

    def __init__(self, *, seconds=None, memory_bytes=None, cpu_seconds=None, io_bytes=None):
        memory = memory_bytes / 1024**2 if memory_bytes is not None else None
        super().__init__(None, seconds, memory, cpu_seconds, io_bytes)
        self.account = any(value is not None for value in (memory, cpu_seconds, io_bytes))
        self.limited = self.account or seconds is not None
        self.phase = "preflight"
        self.started = False
        self.exit_code = None
        self.export = None
        self.worker_peak = self.worker_disk = 0
        self.worker_usage = {}
        self.next_sample = 0.0

    def progress(self):
        return {"commandStarted": self.started, "commandExitCode": self.exit_code,
                "retryAutomatically": False, **({"export": self.export} if self.export else {})}

    def usage(self):
        result = super().usage()
        result.update(self.worker_usage)
        if self.account and self.started:
            result["sampledWorkerPeakRssBytes"] = self.worker_peak
            if self.io_limit is not None:
                result["sampledWorkerStorageIoBytes"] = self.worker_disk
        return result

    def supervise(self, pid: int, delay: float | None) -> float | None:
        """Bound a blocking poll by the shared deadline and next child sample."""
        now = time.monotonic()
        if self.account and now >= self.next_sample:
            self.next_sample = now + _SAMPLE_SECONDS
            try:
                cpu, rss, disk = _tree_usage(pid, self.io_limit is not None)
            except (OSError, KeyError, ValueError, IndexError) as error:
                raise BudgetExceeded("command-accounting-unavailable") from error
            self.worker_peak = max(self.worker_peak, rss)
            self.worker_disk = max(self.worker_disk, disk)
            self.helper_cpu = max(self.helper_cpu, cpu)
            if self.memory_mb is not None and rss >= self.helper_memory_bytes():
                raise BudgetExceeded("max-memory")
            if self.io_limit is not None:
                current = storage_bytes()
                if current is None or self.io_start is None:
                    raise BudgetExceeded("io-unavailable")
                if current - self.io_start + disk >= self.io_limit:
                    raise BudgetExceeded("max-io")
        self.check_report(boundary=False)
        if self.account:
            delay = _SAMPLE_SECONDS if delay is None else min(delay, _SAMPLE_SECONDS)
        if self.deadline is not None:
            left = max(0.0, self.deadline - time.monotonic())
            delay = left if delay is None else min(delay, left)
        return delay


def phase(name: str, *, exit_code=None, export=None) -> None:
    budget = active_budget()
    if isinstance(budget, CommandBudget):
        budget.phase = name
        if exit_code is not None:
            budget.exit_code = exit_code
        if export is not None:
            budget.export = export
        budget.check_report()
        if budget.account and (sys.platform != "linux" or not Path("/proc/self/task").is_dir()):
            raise BudgetExceeded("command-accounting-unavailable")


def started() -> None:
    budget = active_budget()
    if isinstance(budget, CommandBudget):
        budget.started = True


def poll_delay(pid: int, delay: float | None) -> float | None:
    budget = active_budget()
    if isinstance(budget, CommandBudget) and budget.limited:
        return budget.supervise(pid, delay)
    return delay


def reap(process):
    """Get exit counters for this child only, including jobs shorter than one sample."""
    pid, status, usage = os.wait4(process.pid, os.WNOHANG)
    if not pid:
        return None
    process.returncode = os.waitstatus_to_exitcode(status)
    limits = active_budget()
    cpu = usage.ru_utime + usage.ru_stime
    if isinstance(limits, CommandBudget):
        limits.exit_code = process.returncode
        limits.helper_cpu = max(limits.helper_cpu, cpu)
        limits.worker_usage = {"workerCpuSeconds": round(cpu, 9), "workerInputBlocks": usage.ru_inblock,
                               "workerOutputBlocks": usage.ru_oublock}
    return usage


def wait(process, deadline: float | None) -> int:
    budget = active_budget()
    while True:
        left = None if deadline is None else max(0.0, deadline - time.monotonic())
        delay = poll_delay(process.pid, left)
        if isinstance(budget, CommandBudget) and budget.account:
            if reap(process) is not None:
                return process.returncode
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(process.args, 0)
            time.sleep(min(delay, 0.01))
            continue
        try:
            return process.wait(timeout=delay)
        except subprocess.TimeoutExpired:
            if deadline is not None and time.monotonic() >= deadline:
                raise


def observe_command(command, *, root: Path, timeout: float | None, stdout) -> int:
    """Only signal the group of an owned, unreaped child in a new session."""
    budget = active_budget()
    timed = timeout is not None or (isinstance(budget, CommandBudget) and budget.limited)
    group = timed and os.name == "posix"
    deadline = None if timeout is None else time.monotonic() + timeout
    process = subprocess.Popen(command, cwd=root, stdout=stdout, start_new_session=group)
    try:
        started()
        return wait(process, deadline)
    finally:
        if process.returncode is None:
            try:
                if group:
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            process.wait()
