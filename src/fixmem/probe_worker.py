"""Run explicit, trusted sibling queries with no host writes or network namespace access."""

from __future__ import annotations

import json
import math
import os
import selectors
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from .isolation import BWRAP

PRLIMIT = "/usr/bin/prlimit"
MAX_OUTPUT = 256 << 10


class ProbeError(Exception):
    """Only these fixed status codes leave the adapter boundary."""


def _memfd():
    if hasattr(os, "memfd_create"):
        return os.memfd_create("fixmem-input", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    # Manylinux CPython built against older headers can run on a newer libc.
    # Use its public wrapper with the Linux UAPI flags in linux/memfd.h.
    import ctypes

    create = getattr(ctypes.CDLL(None), "memfd_create", None)
    if create is None:
        raise ProbeError("unsupported-backend")
    create.argtypes = (ctypes.c_char_p, ctypes.c_uint)
    create.restype = ctypes.c_int
    fd = create(b"fixmem-input", 0x0001 | 0x0002)
    if fd < 0:
        raise ProbeError("unsupported-backend")
    return fd


@contextmanager
def document(data):
    """Share a sealed snapshot. Never reopen an operator's policy by name in a child."""
    if sys.platform != "linux":
        raise ProbeError("unsupported-backend")
    import fcntl

    content = json.dumps(data, allow_nan=False).encode()
    if len(content) > 1 << 20:
        raise ProbeError("invalid-policy")
    with os.fdopen(_memfd(), "wb") as file:
        file.write(content)
        file.seek(0)
        fd = file.fileno()
        # linux/fcntl.h F_ADD_SEALS, F_SEAL_WRITE | GROW | SHRINK | SEAL.
        fcntl.fcntl(fd, getattr(fcntl, "F_ADD_SEALS", 1024 + 9), 0x000F)
        yield fd


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise ProbeError("timeout")
    return seconds


class Worker:
    """One budget covers both version negotiation and the capability call."""

    def __init__(self, path: str, timeout: float):
        if (sys.platform != "linux" or os.geteuid() == 0 or not os.access(BWRAP, os.X_OK)
                or not os.access(PRLIMIT, os.X_OK)):
            raise ProbeError("unsupported-backend")
        self.deadline = time.monotonic() + timeout
        self.executable = Path(path).resolve(strict=True)

    def call(self, *args: str, fds=(), root: Path | None = None) -> bytes:
        seconds = _remaining(self.deadline)
        # Installed interpreters and editable packages may live outside /usr.
        # Only trusted local programs are supported. Hide host runtime sockets
        # and replace the temporary directory and HOME with bounded private space.
        argv = [
            BWRAP, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
            "--new-session", "--cap-drop", "ALL", "--ro-bind", "/", "/", "--proc", "/proc",
            "--remount-ro", "/proc", "--dev", "/dev", "--remount-ro", "/dev",
            "--size", str(16 << 20), "--tmpfs", "/run", "--size", str(16 << 20), "--tmpfs", "/tmp",
        ]
        for item in (self.executable, root):
            if item and (item.is_relative_to("/tmp") or item.is_relative_to("/run")):
                argv += ["--ro-bind", str(item), str(item)]
        argv += [
            "--chdir", "/", "--clearenv", "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8",
            "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "PYTHONNOUSERSITE", "1",
            "--setenv", "PYTHONSAFEPATH", "1", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--setenv", "FIXOS_NATIVE", "off", "--", PRLIMIT, "--as=536870912",
            "--fsize=16777216", "--nofile=256", "--core=0", f"--cpu={math.ceil(seconds) + 1}",
            "--", str(self.executable), *args,
        ]
        with subprocess.Popen(argv, pass_fds=fds, env={}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            try:
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while True:
                        if not selector.select(_remaining(self.deadline)):
                            raise ProbeError("timeout")
                        block = os.read(child.stdout.fileno(), min(65536, MAX_OUTPUT + 1 - len(output)))
                        if not block:
                            break
                        output.extend(block)
                        if len(output) > MAX_OUTPUT:
                            raise ProbeError("output-limit")
                if child.wait(timeout=_remaining(self.deadline)):
                    raise ProbeError("failed")
                return bytes(output)
            except subprocess.TimeoutExpired as error:
                raise ProbeError("timeout") from error
            finally:
                if child.poll() is None:
                    child.kill()
