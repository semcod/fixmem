"""Opt-in attribution for writes by a single operator-supplied command on Linux."""

from __future__ import annotations

import os
import re
import selectors
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import command_budget, safety

MAX_RECORDS = 2048
MAX_PATH_BYTES = 256 << 10
MAX_LINE = 64 << 10
OPERATIONS = "write,pwrite64,writev,pwritev,pwritev2"
# -xx encodes every filename byte, including delimiters and embedded newlines.
# -s 0 omits write buffers. Only a positive kernel result counts as a write.
_RESULT = re.compile(rb"^\s*(\d+)\s+(\w+)\(\d+<((?:\\x[0-9a-f]{2})+)>,.*\)\s+=\s+(\d+)\s*$")


class WriterTrace:
    def __init__(self, root: Path):
        self.root = root
        self.records: dict[tuple[str, int], int] = {}
        self.path_bytes = 0
        self.reason: str | None = None

    def _line(self, line: bytes) -> None:
        if self.reason:
            return
        match = _RESULT.fullmatch(line)
        if not match:
            # Sockets and pipes have no absolute filename. Unrecognized or
            # split trace lines cannot be used to assert full attribution.
            if b"<\\x2f" in line or b"unfinished" in line or b"resumed>" in line:
                self.reason = "trace-format"
            return
        raw = bytes.fromhex(match[3].replace(b"\\x", b"").decode("ascii"))
        if not raw.startswith(b"/") or not int(match[4]):
            return
        path = Path(os.fsdecode(raw))
        if not path.is_relative_to(self.root):
            return
        relative = path.relative_to(self.root).as_posix()
        if relative == "." or ".." in path.parts or safety.is_protected_path(relative):
            return
        key = relative, int(match[1])
        if key not in self.records:
            self.path_bytes += len(raw)
            if len(self.records) >= MAX_RECORDS or self.path_bytes > MAX_PATH_BYTES:
                self.reason = "trace-limit"
                return
        self.records[key] = self.records.get(key, 0) + int(match[4])

    def _drain(self, reader: int, deadline: float | None, pid: int) -> None:
        pending = b""
        with selectors.DefaultSelector() as selector:
            selector.register(reader, selectors.EVENT_READ)
            while True:
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    raise subprocess.TimeoutExpired("trace", 0)
                if not selector.select(command_budget.poll_delay(pid, left)):
                    continue
                data = os.read(reader, MAX_LINE)
                if not data:
                    if pending:
                        self.reason = self.reason or "trace-format"
                    return
                if self.reason:
                    continue  # Keep draining the pipe without retaining additional records.
                *lines, pending = (pending + data).split(b"\n")
                if len(pending) > MAX_LINE:
                    self.reason = "trace-limit"
                    continue
                for line in lines:
                    self._line(line)

    def run(self, command, *, timeout: float | None, stdout) -> int:
        executable = shutil.which("strace", path=os.defpath) if sys.platform == "linux" else None
        if not executable:
            self.reason = "trace-unavailable"
            raise OSError("writer attribution requires Linux strace, command not started")
        deadline = None if timeout is None else time.monotonic() + timeout
        reader, writer = os.pipe()
        try:
            # Output goes to a private pipe, never the child's stderr or a trace file.
            argv = [executable, "--kill-on-exit", "-f", "-qq", "-s", "0", "-xx", "-y", "-z",
                    "-e", "trace=" + OPERATIONS, "-o", f"/proc/self/fd/{writer}", "--", *command]
            try:
                process = subprocess.Popen(argv, cwd=self.root, pass_fds=(writer,), stdout=stdout)
            finally:
                os.close(writer)
            try:
                command_budget.started()
                self._drain(reader, deadline, process.pid)
                status = command_budget.wait(process, deadline)
                if status:
                    self.reason = self.reason or "trace-or-command-failed"
                return status
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        except subprocess.TimeoutExpired:
            self.reason = "trace-timeout"
            raise
        except OSError:
            self.reason = "trace-unavailable"
            raise
        finally:
            os.close(reader)

    def report(self, events):
        writers: dict[str, list[int]] = {}
        writes = []
        for (path, pid), size in sorted(self.records.items()):
            writers.setdefault(path, []).append(pid)
            writes.append({"path": path, "pid": pid, "writtenBytes": size})
        for event in events:
            if event["path"] in writers:
                event["writerPids"] = writers[event["path"]]
        return {"backend": "strace", "operations": OPERATIONS.split(","), "scope": "command-tree",
                "complete": not self.reason, "stoppedReason": self.reason, "writes": writes}
