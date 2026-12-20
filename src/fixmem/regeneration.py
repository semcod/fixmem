"""Content evidence and measured costs from operator-supplied repro reports."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from . import inputs, mounts
from .budget import active_budget
from .fileio import json_bytes, open_regular, pinned_directory

REPORT_LIMIT = 1024 * 1024
MAX_REPORTS = 16


@dataclass
class DigestBudget:
    """One allowance across all requested outputs in a verification pass."""

    bytes_left: int = 128 << 20
    entries_left: int = 100_000


def fingerprint(path: Path, *, dir_fd: int | None = None, max_bytes: int = 128 << 20,
                max_entries: int = 100_000, check_budget=None, budget: DigestBudget | None = None,
                mount: int | None = None) -> str:
    """Compare names, node types, executable status and bytes, excluding timestamps and ownership."""
    digest = hashlib.sha256()
    if budget is None:
        budget = DigestBudget(max_bytes, max_entries)
    if check_budget is None and (limits := active_budget()) is not None:
        check_budget = limits.check_report

    def visit(item: Path, parent: int | None, relative: Path) -> None:
        if check_budget is not None:
            check_budget(boundary=False)
        budget.entries_left -= 1
        if budget.entries_left < 0:
            raise ValueError("fingerprint entry limit exceeded")
        before = os.stat(item, dir_fd=parent, follow_symlinks=False)
        name = os.fsencode(relative)
        digest.update(len(name).to_bytes(8, "big") + name)
        if stat.S_ISDIR(before.st_mode):
            digest.update(b"D")
            fd = os.open(item, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                mounts.require_mount(fd, mount)
                if not os.path.samestat(before, os.fstat(fd)):
                    raise ValueError("directory changed while reading")
                names = []
                with os.scandir(fd) as entries:
                    for entry in entries:
                        if check_budget is not None:
                            check_budget(boundary=False)
                        if len(names) >= budget.entries_left:
                            raise ValueError("fingerprint entry limit exceeded")
                        names.append(entry.name)
                for child in sorted(names):
                    visit(Path(child), fd, relative / child)
            finally:
                os.close(fd)
        elif stat.S_ISREG(before.st_mode):
            if before.st_nlink != 1:
                raise ValueError("hard-linked files cannot prove reproduction")
            if before.st_size > budget.bytes_left:
                raise ValueError("fingerprint byte limit exceeded")
            # Keep the existing tag for ordinary files. The worker preserves
            # whether a file is executable, without copying privileged modes.
            tag = b"X" if before.st_mode & 0o111 else b"F"
            digest.update(tag + before.st_size.to_bytes(8, "big"))
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            with os.fdopen(os.open(item, flags, dir_fd=parent), "rb") as stream:
                mounts.require_mount(stream.fileno(), mount)
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
                    raise ValueError("file changed while reading")
                for block in iter(lambda: stream.read(128 * 1024), b""):
                    if check_budget is not None:
                        check_budget(boundary=False)
                    budget.bytes_left -= len(block)
                    if budget.bytes_left < 0:
                        raise ValueError("fingerprint byte limit exceeded")
                    digest.update(block)
        else:
            raise ValueError("unsupported file type in reproduction target")
        after = os.stat(item, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
            raise ValueError("reproduction target changed while reading")

    visit(path, dir_fd, Path("."))
    return digest.hexdigest()


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key {key!r}")
        value[key] = item
    return value


def read_json_report(path: Path, *, limit: int = REPORT_LIMIT) -> dict[str, Any]:
    path = Path(path).absolute()
    try:
        with pinned_directory(path.parent) as parent, open_regular(Path(path.name), dir_fd=parent) as stream:
            raw = json_bytes(stream, limit=limit)
    except (OSError, ValueError) as error:
        raise ValueError(f"expected a nonempty regular report up to {limit // (1 << 20)} MiB: {path}") from error
    if not raw:
        raise ValueError(f"expected a nonempty regular report up to {limit // (1 << 20)} MiB: {path}")
    try:
        report = json.loads(raw, object_pairs_hook=_object)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"invalid report JSON: {path}") from error
    if not isinstance(report, dict):
        raise ValueError(f"expected a JSON object: {path}")
    return report


def read_report(path: Path) -> dict[str, Any]:
    report = read_json_report(path)
    if report.get("schema") != "fixmem.reproduce/v1":
        raise ValueError(f"not a fixmem reproduction report: {path}")
    return report


def _digest_string(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def verified_outputs(report: dict[str, Any]) -> tuple[str, dict[str, str], float] | None:
    """Parse one complete run. The caller must still check live inputs and outputs."""
    if not isinstance(report, dict):
        return None
    paths = report.get("removePaths")
    if (not isinstance(paths, list) or not 1 <= len(paths) <= 1024
            or not all(isinstance(path, str) and 1 <= len(path) <= 512 for path in paths)):
        return None
    targets = {Path(path) for path in paths}
    if len(targets) != len(paths):
        return None
    for raw in paths:
        path = Path(raw)
        if (not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != raw
                or "\x00" in raw or any(parent in targets for parent in path.parents)):
            return None
    root = report.get("root")
    elapsed = report.get("durationSeconds")
    # Reject durations outside the range of a signed 64-bit nanosecond clock.
    if (report.get("schema") != "fixmem.reproduce/v1" or not isinstance(root, str)
            or report.get("passed") is not True or report.get("timedOut") is not False
            or type(report.get("exitCode")) is not int or report["exitCode"] != 0
            or report.get("error") is not None or report.get("isolation") != "bubblewrap"
            or report.get("allRegenerated") is not True or report.get("projectReadOnly") is not True
            or report.get("inputsUnchanged") is not True or report.get("originalsUnchanged") is not True
            or report.get("contentVerified") is not True
            or type(elapsed) not in (int, float) or not 0 < elapsed <= (2**63 - 1) / 1e9):
        return None
    for field in ("removed", "regenerated"):
        rows = report.get(field)
        if (rows != [{"path": path, field: True} for path in paths]
                or any(row[field] is not True for row in rows)):
            return None
    digest = report.get("contentSha256")
    checks = report.get("outputChecks")
    if len(paths) == 1 and "outputChecks" not in report:
        # Legacy single-output reports already carried a matching digest.
        return (root, {paths[0]: digest}, float(elapsed)) if _digest_string(digest) else None
    if not isinstance(checks, list) or len(checks) != len(paths):
        return None
    digests = {}
    for path, check in zip(paths, checks):
        if (not isinstance(check, dict) or check.get("path") != path or check.get("status") != "matched"
                or not _digest_string(check.get("contentSha256"))):
            return None
        digests[path] = check["contentSha256"]
    if digest != (digests[paths[0]] if len(paths) == 1 else None):
        return None
    return root, digests, float(elapsed)


def sample(report: dict[str, Any]) -> tuple[str, str, str, float] | None:
    """Only a single-output run establishes an individual regeneration cost."""
    run = verified_outputs(report)
    if run is None or len(run[1]) != 1:
        return None
    root, digests, elapsed = run
    path, digest = next(iter(digests.items()))
    return root, path, digest, elapsed


def project_fingerprint(root: Path, relative: str, *, check_budget=None,
                        budget: DigestBudget | None = None) -> str:
    path = Path(relative)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != relative:
        raise ValueError("invalid reproduction path")
    if budget is None:
        budget = DigestBudget()
    before = budget.bytes_left
    with pinned_directory(root) as project, pinned_directory(path.parent, project) as parent:
        result = fingerprint(Path(path.name), dir_fd=parent, check_budget=check_budget, budget=budget,
                             mount=mounts.descriptor_mount(project))
    # Older reports could label a matching empty tree as regenerated.
    if before == budget.bytes_left:
        raise ValueError("empty output cannot establish reproduction")
    return result


def _usage(reports):
    cpu, reads, writes, stamps = [], [], [], []
    for report in reports:
        stamp = report.get("verifiedAt")
        if isinstance(stamp, str) and len(stamp) == 20:
            try:
                datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
                stamps.append(stamp)
            except ValueError:
                pass
        usage = report.get("workerUsage")
        if not isinstance(usage, dict) or usage.get("scope") != "isolation-worker":
            continue
        seconds = usage.get("cpuSeconds")
        blocks = usage.get("inputBlocks"), usage.get("outputBlocks")
        if (type(seconds) in (int, float) and 0 <= seconds < 2**53
                and all(type(value) is int and 0 <= value < 2**63 for value in blocks)):
            cpu.append(seconds)
            reads.append(blocks[0])
            writes.append(blocks[1])
    return {"regenerationVerifiedAt": max(stamps, default=None),
            "regenerationCpuSeconds": median(cpu) if cpu else None,
            "regenerationIoBlocks": {"input": median(reads), "output": median(writes)} if cpu else None,
            "regenerationResourceSamples": len(cpu)}


def apply_timings(candidates: list[dict[str, Any]], reports: Iterable[dict[str, Any]],
                  warnings: list[str]) -> None:
    """Update costs only after live cleanup checks have admitted each candidate."""
    samples: dict[tuple[str, str], list[tuple[str, float, dict[str, Any]]]] = {}
    unavailable = set()
    admitted = {(item["projectRoot"], item["path"]) for item in candidates}
    rejected = 0
    for number, report in enumerate(reports, 1):
        if number > MAX_REPORTS:
            raise ValueError(f"at most {MAX_REPORTS} reproduction reports are supported")
        measurement = sample(report)
        if measurement is None:
            rejected += 1
            continue
        root, path, digest, elapsed = measurement
        if (root, path) not in admitted:
            rejected += 1
            continue
        if not inputs.current(Path(root), report):
            rejected += 1
            unavailable.add((root, path))
            continue
        samples.setdefault((root, path), []).append((digest, elapsed, report))
    for item in candidates:
        location = item["projectRoot"], item["path"]
        item.update(regenerationCostSource="heuristic", regenerationNetwork="unverified",
                    regenerationDownloadBytes=None, regenerationCostRangeSeconds=None,
                    regenerationSourceAvailable=False if location in unavailable else None, **_usage(()))
        timings = samples.pop(location, [])
        if not timings:
            continue
        try:
            current = project_fingerprint(Path(item["projectRoot"]), item["path"])
        except (OSError, ValueError, RecursionError):
            rejected += len(timings)
            continue
        verified = []
        guards = []
        matches = []
        for digest, seconds, report in timings:
            if digest == current:
                guard = inputs.plan_guard(report)
                matches.append(report)
                verified.append(seconds)
                if guard not in guards:
                    guards.append(guard)
        rejected += len(timings) - len(verified)
        if verified:
            guards.sort(key=lambda guard: (guard["identitySha256"], guard["program"]))
            item.update(regenerationCostSource="measured", regenerationSamples=len(verified),
                        regenerationCostSeconds=median(verified),
                        regenerationCostRangeSeconds={"min": min(verified), "max": max(verified)},
                        regenerationSourceAvailable=True, **_usage(matches),
                        regenerationEvidence={"contentSha256": current, "requirements": guards},
                        regenerationNetwork="isolated", regenerationDownloadBytes=0, regenerationInputsMatched=True,
                        regenerationReason="Median offline command time for matching inputs and reproduced content")
    rejected += sum(map(len, samples.values()))
    if rejected:
        warnings.append(f"Ignored {rejected} unverified, stale or inapplicable repro report(s)")


def required_paths(item: dict[str, Any]) -> set[Path]:
    """Include enclosing directories so a selected tree cannot consume an input."""
    project = Path(item["projectRoot"])
    protected = set()
    for requirement in item.get("regenerationEvidence", {}).get("requirements", []):
        for name in requirement["files"]:
            path = Path(name)
            protected.update(project / part for part in (path, *path.parents) if part.parts)
    return protected


def check_selection(project: Path, item: dict[str, Any], selected: set[Path]) -> None:
    """Evidence can invalidate a reviewed operation. It can never make a path eligible."""
    proof = item.get("regenerationEvidence")
    if item.get("regenerationCostSource") == "heuristic" and proof is None:
        return
    guards = proof.get("requirements") if isinstance(proof, dict) else None
    if (item.get("regenerationCostSource") != "measured" or not isinstance(guards, list)
            or not guards or not _digest_string(proof.get("contentSha256"))
            or item.get("regenerationNetwork") != "isolated" or item.get("regenerationInputsMatched") is not True
            or type(item.get("regenerationSamples")) is not int
            or not len(guards) <= item["regenerationSamples"] <= MAX_REPORTS):
        raise ValueError("invalid or missing measured regeneration evidence")
    if not all(inputs.guard_current(project, item["path"], guard) for guard in guards):
        raise ValueError(f"regeneration inputs changed: {project / item['path']}")
    if required_paths(item) & selected:
        raise ValueError("selection contains a required regeneration input")
    try:
        fresh = project_fingerprint(project, item["path"]) == proof["contentSha256"]
    except (OSError, ValueError, RecursionError):
        fresh = False
    if not fresh:
        raise ValueError(f"regeneration output changed: {project / item['path']}")
