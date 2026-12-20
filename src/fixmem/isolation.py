"""Linux reproduction worker. Only the supervisor can export the private tmpfs."""

import math
import os
import secrets
import selectors
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import command_budget

OUTPUT_LIMIT = 4000
BWRAP = "/usr/bin/bwrap"
SYSTEMD_RUN = "/usr/bin/systemd-run"
GROUP_MEMORY = 512 << 20
GROUP_TASKS = 64


def _scope(args):
    """Request a new transient user scope only for this worker."""
    if not os.access(SYSTEMD_RUN, os.X_OK):
        raise ValueError("cgroup isolation requires systemd-run and a user manager")
    unit = "fixmem-repro-" + secrets.token_hex(12) + ".scope"
    command = [
        SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", "--no-ask-password",
        "--expand-environment=no", "--unit=" + unit, "--description=fixmem isolated reproduction",
        "-p", f"MemoryMax={GROUP_MEMORY}", "-p", "MemorySwapMax=0",
        "-p", f"TasksMax={GROUP_TASKS}", "-p", "CPUQuota=100%", "--", *args,
    ]
    return unit, command, {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}


def _limits(folder):
    memory = int((folder / "memory.max").read_text())
    swap = int((folder / "memory.swap.max").read_text())
    tasks = int((folder / "pids.max").read_text())
    quota, period = map(int, (folder / "cpu.max").read_text().split())
    if not (0 < memory <= GROUP_MEMORY and swap == 0 and 0 < tasks <= GROUP_TASKS
            and 0 < quota <= period):
        raise ValueError("insufficient cgroup resource limits")
    return {"memoryMaxBytes": memory, "swapMaxBytes": swap, "tasksMax": tasks,
            "cpuQuotaMicros": quota, "cpuPeriodMicros": period}


def _verified_scope(pid, unit):
    """Check the worker's actual cgroup v2 controls before sending the start byte."""
    membership = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
    paths = [Path(row[3:]) for row in membership if row.startswith("0::")]
    if (len(paths) != 1 or not paths[0].is_absolute() or ".." in paths[0].parts
            or paths[0].name != unit):
        raise ValueError("worker did not join the requested cgroup")
    folder = Path("/sys/fs/cgroup").joinpath(*paths[0].parts[1:])
    try:
        return folder, _limits(folder)
    except (OSError, ValueError) as error:
        raise ValueError("worker cgroup limits could not be verified") from error


def _require_empty(folder):
    deadline = time.monotonic() + 2
    while True:
        try:
            events = (folder / "cgroup.events").read_text().splitlines()
        except FileNotFoundError:
            return  # systemd already collected the empty scope
        if "populated 0" in events:
            return
        if time.monotonic() >= deadline:
            raise ValueError("reproduction cgroup is still populated after worker exit")
        time.sleep(0.01)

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


def _wait_worker(process, deadline, timeout):
    """Reap this worker only. Concurrent children must not change its resource counts."""
    while True:
        command_budget.poll_delay(process.pid, 0)
        usage = command_budget.reap(process)
        if usage is not None:
            return process.returncode, {
                "scope": "isolation-worker", "cpuSeconds": usage.ru_utime + usage.ru_stime,
                "inputBlocks": usage.ru_inblock, "outputBlocks": usage.ru_oublock,
            }
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(process.args, timeout)
        time.sleep(min(left, 0.001))


def _run(process, channel, timeout):
    tails = [b"", b""]
    truncated = [False, False]
    started = time.monotonic()
    deadline = started + timeout
    command_budget.poll_delay(process.pid, 0)
    channel.sendall(b"Y")
    command_budget.started()
    expired = False
    usage = None
    with selectors.DefaultSelector() as streams:
        streams.register(process.stdout, selectors.EVENT_READ, 0)
        streams.register(process.stderr, selectors.EVENT_READ, 1)
        try:
            while streams.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(process.args, timeout)
                for key, _ in streams.select(command_budget.poll_delay(process.pid, remaining)):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        streams.unregister(key.fileobj)
                        continue
                    i = key.data
                    data = tails[i] + chunk
                    truncated[i] |= len(data) > OUTPUT_LIMIT
                    tails[i] = data[-OUTPUT_LIMIT:]
            code, usage = _wait_worker(process, deadline, timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            expired = True
            code = 124
    return {
        "durationSeconds": round(time.monotonic() - started, 9),
        "workerUsage": usage,
        "exitCode": code, "timedOut": expired,
        "error": f"command timed out after {timeout}s" if expired else None,
        "stdout": tails[0].decode(errors="replace"), "stderr": tails[1].decode(errors="replace"),
        "stdoutTruncated": truncated[0], "stderrTruncated": truncated[1],
    }


@contextmanager
def worker(command, timeout, *, require_cgroup=False):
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
        unit, env = None, {}
        if require_cgroup:
            unit, args, env = _scope(args)
        with subprocess.Popen(args, pass_fds=(fd,), env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            child.close()
            descriptors = []
            try:
                setup_deadline = time.monotonic() + 5
                while True:
                    left = setup_deadline - time.monotonic()
                    if left <= 0:
                        raise TimeoutError("isolation setup timed out")
                    host.settimeout(max(0.001, command_budget.poll_delay(process.pid, left)))
                    try:
                        ready, descriptors, _, _ = socket.recv_fds(host, 1, 1)
                        break
                    except TimeoutError:
                        continue
                if ready != b"R" or len(descriptors) != 1:
                    if unit:
                        raise ValueError("cgroup or Bubblewrap setup failed, check the systemd user manager")
                    raise ValueError("Bubblewrap setup failed, check user namespaces and system Python")
                folder, limits = _verified_scope(process.pid, unit) if unit else (None, None)

                def run():
                    if unit and _verified_scope(process.pid, unit) != (folder, limits):
                        raise ValueError("worker cgroup changed during project copy")
                    result = _run(process, host, timeout)
                    if folder:
                        _require_empty(folder)
                    result["workerCgroup"] = {**limits, "emptyAfterExit": True} if limits else None
                    return result

                yield descriptors[0], executable, run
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
