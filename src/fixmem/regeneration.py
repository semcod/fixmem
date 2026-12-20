"""Content evidence and measured costs from operator-supplied repro reports."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from .fileio import regular_header

REPORT_LIMIT = 1024 * 1024


def fingerprint(path: Path, *, dir_fd: int | None = None) -> str:
    """Compare names, node types and bytes, excluding timestamps and ownership."""
    digest = hashlib.sha256()

    def visit(item: Path, parent: int | None, relative: Path) -> None:
        before = os.stat(item, dir_fd=parent, follow_symlinks=False)
        name = os.fsencode(relative)
        digest.update(len(name).to_bytes(8, "big") + name)
        if stat.S_ISDIR(before.st_mode):
            digest.update(b"D")
            fd = os.open(item, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                if not os.path.samestat(before, os.fstat(fd)):
                    raise ValueError("directory changed while reading")
                for child in sorted(os.listdir(fd)):
                    visit(Path(child), fd, relative / child)
            finally:
                os.close(fd)
        elif stat.S_ISREG(before.st_mode):
            digest.update(b"F" + before.st_size.to_bytes(8, "big"))
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            with os.fdopen(os.open(item, flags, dir_fd=parent), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
                    raise ValueError("file changed while reading")
                for block in iter(lambda: stream.read(128 * 1024), b""):
                    digest.update(block)
        else:
            raise ValueError("unsupported file type in reproduction target")
        after = os.stat(item, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
            raise ValueError("reproduction target changed while reading")

    visit(path, dir_fd, Path("."))
    return digest.hexdigest()


def read_report(path: Path) -> dict[str, Any]:
    raw = regular_header(path, REPORT_LIMIT + 1)
    if not raw or len(raw) > REPORT_LIMIT:
        raise ValueError(f"expected a nonempty regular repro report up to 1 MiB: {path}")
    try:
        report = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"invalid repro JSON: {path}") from error
    if not isinstance(report, dict) or report.get("schema") != "fixmem.reproduce/v1":
        raise ValueError(f"not a fixmem reproduction report: {path}")
    return report


def _sample(report: dict[str, Any]) -> tuple[str, str, str, float] | None:
    if not isinstance(report, dict):
        return None
    paths = report.get("removePaths")
    if not isinstance(paths, list) or len(paths) != 1 or not isinstance(paths[0], str):
        return None
    path = paths[0]
    root = report.get("root")
    elapsed = report.get("durationSeconds")
    digest = report.get("contentSha256")
    # Reject durations outside the range of a signed 64-bit nanosecond clock.
    if (report.get("schema") != "fixmem.reproduce/v1" or not isinstance(root, str)
            or report.get("passed") is not True or report.get("timedOut") is not False
            or report.get("exitCode") != 0 or report.get("error") is not None
            or report.get("contentVerified") is not True or not isinstance(digest, str)
            or report.get("removed") != [{"path": path, "removed": True}]
            or report.get("regenerated") != [{"path": path, "regenerated": True}]
            or type(elapsed) not in (int, float) or not 0 < elapsed <= (2**63 - 1) / 1e9):
        return None
    return root, path, digest, float(elapsed)


def apply_timings(candidates: list[dict[str, Any]], reports: Iterable[dict[str, Any]],
                  warnings: list[str]) -> None:
    """Update costs only after live cleanup checks have admitted each candidate."""
    samples: dict[tuple[str, str], list[tuple[str, float]]] = {}
    rejected = 0
    for report in reports:
        sample = _sample(report)
        if sample is None:
            rejected += 1
            continue
        root, path, digest, elapsed = sample
        samples.setdefault((root, path), []).append((digest, elapsed))
    for item in candidates:
        item["regenerationCostSource"] = "heuristic"
        timings = samples.pop((item["projectRoot"], item["path"]), [])
        if not timings:
            continue
        try:
            current = fingerprint(Path(item["absolutePath"]))
        except (OSError, ValueError, RecursionError):
            rejected += len(timings)
            continue
        verified = [seconds for digest, seconds in timings if digest == current]
        rejected += len(timings) - len(verified)
        if verified:
            item.update(regenerationCostSource="measured", regenerationSamples=len(verified),
                        regenerationCostSeconds=median(verified),
                        regenerationReason="Median command time for matching reproduced content")
    rejected += sum(map(len, samples.values()))
    if rejected:
        warnings.append(f"Ignored {rejected} unverified, stale or inapplicable repro report(s)")
