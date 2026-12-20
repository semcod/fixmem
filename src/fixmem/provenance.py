"""Static project evidence. Never execute recipes, package scripts or imports."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import profiles, safety
from .budget import ScanBudget, active_budget, checkpoint
from .fileio import regular_header

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None

LIMIT = 512 * 1024
Evidence = dict[str, list[dict[str, str]]]


def _read(path: Path) -> str:
    data = regular_header(path, LIMIT + 1)
    if len(data) > LIMIT:
        return ""
    try:
        return data.decode()
    except UnicodeError:
        return ""


def _python_settings(text: str):
    keys = {"pytest.ini_options": "cache_dir", "ruff": "cache-dir", "mypy": "cache_dir"}
    if tomllib is None:
        # Only simple, single-line literals on 3.10.
        section = ""
        for line in text.splitlines():
            header = re.fullmatch(r"\s*\[tool\.([\w.]+)\]\s*", line)
            if line.lstrip().startswith("["):
                section = header[1] if header else ""
            pair = re.fullmatch(r"""\s*([\w-]+)\s*=\s*["']([^"']+)["']\s*""", line)
            if pair and keys.get(section) == pair[1]:
                yield section, pair[2]
        return
    try:
        data = tomllib.loads(text)
    except (ValueError, RecursionError):
        return
    for section, key in keys.items():
        value = data
        for part in ["tool", *section.split("."), key]:
            value = value.get(part) if isinstance(value, dict) else None
        if isinstance(value, str):
            yield section, value


def producers(root: Path) -> Evidence:
    results: Evidence = {}

    manifests = {name: _read(root / name) for name in ("pyproject.toml", "package.json", "Makefile")}
    digests = {name: hashlib.sha256(text.encode()).hexdigest() for name, text in manifests.items()}

    def add(raw: str, source: str, producer: str, category: str) -> None:
        path = Path(raw)
        if (not path.parts or path.is_absolute() or ".." in path.parts
                or not re.fullmatch(r"[\w./ -]+", raw) or safety.is_protected_path(raw)):
            return
        results.setdefault(path.as_posix(), []).append(
            {"source": source, "producer": producer, "category": category, "sourceSha256": digests[source]}
        )

    for section, path in _python_settings(manifests["pyproject.toml"]):
        add(path, "pyproject.toml", section.split(".")[0], "cache")
    try:
        package = json.loads(manifests["package.json"] or "{}")
    except (ValueError, RecursionError):
        package = {}
    if isinstance(package, dict):
        for section, key, kind in (("jest", "cacheDirectory", "cache"),
                                   ("jest", "coverageDirectory", "evidence"),
                                   ("config", "cacheDir", "cache")):
            config = package.get(section)
            if isinstance(config, dict) and isinstance(config.get(key), str):
                add(config[key].removeprefix("<rootDir>/"), "package.json", section, kind)
    # A target is a hint only if it has a literal recipe and is not phony.
    lines = manifests["Makefile"].splitlines()
    phony = {word for line in lines if line.startswith(".PHONY:")
             for word in line.partition(":")[2].split()}
    for line, recipe in zip(lines, lines[1:]):
        match = re.fullmatch(r"([\w./-]+)\s*:[^=]*", line)
        if match and match[1] not in phony and recipe.startswith("\t"):
            add(match[1], "Makefile", "make", "generated")
    return results


def git_states(paths: list[Path], *, budget: ScanBudget | None = None) -> dict[Path, str]:
    """Batch tracking queries for enclosing repositories and local ignore rules."""
    budget = budget or active_budget()
    index = safety.GitIndex()
    groups = defaultdict(list)
    states = {}
    nearest = {}
    for path in paths:
        checkpoint()
        states[path] = "unknown"
        for repo in index.repositories(path.parent):
            nearest.setdefault(path, repo)
            groups[repo].append(path)
    # Resolve the closest repository first, keeping its ignore rules. Any
    # tracked or unreadable enclosing index is already sufficient to retain
    # the path.
    for repo in sorted(groups, key=lambda path: len(path.parts), reverse=True):
        items = [path for path in groups[repo] if states[path] not in {"tracked", "unverified"}]
        for offset in range(0, len(items), 128):
            batch = items[offset:offset + 128]
            names = {path: path.relative_to(repo).as_posix() for path in batch}
            tracked = index.listing(repo, tuple(names.values()), budget)
            if tracked is None:
                states.update(dict.fromkeys(batch, "unverified"))
                continue
            local = [name for path, name in names.items() if nearest[path] == repo]
            raw = safety._git(repo, "check-ignore", "-z", "--stdin",
                              stdin=b"".join(os.fsencode(name) + b"\0" for name in local),
                              success=(0, 1), budget=budget) if local else None
            ignored = set(raw.split(b"\0")) if raw is not None else set()
            for path, name in names.items():
                try:
                    protected = safety.git_tracked(repo, name, tracked)
                except OSError:
                    states[path] = "unverified"
                    continue
                if protected:
                    states[path] = "tracked"
                elif nearest[path] == repo:
                    if raw is None:
                        states[path] = "unverified"
                    else:
                        states[path] = "ignored" if os.fsencode(name) in ignored else "untracked"
    return states


def describe(path: Path, hints: list[dict[str, str]], state: str,
             source: str | None = None, output_evidence=(), *, kind: str) -> dict[str, Any]:
    evidence = list(hints)
    if source:
        evidence.append({"source": source, "category": profiles.category(path.name),
                         "version": profiles.PROFILE_VERSION})
    category = evidence[0]["category"] if evidence else "unknown"
    if any(item["category"] == "evidence" for item in evidence):
        category = "evidence"
    conflicts = []
    if len({item["category"] for item in evidence}) > 1:
        conflicts.append("category-mismatch")
    if any(row.get("expectedKind", "any") not in ("any", kind) for row in output_evidence):
        conflicts.append("kind-mismatch")
    verified = not conflicts and any(row["source"] == "repro" for row in output_evidence)
    if verified and category == "unknown":
        category = "generated"
    evidence.extend(output_evidence)
    confidence = {"repro": "verified", "observe": "observed", "static-analysis": "inferred"}
    evidence = [{**item, "kind": kind, "confidence": confidence.get(item["source"], "hint")}
                for item in evidence]
    blockers = list(conflicts)
    if category == "evidence":
        blockers.append("retain-evidence")
    if state in {"tracked", "unverified"}:
        blockers.append("git-" + state)
    return {"profileVersion": profiles.PROFILE_VERSION, "category": category,
            "evidenceConflicts": conflicts, "evidenceBlockers": blockers,
            "gitStatus": state, "evidence": evidence, "regenerationVerified": verified}
