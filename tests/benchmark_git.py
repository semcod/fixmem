"""Opt-in Git metadata benchmark, with no working file per index entry."""

from __future__ import annotations

import argparse
import io
import json
import resource
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit_project, cli, safety


def prepare(root: Path, count: int) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    obj = subprocess.check_output(["git", "hash-object", "-w", "--stdin"], cwd=root, input=b"tracked").strip()
    (root / ".pytest_cache").mkdir()
    with tempfile.TemporaryFile(dir=root) as stream:
        prefix = b"100644 " + obj + b"\t.pytest_cache/"
        for number in range(count):
            stream.write(prefix + b"%012d\0" % number)
        stream.seek(0)
        subprocess.run(["git", "update-index", "-z", "--index-info"], stdin=stream, cwd=root, check=True)


def measure(root: Path, count: int) -> None:
    if sys.platform.startswith("linux") and count >= 300_000:
        with redirect_stdout(io.StringIO()) as output:
            status = cli.main(["audit", str(root), "--incremental", "--memory-budget", "64MiB", "--json"])
        first = json.loads(output.getvalue())
        if status != 1 or first.get("phase") != "report" or "discovered" in first:
            raise ValueError(f"expected a controlled stop for the large index, status {status}")
        git_peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
        parent_peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        with redirect_stdout(io.StringIO()) as output:
            status = cli.main(["audit", str(root), "--resume", "--memory-budget", "512MiB", "--json"])
        second = json.loads(output.getvalue())
        if (status or not second["inventory"]["resumedReport"]
                or first["inventory"]["generation"] != second["inventory"]["generation"]
                or second["discovered"][0]["gitStatus"] != "tracked"):
            raise ValueError("the capped Git report did not resume safely")
        print(json.dumps({"indexEntries": count, "indexBytes": (root / ".git/index").stat().st_size,
                          "budgetMiB": 64, "phase": first["phase"], "stoppedReason": first["stoppedReason"],
                          "peakFixmemBytes": parent_peak, "peakGitChildBytes": git_peak,
                          "resumedAtMiB": 512, "generation": second["inventory"]["generation"]}))
    started = time.monotonic()
    report = audit_project(root)
    audited = time.monotonic()
    candidate, = report["discovered"]
    if candidate["gitStatus"] != "tracked" or candidate["safeToWrite"]:
        raise ValueError("the tracked directory was not protected")
    snapshot = safety.GitIndex()
    cache = root / ".pytest_cache"
    first, last = cache / f"{0:012d}", cache / f"{count - 1:012d}"
    if not all(snapshot.tracks(item) for item in (first, last, cache)) or snapshot.tracks(cache / f"{count:012d}"):
        raise ValueError("unexpected tracking result")
    finished = time.monotonic()
    scale = 1 if sys.platform == "darwin" else 1024
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale
    print(json.dumps({"indexEntries": count, "auditSeconds": round(audited - started, 6),
                      "snapshotAndQueriesSeconds": round(finished - audited, 6),
                      "peakFixmemBytes": peak,
                      "peakGitChildBytes": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale,
                      "gitStatus": candidate["gitStatus"], "safeToWrite": candidate["safeToWrite"]}))
    if peak > 64 * 1024**2:
        raise SystemExit("fixmem exceeded 64 MiB")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--count", type=int, default=1_000_000)
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")
    with tempfile.TemporaryDirectory(dir=args.directory) as temporary:
        root = Path(temporary).resolve()
        prepare(root, args.count)
        # Keep setup and git update-index out of the parent and child RSS samples.
        subprocess.run([sys.executable, "-c",
                        "from benchmark_git import measure, Path, sys; measure(Path(sys.argv[1]), int(sys.argv[2]))",
                        str(root), str(args.count)], cwd=Path(__file__).resolve().parent, check=True)


if __name__ == "__main__":
    main()
