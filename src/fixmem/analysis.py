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
from bisect import insort
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

from . import audit, literals, profiles, python_writes, safety
from .budget import BudgetExceeded, ScanBudget, active_budget
from .fileio import checked_read, linked, regular_header, walk_live
from .inventory import Inventory

ANALYSIS_SKIP = {
    ".git", ".hg", ".svn", ".fixmem", ".worktrees", ".subactor", "node_modules",
    ".ssh", ".gnupg", ".aws", ".cache", ".cache.json", ".planfile", ".koru",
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
            or normalized in {".cache", ".cache.json"}):
        return fallback
    return normalized


_READS = {"open-read", "read_bytes", "read_text"}
_REMOVALS = {"unlink", "remove", "rmtree", "rm", "rmdir"}
_FILE_OPERATIONS = _READS | {"open", "write_bytes", "write_text", "writeFile", "appendFile",
                             "createWriteStream", "copyFile", "copyfile", "truncate", "redirect",
                             "touch", "unlink", "remove"}


def _finding(relative: str, line: int, language: str, operation: str,
             literal: str, name: str) -> dict[str, Any]:
    access = ("read" if operation in _READS else "remove" if operation in _REMOVALS
              else "truncate" if operation == "truncate" else "write")
    if operation in {"mkdir", "makedirs", "rmdir", "rmtree", "copytree"}:
        kind = "directory"
    elif operation in _FILE_OPERATIONS:
        kind = "file"
    else:
        kind = "any"
    known = profiles.identify(literal, kind) if access == "write" and Path(literal).name == name else None
    info = known or {
        "disposition": "evidence", "cleanup": "never", "reason": "Unverified write destination",
    }
    review = (
        name in audit.REVIEW_DIR_NAMES or name.endswith(".egg-info")
        or info["cleanup"] != "after-success"
    )
    return {
        "path": _safe_pattern(literal, name),
        "name": name,
        "kind": kind,
        "disposition": info["disposition"],
        "cleanup": info["cleanup"],
        "reason": info["reason"] if known else "Source reference only, regeneration unknown",
        "reviewRequired": review,
        "confidence": "medium" if known else "low",
        "source": "static-analysis",
        "evidence": {
            "file": relative,
            "line": line,
            "language": language,
            "operation": "open" if operation == "open-read" else operation,
            "access": access,
            "literal": literal,
        },
    }


def _record(findings, relative, line, language, operation, literal):
    path = _safe_pattern(literal, "")
    if (not path or path == "." or safety.is_protected_path(path) or re.match(r"^[A-Za-z]:", path)
            or any(c in path for c in "$*?[]{}\x00\n\r`")):
        return
    names = [] if operation in _READS else _names_in_literal(path)
    for name in names or [Path(path).name]:
        findings.append(_finding(relative, line, language, operation, path, name))


def _limited_python(text, record, budget: ScanBudget, headroom: int, settings=None):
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
        payload = json.dumps(settings or {}).encode("ascii") + b"\n" + text.encode("utf-8")
        result = subprocess.run(command, input=payload, stdout=subprocess.PIPE,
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


class _SettingsModule(NamedTuple):
    file: str
    digest: str
    constants: dict[str, tuple[str, bool]]


class _AnalysisTimeout(Exception):
    pass


def _analyze_python(relative: str, text: str, *, limit: int | None = None,
                    budget: ScanBudget | None = None, checkpoint=None,
                    settings=None, include_reads: bool = False) -> list[dict[str, Any]]:
    findings = []
    constants = {module: data.constants for module, data in (settings or {}).items()}

    def record(line, operation, literal, uses_default, conditional, modules):
        if operation in _READS and not include_reads:
            return True
        start = len(findings)
        _record(findings, relative, line, "python", operation, literal)
        for row in findings[start:]:
            if uses_default:
                row["evidence"]["usesEnvironmentDefault"] = True
                row.update(reviewRequired=True, confidence="low")
            if conditional:
                row["evidence"]["conditional"] = True
                row.update(reviewRequired=True, confidence="low")
            if modules:
                row["evidence"]["settings"] = {settings[key].file: settings[key].digest for key in modules}
                row.update(disposition="evidence", cleanup="never", confidence="low",
                           reviewRequired=True, reason="Destination inferred from local settings")
        return limit is None or len(findings) < limit

    headroom = budget.helper_memory_bytes() if budget is not None else None
    # Small, sparse files stay in process. Large or dense Python sources can
    # use hundreds of bytes of parser workspace per character.
    if headroom is not None and len(text) * 2048 > headroom:
        _limited_python(text, record, budget, headroom, constants)
    else:
        python_writes.inspect(relative, text, record, checkpoint=checkpoint, settings=constants)
    return findings


_SETTINGS = ("settings", "config", "paths")
_MAX_PENDING_BYTES = 1 << 20
_MAX_PENDING_NAMES = 4096
_IMPORT_SETTINGS = re.compile(
    rb"(?m)^[ \t]*(?:from[ \t]+\.?|(?:from[ \t]+\.[ \t]+)?import[ \t]+)(?:settings|config|paths)\b"
)


def _imports(relative, catalog):
    """Resolve root and sibling module names only from sources already scanned."""
    parent = Path(relative).parent
    for module in _SETTINGS:
        filename = module + ".py"
        sibling = (parent / filename).as_posix()
        # A package may run as a script or module. Do not select one of
        # two different files when a bare name is ambiguous.
        if catalog.get(filename) and (sibling == filename or sibling not in catalog):
            yield module, catalog[filename]
        if sibling != filename and catalog.get(sibling):
            yield "." + module, catalog[sibling]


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
                    nested_roots: frozenset[Path] = frozenset(), include_hidden: bool = True) -> dict[str, Any]:
    if max_findings < 0 or max_file_bytes < 0 or (max_files is not None and max_files < 0):
        raise ValueError("analysis limits must be nonnegative")
    if max_seconds is not None and (not math.isfinite(max_seconds) or max_seconds < 0):
        raise ValueError("analysis timeout must be finite and nonnegative")
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    budget = inventory.budget if inventory is not None else active_budget()

    def checkpoint():
        if deadline is not None and time.monotonic() >= deadline:
            raise _AnalysisTimeout
        if budget is not None:
            budget.check_report()

    check = checkpoint if budget is not None or deadline is not None else None
    findings: list[dict[str, Any]] = []
    errors: list[str] = []
    exclusions: list[tuple[str, str]] = []
    counts: Counter[str] = Counter()
    errors_total = parse_errors = examined = 0
    files_scanned = 0
    truncated = False
    stopped_reason: str | None = None
    catalog = {}
    deferred = []
    deferred_bytes = name_bytes = 0

    def failure(message: str, *, parse: bool = False):
        nonlocal errors_total, parse_errors
        errors_total += 1
        parse_errors += int(parse)
        if len(errors) < 64 or message < errors[-1]:
            insort(errors, message)
            del errors[64:]

    def exclude(relative: str, reason: str):
        counts[reason] += 1
        if len(exclusions) < 64 or relative < exclusions[-1][0]:
            insort(exclusions, (relative, reason))
            del exclusions[64:]

    def analyze_source(relative, language, raw, *, settings=None):
        nonlocal truncated, stopped_reason
        room = max_findings - len(findings)
        try:
            # Dropping malformed bytes can turn a different destination
            # into an apparent literal match for a real project file.
            text = raw.decode("utf-8-sig")
            if language == "python":
                if relative in catalog and len(raw) <= 4096:
                    headroom = budget.helper_memory_bytes() if budget is not None else None
                    if headroom is not None and len(text) * 2048 > headroom:
                        raise BudgetExceeded("max-memory")
                    constants = python_writes.path_constants(text)
                    if constants:
                        catalog[relative] = _SettingsModule(relative, hashlib.sha256(raw).hexdigest(), constants)
                rows = _analyze_python(relative, text, limit=room + 1, budget=budget,
                                       checkpoint=check, settings=settings, include_reads=True)
            else:
                rows = _analyze_text(relative, text, language, limit=room + 1)
            checkpoint()
        except _AnalysisTimeout:
            truncated = True
            stopped_reason = "max-seconds"
            return
        except (SyntaxError, RecursionError, ValueError, OverflowError) as error:
            failure(f"cannot analyze {relative}: {type(error).__name__}", parse=True)
            return
        if rows:
            digest = hashlib.sha256(raw).hexdigest()
            for row in rows:
                row["evidence"]["sourceSha256"] = digest
            findings.extend(rows[:room])
            if len(rows) > room:
                truncated = True
                stopped_reason = "max-findings"

    tree = (inventory.walk(root, include_special=True) if inventory is not None else
            walk_live(root, include_links=True, onerror=lambda error: failure(str(error))))
    for current, dirs, names in tree:
        if deadline is not None and time.monotonic() >= deadline:
            truncated = True
            stopped_reason = "max-seconds"
            break
        dirs[:] = sorted(name for name in dirs if name not in ANALYSIS_SKIP
                         and (include_hidden or not name.startswith("."))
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
            if max_files is not None and examined >= max_files:
                truncated = True
                stopped_reason = "max-files"
                break
            examined += 1
            relative = entry.relative_to(root).as_posix()
            try:
                info = entry.lstat()
                if linked(info) or not stat.S_ISREG(info.st_mode):
                    exclude(relative, "symlink" if linked(info) else "special-file")
                    continue
                if info.st_size > max_file_bytes:
                    exclude(relative, "max-file-bytes")
                    continue
                files_scanned += 1
                raw = checked_read(entry, max_file_bytes + 1, info)
            except OSError as error:
                failure(f"unreadable or changed source: {relative} ({type(error).__name__})")
                continue
            if language == "python" and entry.stem in _SETTINGS:
                if len(catalog) >= 32:
                    truncated = True
                    stopped_reason = "max-settings-modules"
                    break
                # Even a dynamic sibling shadows a project-level name.
                catalog[relative] = None
            # Delay only potential consumers, so a writer listed before its
            # settings sees the same facts in a live walk and an inventory.
            if language == "python" and _IMPORT_SETTINGS.search(raw):
                name_bytes += len(relative.encode("utf-8", "surrogatepass"))
                if len(deferred) >= _MAX_PENDING_NAMES or name_bytes > _MAX_PENDING_BYTES:
                    truncated = True
                    stopped_reason = "max-settings-sources"
                    break
                if deferred_bytes + len(raw) <= _MAX_PENDING_BYTES:
                    deferred.append((relative, raw, None))
                    deferred_bytes += len(raw)
                else:
                    deferred.append((relative, None, hashlib.sha256(raw).digest()))
                if budget is not None:
                    budget.check_report()
            else:
                analyze_source(relative, language, raw)
                if truncated:
                    break
        if truncated:
            break

    for relative, raw, expected in deferred:
        if stopped_reason in {"max-seconds", "max-findings"}:
            break
        if deadline is not None and time.monotonic() >= deadline:
            truncated = True
            stopped_reason = "max-seconds"
            break
        if raw is None:
            raw = regular_header(root / relative, max_file_bytes + 1)
            if hashlib.sha256(raw).digest() != expected:
                failure(f"unreadable or changed source: {relative}")
                continue
        analyze_source(relative, "python", raw, settings=dict(_imports(relative, catalog)))
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in findings:
        ref = item["evidence"]
        key = (ref["file"], ref["line"], item["name"], item["path"], ref["operation"], ref["access"])
        unique.setdefault(key, item)
    ordered = sorted(unique.values(), key=lambda row: (
        row["evidence"]["file"], row["evidence"]["line"], row["name"], row["evidence"]["operation"]))
    reads = [item for item in ordered if item["evidence"]["access"] == "read"]
    ordered = [item for item in ordered if item["evidence"]["access"] != "read"]
    return {
        "schema": "fixmem.analysis/v1",
        "root": str(root),
        "filesScanned": files_scanned,
        "complete": not truncated and not errors,
        "truncated": truncated,
        "stoppedReason": stopped_reason,
        "errors": errors,
        "exclusions": [{"path": name, "reason": reason} for name, reason in exclusions],
        "findings": ordered,
        "readReferences": reads,
        "summary": {
            "examined": examined, "excluded": sum(counts.values()), "exclusionCounts": dict(sorted(counts.items())),
            "errors": errors_total, "parseErrors": parse_errors,
            "findings": len(ordered),
            "readReferences": len(reads),
            "candidates": len({item["name"] for item in ordered if item["cleanup"] != "never"}),
            "reviewRequired": sum(1 for item in ordered if item["reviewRequired"]),
        },
        "readOnly": True,
    }
