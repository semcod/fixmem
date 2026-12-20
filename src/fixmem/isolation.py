"""Linux reproduction worker. Only the supervisor can export the private tmpfs."""

import math
import os
import selectors
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

OUTPUT_LIMIT = 4000
BWRAP = "/usr/bin/bwrap"

# Start with isolated system Python, before importing any project code. The
# control socket and mount descriptor must not reach the requested executable.
_BOOTSTRAP = """
import os, resource, socket, sys
with socket.socket(fileno=int(sys.argv[1])) as channel:
    fd = os.open(".", os.O_DIRECTORY)
    socket.send_fds(channel, [b"R"], [fd])
    os.close(fd)
    if channel.recv(1) != b"Y":
        sys.exit(125)
for kind, limit in ((resource.RLIMIT_AS, 512 << 20), (resource.RLIMIT_CPU, 30),
                    (resource.RLIMIT_FSIZE, 256 << 20), (resource.RLIMIT_CORE, 0),
                    (resource.RLIMIT_NOFILE, 256)):
    limit = min(limit, resource.getrlimit(kind)[1] if resource.getrlimit(kind)[1] >= 0 else limit)
    resource.setrlimit(kind, (limit, limit))
os.execvp(sys.argv[2], sys.argv[2:])
"""


def _run(process, channel, timeout):
    tails = [b"", b""]
    truncated = [False, False]
    started = time.monotonic()
    deadline = started + timeout
    channel.sendall(b"Y")
    expired = False
    with selectors.DefaultSelector() as streams:
        streams.register(process.stdout, selectors.EVENT_READ, 0)
        streams.register(process.stderr, selectors.EVENT_READ, 1)
        try:
            while streams.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(process.args, timeout)
                for key, _ in streams.select(remaining):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        streams.unregister(key.fileobj)
                        continue
                    i = key.data
                    data = tails[i] + chunk
                    truncated[i] |= len(data) > OUTPUT_LIMIT
                    tails[i] = data[-OUTPUT_LIMIT:]
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            expired = True
            code = 124
    return {
        "durationSeconds": round(time.monotonic() - started, 9),
        "exitCode": code, "timedOut": expired,
        "error": f"command timed out after {timeout}s" if expired else None,
        "stdout": tails[0].decode(errors="replace"), "stderr": tails[1].decode(errors="replace"),
        "stdoutTruncated": truncated[0], "stderrTruncated": truncated[1],
    }


@contextmanager
def worker(command, timeout):
    if sys.platform != "linux" or os.geteuid() == 0 or not os.access(BWRAP, os.X_OK):
        raise ValueError("repro requires non-root Linux with Bubblewrap and user namespaces")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("expected a finite positive repro timeout")
    executable = "/usr/bin/python3" if command[0] in (sys.executable, "python") else command[0]
    with _channels() as (host, child):
        fd = child.fileno()
        args = [
            BWRAP, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
            "--new-session", "--cap-drop", "ALL", "--ro-bind", "/usr", "/usr",
            "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
            "--symlink", "usr/bin", "/bin", "--proc", "/proc", "--dev", "/dev", "--remount-ro", "/dev",
            "--size", str(16 << 20), "--tmpfs", "/tmp",
            "--size", str(256 << 20), "--tmpfs", "/work", "--chdir", "/work",
            "--remount-ro", "/", "--clearenv", "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8",
            "--", "/usr/bin/python3", "-I", "-S", "-c", _BOOTSTRAP, str(fd),
            executable, *command[1:],
        ]
        with subprocess.Popen(args, pass_fds=(fd,), env={}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            child.close()
            descriptors = []
            try:
                host.settimeout(5)
                ready, descriptors, _, _ = socket.recv_fds(host, 1, 1)
                if ready != b"R" or len(descriptors) != 1:
                    raise ValueError("Bubblewrap setup failed, check user namespaces and system Python")
                yield descriptors[0], executable, lambda: _run(process, host, timeout)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                for received in descriptors:
                    os.close(received)


@contextmanager
def _channels():
    host, child = socket.socketpair()
    with host, child:
        yield host, child
