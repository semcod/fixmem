"""Read-only static analysis of write operations referencing cache paths."""

from __future__ import annotations

import ast
import hashlib
import os
import re
import shlex
import stat
import time
from pathlib import Path
from typing import Any

from . import audit, profiles, safety
from .fileio import regular_header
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
WRITE_CALLS = {
    "open", "write_text", "write_bytes", "mkdir", "makedirs", "unlink",
    "remove", "rmtree", "rename", "replace", "touch", "truncate",
    "copy", "copyfile", "copy2", "move",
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
    normalized = value.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if (not normalized or normalized.startswith("/") or ".." in normalized.split("/")
            or normalized in {".cache"}):
        return fallback
    return normalized


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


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
    if (not path or path == "." or re.match(r"^[A-Za-z]:", path)
            or any(c in path for c in "$*?[]{}\x00\n\r`")):
        return
    names = _names_in_literal(path)
    for name in names or [Path(path).name]:
        item = _finding(relative, line, language, operation, path, name)
        if not names or operation in {"unlink", "remove", "rmtree", "rm", "rmdir", "truncate"}:
            item.update(disposition="evidence", cleanup="never", confidence="low",
                        kind="directory" if operation.startswith("mkdir") else "any",
                        reviewRequired=True, reason="Source reference only, regeneration unknown")
        findings.append(item)


def _literal(node, bindings):
    """Fold simple literal expressions without importing code or reading the environment."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if len(node.value) <= 4096 else None
    if isinstance(node, ast.Name):
        return bindings.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts = []
        for item in node.values:
            if isinstance(item, ast.FormattedValue):
                if item.conversion != -1 or item.format_spec is not None:
                    return None
                item = item.value
            part = _literal(item, bindings)
            if part is None:
                return None
            parts.append(part)
        return "".join(parts) if sum(map(len, parts)) <= 4096 else None
    if isinstance(node, ast.Call) and ast.unparse(node.func) in {"os.getenv", "os.environ.get"}:
        # A literal fallback is conditional. Never query the host environment.
        default = next((kw.value for kw in node.keywords if kw.arg == "default"), None)
        return _literal(node.args[1] if len(node.args) == 2 else default, bindings)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        left, right = _literal(node.left, bindings), _literal(node.right, bindings)
        if left is not None and right is not None and len(left) + len(right) < 4096:
            return str(Path(left) / right) if isinstance(node.op, ast.Div) else left + right
    if isinstance(node, ast.Call) and _call_name(node) in {"Path", "PurePath", "joinpath", "join"}:
        args = node.args
        if _call_name(node) == "joinpath" and isinstance(node.func, ast.Attribute):
            args = [node.func.value, *args]
        if _call_name(node) == "join" and ast.unparse(node.func) != "os.path.join":
            return None
        if len(args) > 128:
            return None
        parts = [_literal(arg, bindings) for arg in args]
        if parts and all(parts) and sum(map(len, parts)) <= 4096:
            return str(Path(*parts))
    return None


def _destination(node, bindings):
    name = _call_name(node)
    if name not in WRITE_CALLS:
        return None
    receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
    path = _literal(receiver, bindings)
    keywords = {kw.arg: kw.value for kw in node.keywords}
    if name == "open":
        offset = 0 if path is not None else 1
        mode = keywords.get("mode", node.args[offset] if len(node.args) > offset else None)
        if not any(flag in (_literal(mode, bindings) or "") for flag in "wax+"):
            return None
    if name in {"copy", "copyfile", "copy2", "move"}:
        if receiver is not None and ast.unparse(receiver) != "shutil":
            return None
        offset = 1
        target = keywords.get("dst")
    elif name in {"replace", "rename"}:
        # str.replace and Path.replace have unrelated argument conventions.
        if path is None and receiver is not None and ast.unparse(receiver) != "os":
            return None
        if path is not None and len(node.args) > 1:
            return None
        offset = 0 if path is not None else 1
        target = keywords.get("dst", keywords.get("target"))
    elif path is not None:
        return path
    elif name in {"write_bytes", "write_text", "touch"}:
        return None
    else:
        if receiver is not None and ast.unparse(receiver) not in {"os", "shutil", "io", "builtins"}:
            return None
        offset = 0
        target = keywords.get("file", keywords.get("path", keywords.get("name")))
    return _literal(node.args[offset] if len(node.args) > offset else target, bindings)


def _analyze_python(relative: str, text: str) -> list[dict[str, Any]]:
    findings = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.bindings = {}
            self.conditional = set()

        def uses_default(self, expr):
            return any((isinstance(item, ast.Name) and item.id in self.conditional) or
                       (isinstance(item, ast.Call) and ast.unparse(item.func) in {"os.getenv", "os.environ.get"})
                       for item in ast.walk(expr))

        def visit_Assign(self, node):
            self.visit(node.value)
            value = _literal(node.value, self.bindings)
            conditional = self.uses_default(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.bindings[target.id] = value
                    if conditional:
                        self.conditional.add(target.id)
                    else:
                        self.conditional.discard(target.id)

        def visit_AnnAssign(self, node):
            if node.value is not None:
                self.visit_Assign(ast.Assign(targets=[node.target], value=node.value))

        def visit_AugAssign(self, node):
            if isinstance(node.target, ast.Name):
                self.bindings.pop(node.target.id, None)
            self.generic_visit(node)

        def visit_FunctionDef(self, node):
            parent, conditional = self.bindings, self.conditional
            self.bindings, self.conditional = {}, set()
            self.generic_visit(node)
            self.bindings, self.conditional = parent, conditional

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_Call(self, node):
            literal = _destination(node, self.bindings)
            if literal:
                start = len(findings)
                _record(findings, relative, node.lineno, "python", _call_name(node), literal)
                if self.uses_default(node):
                    for row in findings[start:]:
                        row["evidence"]["usesEnvironmentDefault"] = True
            self.generic_visit(node)

    try:
        Visitor().visit(ast.parse(text, filename=relative))
    except (SyntaxError, RecursionError, ValueError):
        return []
    return findings


_JS_DESTINATION = re.compile(
    r"""\b(mkdir|writeFile|appendFile|createWriteStream|unlink|rmdir|rm|truncate)(?:Sync)?\s*\(\s*(['"])([^'"\\]+)\2\s*(?=[,)])"""
)


def _analyze_text(relative: str, text: str, language: str) -> list[dict[str, Any]]:
    findings = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if language == "shell":
            try:
                words = shlex.split(line, comments=True)
            except ValueError:
                continue
            if words and words[0] in {"mkdir", "touch", "rm", "rmdir"}:
                for word in words[1:]:
                    if word.startswith(("#", ";", "|", "&", ">")):
                        break
                    if not word.startswith("-"):
                        _record(findings, relative, line_number, language, words[0], word)
        elif not line.lstrip().startswith(("//", "/*", "*")):
            for match in _JS_DESTINATION.finditer(line):
                _record(findings, relative, line_number, language, match[1], match[3])
    return findings


def analyze_project(root: Path, *, max_files: int = 10_000, max_file_bytes: int = 512_000,
                    max_seconds: float | None = None, max_findings: int = 4096,
                    inventory: Inventory | None = None,
                    nested_roots: frozenset[Path] = frozenset()) -> dict[str, Any]:
    if max_findings < 0:
        raise ValueError("max_findings must be nonnegative")
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    findings: list[dict[str, Any]] = []
    errors: list[str] = []
    files_scanned = 0
    truncated = False
    stopped_reason: str | None = None
    tree = (inventory.walk(root) if inventory is not None else
            os.walk(root, onerror=lambda error: errors.append(str(error)), followlinks=False))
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
            language = SOURCE_LANGUAGES.get(entry.suffix.casefold())
            if language is None:
                continue
            if max_files is not None and files_scanned >= max_files:
                truncated = True
                stopped_reason = "max-files"
                break
            try:
                info = entry.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > max_file_bytes:
                    continue
                raw = regular_header(entry, max_file_bytes + 1)
                if len(raw) != info.st_size:
                    errors.append(f"unreadable or changed source: {entry}")
                    continue
                text = raw.decode("utf-8", errors="ignore")
            except OSError as error:
                errors.append(str(error))
                continue
            files_scanned += 1
            relative = entry.relative_to(root).as_posix()
            rows = (_analyze_python(relative, text) if language == "python"
                    else _analyze_text(relative, text, language))
            if rows:
                digest = hashlib.sha256(raw).hexdigest()
                for row in rows:
                    row["evidence"]["sourceSha256"] = digest
                room = max_findings - len(findings)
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
