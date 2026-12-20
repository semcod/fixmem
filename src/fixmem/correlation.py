"""Correlate optional reports with the current project. Never grant cleanup authority."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections import Counter
from dataclasses import dataclass, field
from itertools import chain, islice
from pathlib import Path
from typing import Any, Sequence

from . import inputs, regeneration, safety
from .budget import checkpoint
from .fileio import pinned_directory

Report = dict[str, Any]
Reports = Sequence[Report]
SCHEMAS = ("fixmem.analysis/v1", "fixmem.observe/v1", "fixmem.reproduce/v1")
MAX_REPORTS = regeneration.MAX_REPORTS
MAX_OUTPUTS = 4096
MAX_SOURCE = 512_000
WRITES = frozenset({
    "open", "write_text", "write_bytes", "mkdir", "makedirs", "rename", "replace",
    "touch", "writeFile", "appendFile", "copy", "copy2", "copyfile", "copytree", "copyFile",
    "move", "cp", "mv", "redirect", "createWriteStream",
})


def read_reports(paths: Sequence[Path]) -> list[Report]:
    if len(paths) > MAX_REPORTS:
        raise ValueError(f"at most {MAX_REPORTS} evidence reports are supported")
    reports = []
    for path in paths:
        report = regeneration.read_json_report(path)
        if report.get("schema") not in SCHEMAS:
            raise ValueError(f"expected an analyze, observe or repro report: {path}")
        reports.append(report)
    return reports


def _safe(value: Any) -> bool:
    if (not isinstance(value, str) or not value or len(value) > 512
            or any(c in value for c in "\\\x00\n\r:*?[]")):
        return False
    path = Path(value)
    return (bool(path.parts) and not path.is_absolute() and ".." not in path.parts
            and path.as_posix() == value and not safety.is_protected_path(value)
            and not any(part.startswith(".env") or part in {".npmrc", ".pypirc", "credentials"}
                        for part in path.parts))


def _identity(root: Path, relative: str) -> dict[str, Any] | None:
    if not _safe(relative):
        return None
    path = root / relative
    try:
        with pinned_directory(path.parent) as parent:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            return None
        return {"dev": info.st_dev, "ino": info.st_ino, "ctimeNs": info.st_ctime_ns,
                "size": info.st_size, "kind": "directory" if stat.S_ISDIR(info.st_mode) else "file"}
    except (OSError, ValueError):
        return None


def observation_stamps(root: Path, created: list[str], modified: list[str]) -> dict[str, Any]:
    """Record a bounded set of identities. A parent mtime change is not a write to its contents."""
    stamps = {}
    for path in islice(chain(created, modified), MAX_OUTPUTS):
        checkpoint()
        stamp = _identity(root, path)
        if stamp:
            stamps[path] = stamp
    return {"outputIdentities": stamps, "identitiesTruncated": len(created) + len(modified) > MAX_OUTPUTS}


def _source_digest(root: Path, relative: str) -> str | None:
    path = root / relative
    try:
        with pinned_directory(path.parent) as parent:
            before = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_SOURCE:
                return None
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            with os.fdopen(os.open(path.name, flags, dir_fd=parent), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, before):
                    return None
                raw = stream.read(MAX_SOURCE + 1)
            if len(raw) == before.st_size:
                return hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError):
        pass
    return None


def _executable(report: Report) -> str:
    command = report.get("command")
    if isinstance(command, list) and command and isinstance(command[0], str):
        name = Path(command[0]).name
        if re.fullmatch(r"[\w.+-]{1,128}", name):
            return name
    return "unknown"


@dataclass
class Correlation:
    paths: dict[str, list[Report]] = field(default_factory=dict)
    kinds: dict[str, str] = field(default_factory=dict)
    ignored: Counter = field(default_factory=Counter)

    def summary(self) -> Report:
        return {"paths": len(self.paths), "ignored": dict(sorted(self.ignored.items())),
                "readOnly": True}


def _settings_digests(ref, source):
    if "settings" not in ref:
        return {}
    settings = ref["settings"]
    if not isinstance(settings, dict) or not 1 <= len(settings) <= 6 or not source.endswith(".py"):
        return None
    for path, digest in settings.items():
        if (not _safe(path) or Path(path).name not in {"settings.py", "config.py", "paths.py"}
                or Path(path).parent not in {Path("."), Path(source).parent} or path == source
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            return None
    return settings


def correlate(root: Path, reports: Reports, *, only: str | None = None,
              inventory=None) -> Correlation:
    """Recheck current sources, observations and regenerated bytes without running a command."""
    result = Correlation()
    sources: dict[str, str | None] = {}
    remaining = MAX_OUTPUTS

    def current_source(file, digest):
        if file not in sources:
            if inventory is not None:
                inventory.check_budget(boundary=False)
            sources[file] = _source_digest(root, file)
        return bool(sources[file]) and sources[file] == digest

    def add(path, evidence, *, stamp=None):
        if only is not None and path != only:
            return
        current = _identity(root, path)
        if not current or (stamp is not None and current != stamp):
            result.ignored["unsafe-missing-or-stale"] += 1
            return
        if evidence["source"] == "observe" and evidence["operation"] == "modified" and current["kind"] == "directory":
            return
        result.kinds[path] = current["kind"]
        rows = result.paths.setdefault(path, [])
        if evidence not in rows:
            rows.append(evidence)

    for report in reports:
        if inventory is not None:
            inventory.check_budget()
        if not isinstance(report, dict) or report.get("root") != str(root):
            result.ignored["different-project"] += 1
            continue
        schema = report.get("schema")
        if schema == "fixmem.reproduce/v1":
            run = regeneration.verified_outputs(report)
            if run is None:
                result.ignored["unverified-reproduction"] += 1
                continue
            _, digests, elapsed = run
            if only is not None and only not in digests:
                continue
            if len(digests) > remaining:
                result.ignored["limit"] += 1
                continue
            remaining -= len(digests)
            check = inventory.check_budget if inventory is not None else None
            if not all(_safe(path) for path in digests):
                result.ignored["unsafe-missing-or-stale"] += 1
                continue
            if not inputs.current(root, report, check_budget=check):
                result.ignored["stale-inputs"] += 1
                continue
            # One command and one aggregate allowance. Verify every sibling
            # even if the caller asked about a single output.
            budget = regeneration.DigestBudget()
            try:
                fresh = all(regeneration.project_fingerprint(root, path, check_budget=check, budget=budget) == digest
                            for path, digest in digests.items())
            except (OSError, ValueError, RecursionError):
                result.ignored["unreadable-reproduction"] += 1
                continue
            if not fresh:
                result.ignored["stale-reproduction"] += 1
                continue
            evidence = {"source": "repro", "producer": _executable(report),
                        "inputs": [row["path"] for row in report["inputs"]["files"]],
                        "network": "isolated", "durationSeconds": elapsed, "contentVerified": True,
                        "outputCount": len(digests), "timingScope": "command"}
            for path in digests:
                add(path, {**evidence, "contentSha256": digests[path]})
            continue
        if (report.get("complete") is not True or report.get("truncated") is not False
                or report.get("stoppedReason") is not None or report.get("errors")):
            result.ignored["incomplete-report"] += 1
            continue
        if schema == "fixmem.analysis/v1" and isinstance(report.get("findings"), list):
            for item in report["findings"]:
                if remaining <= 0:
                    result.ignored["limit"] += 1
                    break
                remaining -= 1
                if inventory is not None:
                    inventory.check_budget(boundary=False)
                if not isinstance(item, dict) or not isinstance(item.get("evidence"), dict):
                    result.ignored["invalid-source"] += 1
                    continue
                path, ref = item.get("path"), item["evidence"]
                if only is not None and path != only:
                    continue
                source, operation, line = ref.get("file"), ref.get("operation"), ref.get("line")
                if (not _safe(source) or not isinstance(operation, str) or operation not in WRITES
                        or ref.get("access", "write") != "write" or item.get("kind") not in ("file", "directory", "any")
                        or type(line) is not int or line <= 0 or ref.get("literal") != path):
                    result.ignored["not-a-write"] += 1
                    continue
                settings = _settings_digests(ref, source)
                if settings is None:
                    result.ignored["invalid-source"] += 1
                    continue
                if (not current_source(source, ref.get("sourceSha256"))
                        or not all(current_source(file, digest) for file, digest in settings.items())):
                    result.ignored["stale-source"] += 1
                    continue
                add(path, {"source": "static-analysis", "producer": source, "file": source,
                           "line": line, "operation": operation,
                           "expectedKind": item["kind"], "sourceSha256": ref["sourceSha256"],
                           **({"settingsFiles": sorted(settings)} if settings else {}),
                           "conditional": ref.get("conditional") is True,
                           "usesEnvironmentDefault": ref.get("usesEnvironmentDefault") is True})
        elif (schema == "fixmem.observe/v1" and report.get("timedOut") is False
              and type(report.get("exitCode")) is int and report["exitCode"] == 0
              and report.get("error") is None and isinstance(report.get("outputIdentities"), dict)
              and all(isinstance(report.get(key), list) for key in ("created", "modified"))):
            if report.get("identitiesTruncated"):
                result.ignored["unrecorded-identities"] += 1
            for operation in ("created", "modified"):
                for path in report[operation]:
                    if remaining <= 0:
                        result.ignored["limit"] += 1
                        break
                    remaining -= 1
                    if inventory is not None:
                        inventory.check_budget(boundary=False)
                    if not _safe(path) or not isinstance(report["outputIdentities"].get(path), dict):
                        result.ignored["unverified-observation"] += 1
                        continue
                    add(path, {"source": "observe", "producer": _executable(report),
                               "operation": operation, "identity": report["outputIdentities"][path]},
                        stamp=report["outputIdentities"][path])
        else:
            result.ignored["invalid-or-failed-report"] += 1
    order = {"static-analysis": 0, "observe": 1, "repro": 2}
    for rows in result.paths.values():
        rows.sort(key=lambda row: (order[row["source"]], row["producer"], row.get("line", 0),
                                   row.get("operation", ""), row.get("durationSeconds", 0.0),
                                   row.get("usesEnvironmentDefault", False)))
    return result
