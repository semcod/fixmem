"""Read-only static analysis of write operations referencing cache paths."""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import audit, literals, profiles, python_writes, safety
from .budget import BudgetExceeded, ScanBudget
from .fileio import regular_header, walk_live
from .inventory import Inventory

ANALYSIS_SKIP = {
    ".git", ".hg", ".svn", ".fixmem", ".worktrees", ".subactor", "node_modules",
    ".ssh", ".gnupg", ".aws", ".cache", ".planfile", ".koru",
    ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".nox", ".next", ".nuxt", ".turbo", "build", "dist", "target",
}
SOURCE_LANGUAGES = {
    ".py": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript",
    ".sh": "shell", ".bash": "shell",
}


def _known_entry(name: str) -> dict[str, str] | None:
    return profiles.identify(name, "directory") or profiles.identify(name, "file")


def _names_in_literal(value: str) -> list[str]:
    normalized = value.replace("\\", "/")
    names: list[str] = []
    for part in normalized.split("/"):
        if part in (".", "..", ""):
            continue
        if _known_entry(part) is not None and part not in names:
            names.append(part)
    return names


def _safe_pattern(value: str, fallback: str) -> str:
    normalized = value
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if (not normalized or normalized.startswith("/") or "\\" in normalized or ".." in normalized.split("/")
            or normalized in {".cache"}):
        return fallback
    return normalized


def _finding(relative: str, line: int, language: str, operation: str,
             literal: str, name: str) -> dict[str, Any]:
    info = _known_entry(name) or {
        "disposition": "evidence", "cleanup": "never", "reason": "Unverified write destination",
    }
    review = (
        name in audit.REVIEW_DIR_NAMES or name.endswith(".egg-info")
        or info["cleanup"] != "after-success"
    )
    return {
        "path": _safe_pattern(literal, name),
        "name": name,
        "kind": "file" if name.endswith((".pyc", ".pyo")) else "directory",
        "disposition": info["disposition"],
        "cleanup": info["cleanup"],
        "reason": info["reason"],
        "reviewRequired": review,
        "confidence": "medium",
        "source": "static-analysis",
        "evidence": {
            "file": relative,
            "line": line,
            "language": language,
            "operation": operation,
            "literal": literal,
        },
    }


def _record(findings, relative, line, language, operation, literal):
    path = _safe_pattern(literal, "")
    if (not path or path == "." or safety.is_protected_path(path) or re.match(r"^[A-Za-z]:", path)
            or any(c in path for c in "$*?[]{}\x00\n\r`")):
        return
    names = _names_in_literal(path)
    for name in names or [Path(path).name]:
        item = _finding(relative, line, language, operation, path, name)
        if not names or operation in {"unlink", "remove", "rmtree", "rm", "rmdir", "truncate"}:
            item.update(disposition="evidence", cleanup="never", confidence="low",
                        kind="directory" if operation in {"mkdir", "makedirs"} else "any",
                        reviewRequired=True, reason="Source reference only, regeneration unknown")
        findings.append(item)


def _limited_python(text, record, budget: ScanBudget, headroom: int):
    """Contain transient AST allocations that sampled parent RSS cannot see."""
    if not sys.platform.startswith("linux") or not sys.executable:
        raise BudgetExceeded("memory-unavailable")
    if headroom < 24 << 20:
        raise BudgetExceeded("max-memory")
    # Leave space for stdin and the bounded JSON stream in the parent.
    output_limit = min(8 << 20, headroom // 32)
    command = [sys.executable, "-I", "-S", python_writes.__file__, str(output_limit), str(headroom)]
    timeout = None if budget.deadline is None else budget.deadline - time.monotonic()
    reason = "max-seconds"
    if budget.cpu_limit is not None:
        remaining = budget.cpu_limit - (time.process_time() - budget.cpu_start + budget.helper_cpu)
        if timeout is None or remaining < timeout:
            timeout, reason = remaining, "max-cpu"
    if timeout is not None and timeout <= 0:
        raise BudgetExceeded(reason)
    try:
        result = subprocess.run(command, input=text.encode("utf-8"), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise BudgetExceeded(reason) from error
    if result.returncode == 2:
        raise SyntaxError("cannot parse source")
    if result.returncode == 80:
        raise BudgetExceeded("max-memory")
    if result.returncode:
        raise BudgetExceeded("parser-limited-query-failed")
    send = True
    for line in io.BytesIO(result.stdout):
        row = json.loads(line)
        if row[0] == "done":
            budget.helper_cpu += row[1]
            budget.check_report()
            return
        if send:
            send = record(*row)
            budget.check_report(boundary=False)
    raise BudgetExceeded("parser-limited-query-failed")


class _AnalysisTimeout(Exception):
    pass


def _analyze_python(relative: str, text: str, *, limit: int | None = None,
                    budget: ScanBudget | None = None, checkpoint=None) -> list[dict[str, Any]]:
    findings = []

    def record(line, operation, literal, uses_default, conditional):
        start = len(findings)
        _record(findings, relative, line, "python", operation, literal)
        for row in findings[start:]:
            if uses_default:
                row["evidence"]["usesEnvironmentDefault"] = True
            if conditional:
                row["evidence"]["conditional"] = True
                row.update(reviewRequired=True, confidence="low")
        return limit is None or len(findings) < limit

    headroom = budget.helper_memory_bytes() if budget is not None else None
    # Small, sparse files stay in process. Large or dense Python sources can
    # use hundreds of bytes of parser workspace per character.
    if headroom is not None and len(text) * 2048 > headroom:
        _limited_python(text, record, budget, headroom)
    else:
        python_writes.inspect(relative, text, record, checkpoint=checkpoint)
    return findings


def _analyze_text(relative: str, text: str, language: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    findings = []
    writes = {"shell": literals.shell_writes, "make": literals.make_writes}.get(
        language, literals.javascript_writes
    )
    for line, operation, literal in writes(text):
        _record(findings, relative, line, language, operation, literal)
        if limit is not None and len(findings) >= limit:
            break
    return findings


def analyze_project(root: Path, *, max_files: int = 10_000, max_file_bytes: int = 512_000,
                    max_seconds: float | None = None, max_findings: int = 4096,
                    inventory: Inventory | None = None,
                    nested_roots: frozenset[Path] = frozenset()) -> dict[str, Any]:
    if max_findings < 0 or max_file_bytes < 0 or (max_files is not None and max_files < 0):
        raise ValueError("analysis limits must be nonnegative")
    if max_seconds is not None and (not math.isfinite(max_seconds) or max_seconds < 0):
        raise ValueError("analysis timeout must be finite and nonnegative")
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    budget = inventory.budget if inventory is not None else None

    def checkpoint():
        if deadline is not None and time.monotonic() >= deadline:
            raise _AnalysisTimeout
        if budget is not None:
            budget.check_report()

    check = checkpoint if budget is not None or deadline is not None else None
    findings: list[dict[str, Any]] = []
    errors: list[str] = []
    files_scanned = 0
    truncated = False
    stopped_reason: str | None = None
    tree = (inventory.walk(root) if inventory is not None else
            walk_live(root, onerror=lambda error: errors.append(str(error))))
    for current, dirs, names in tree:
        if deadline is not None and time.monotonic() >= deadline:
            truncated = True
            stopped_reason = "max-seconds"
            break
        dirs[:] = sorted(name for name in dirs if name not in ANALYSIS_SKIP
                         and not safety.protected_name(name) and Path(current) / name not in nested_roots)
        for name in names:
            if deadline is not None and time.monotonic() >= deadline:
                truncated = True
                stopped_reason = "max-seconds"
                break
            entry = Path(current) / name
            language = ("make" if entry.name in {"Makefile", "GNUmakefile", "makefile"}
                        else SOURCE_LANGUAGES.get(entry.suffix.casefold()))
            if language is None or safety.protected_name(name):
                continue
            if max_files is not None and files_scanned >= max_files:
                truncated = True
                stopped_reason = "max-files"
                break
            try:
                info = entry.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > max_file_bytes:
                    continue
                files_scanned += 1
                raw = regular_header(entry, max_file_bytes + 1)
                if len(raw) != info.st_size:
                    errors.append(f"unreadable or changed source: {entry}")
                    continue
            except OSError as error:
                errors.append(str(error))
                continue
            relative = entry.relative_to(root).as_posix()
            room = max_findings - len(findings)
            try:
                # Dropping malformed bytes can turn a different destination
                # into an apparent literal match for a real project file.
                text = raw.decode("utf-8-sig")
                rows = (_analyze_python(relative, text, limit=room + 1, budget=budget, checkpoint=check)
                        if language == "python"
                        else _analyze_text(relative, text, language, limit=room + 1))
                checkpoint()
            except _AnalysisTimeout:
                truncated = True
                stopped_reason = "max-seconds"
                break
            except (SyntaxError, RecursionError, ValueError, OverflowError) as error:
                errors.append(f"cannot analyze {relative}: {type(error).__name__}")
                continue
            if rows:
                digest = hashlib.sha256(raw).hexdigest()
                for row in rows:
                    row["evidence"]["sourceSha256"] = digest
                findings.extend(rows[:room])
                if len(rows) > room:
                    truncated = True
                    stopped_reason = "max-findings"
                    break
        if truncated:
            break
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in findings:
        key = (item["evidence"]["file"], item["evidence"]["line"], item["name"], item["path"], item["evidence"]["operation"])
        unique.setdefault(key, item)
    ordered = sorted(unique.values(), key=lambda row: (
        row["evidence"]["file"], row["evidence"]["line"], row["name"], row["evidence"]["operation"]))
    return {
        "schema": "fixmem.analysis/v1",
        "root": str(root),
        "filesScanned": files_scanned,
        "complete": not truncated and not errors,
        "truncated": truncated,
        "stoppedReason": stopped_reason,
        "errors": errors,
        "findings": ordered,
        "summary": {
            "findings": len(ordered),
            "candidates": len({item["name"] for item in ordered if item["cleanup"] != "never"}),
            "reviewRequired": sum(1 for item in ordered if item["reviewRequired"]),
        },
        "readOnly": True,
    }
