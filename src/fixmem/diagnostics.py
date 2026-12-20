"""Read-only classification, explanation and coverage diagnostics."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path
from typing import Any

from . import (
    accounting, audit, cachefile, compose, correlation, patterns, profiles, provenance, safety, storage,
    storage_rules, xdg,
)
from .fileio import checked_path, checked_read, linked
from .inventory import Inventory

PROJECT_MARKERS = (
    ".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod",
    "composer.json", "pom.xml", "build.gradle", "build.gradle.kts", "Makefile",
    "setup.py", "setup.cfg", *compose.FILES,
)


def _has_project_marker(path: Path) -> bool:
    try:
        if storage._has_cache(path):
            return True
    except OSError:
        pass
    for marker in PROJECT_MARKERS:
        try:
            if (path / marker).exists() or (path / marker).is_symlink():
                return True
        except OSError:
            continue
    return False


def find_project_root(path: Path, *, boundary: Path | None = None) -> Path:
    path = Path(path).resolve()
    start = path if path.is_dir() else path.parent
    for ancestor in (start, *start.parents):
        if ancestor == boundary or _has_project_marker(ancestor):
            return ancestor
    return start


def classify_path(path: Path, *, inventory: Inventory | None = None,
                  evidence_reports: correlation.Reports = (),
                  profile_rules: profiles.Rules = (),
                  processes: safety.ProcessSnapshot | None = None) -> dict[str, Any]:
    path = Path(path).absolute()
    try:
        if any(linked(part.lstat()) for part in reversed(path.parents)):
            return {"schema": "fixmem.classification/v1", "path": str(path), "exists": None,
                    "kind": "symlink", "classification": "protected", "regenerable": False,
                    "cleanup": "never", "reason": "symlink-ancestor", "automatic_delete": False}
        info = os.lstat(path)
    except OSError as error:
        return {"schema": "fixmem.classification/v1", "path": str(path), "exists": False,
                "cleanup": "never", "automatic_delete": False,
                "classification": "unknown", "regenerable": False, "reason": str(error)}
    if linked(info):
        return {"schema": "fixmem.classification/v1", "path": str(path), "exists": True,
                "kind": "symlink", "classification": "protected", "regenerable": False,
                "cleanup": "never", "automatic_delete": False,
                "reason": "Symlink target is never classified by link name"}
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        return {"schema": "fixmem.classification/v1", "path": str(path), "exists": True,
                "kind": "special", "classification": "protected", "regenerable": False,
                "cleanup": "never", "automatic_delete": False,
                "reason": "Special files are never sampled"}
    path = Path(os.path.normpath(path))
    xdg_info = xdg.classify_path(path)
    if xdg_info and xdg_info["xdgKind"] != "cache":
        return {
            "schema": "fixmem.classification/v1", "path": str(path), "exists": True,
            "kind": "directory" if stat.S_ISDIR(info.st_mode) else "file",
            "reviewRequired": False, **xdg_info,
        }
    root = find_project_root(path, boundary=inventory.root if inventory else None)
    if inventory is not None:
        inventory.check_project(root)
    relative = path.relative_to(root).as_posix()
    retention = cachefile.retention_reason(root, relative)
    protected = safety.is_protected_path(relative if relative != "." else path.name)
    protection = "protected-path" if protected else compose.inspect(root).reason(path) or retention
    if protection:
        source = "safety" if protected else ".cache" if protection == retention else "compose"
        return {"schema": "fixmem.classification/v1", "path": str(path), "exists": True,
                "kind": "directory" if stat.S_ISDIR(info.st_mode) else "file",
                "classification": "protected", "cleanup": "never", "reason": protection,
                "evidence": [{"source": source, "reason": protection}],
                "regenerable": False, "regenerationVerified": False, "automatic_delete": False}
    hints = provenance.producers(root).get(relative, [])
    related = correlation.correlate(root, evidence_reports, only=relative, inventory=inventory)
    outputs = related.paths.get(relative, ())
    state = provenance.git_states([path]).get(path, "unknown")
    node_kind = "directory" if stat.S_ISDIR(info.st_mode) else "file"
    custom = profiles.matching(relative, node_kind, profile_rules)
    if node_kind == "directory":
        custom.extend(profiles.technology_hints(root).get(relative, []))
    hints.extend(custom)
    known = profiles.identify(relative if relative != "." else path.name, node_kind,
                              tagged=node_kind == "directory" and audit.has_cachedir_tag(path))
    source = known.get("source", "profile") if known else None
    processes = processes or safety.ProcessSnapshot()
    in_use = processes.in_use(path)
    if node_kind == "directory":
        if known:
            result = {
                "kind": "directory", "classification": known["disposition"],
                "cleanup": known["cleanup"], "regenerable": known["disposition"] == "generated",
                "reason": known["reason"],
                "reviewRequired": known["cleanup"] != "after-success" or path.name in audit.REVIEW_DIR_NAMES,
            }
        elif custom:
            result = {"kind": "directory", "classification": "unknown", "cleanup": "never",
                      "regenerable": False, "reason": "A technology profile identifies a possible producer",
                      "reviewRequired": True, "evidenceOnly": True}
        elif hints:
            result = {"kind": "directory", "classification": "generated", "cleanup": "manual",
                      "regenerable": False, "reason": "Configured output, regeneration unverified",
                      "reviewRequired": True}
        else:
            result = {"kind": "directory", "classification": "unknown", "cleanup": "never",
                      "regenerable": False, "reason": "No known cache signature for this directory",
                      "reviewRequired": True}
        if xdg_info and xdg_info["xdgKind"] == "cache" and result["classification"] == "unknown":
            result = {"kind": "directory", **xdg_info}
        result.update({"schema": "fixmem.classification/v1", "path": str(path), "exists": True})
        result.update(provenance.describe(path, hints, state, source, outputs, kind=node_kind))
        result.update(automatic_delete=False, evidenceSummary=related.summary(),
                      open_by_process=in_use, process_visibility=processes.visibility)
        if result["regenerationVerified"]:
            result.update(regenerable=True, reviewRequired=True,
                          reason="Current contents match a supplied isolated reproduction report")
            if result["classification"] == "unknown":
                result.update(classification="generated", cleanup="never")
        elif outputs and result["classification"] == "unknown":
            result["reason"] = "Possible producer identified, regeneration unverified"
        if state in {"tracked", "unverified"} or result["category"] == "evidence":
            result.update(classification="protected", regenerable=False, cleanup="never", reviewRequired=True,
                          reason="Git status or evidence retention requires protection")
        if result["evidenceConflicts"]:
            result.update(classification="protected", regenerable=False, cleanup="never", reviewRequired=True,
                          reason="Conflicting evidence requires review")
        if in_use:
            result.update(classification="protected", regenerable=False, cleanup="never", reviewRequired=True,
                          reason="open-by-process")
        elif in_use is None:
            result["reviewRequired"] = True
        usage = inventory.measure(path) if inventory is not None else None
        if usage is not None:
            result["inventoryGeneration"] = inventory.generation
        result.update(usage if usage is not None else storage.measure_path(path))
        return result
    try:
        header = checked_read(path, 32, info)
    except OSError as error:
        return {"schema": "fixmem.classification/v1", "path": str(path), "exists": None,
                "classification": "protected", "regenerable": False, "automatic_delete": False,
                "cleanup": "never", "reason": f"unreadable or changed file: {error}"}
    kind = storage_rules.file_kind(path, header)
    age_days = max(0.0, (time.time_ns() - info.st_mtime_ns) / 86_400_000_000_000)
    allocated = getattr(info, "st_blocks", 0) * 512
    row = {
        "path": str(path), "kind": kind, "allocated_bytes": allocated,
        "link_count": info.st_nlink, "process_visibility": processes.visibility,
        "open_by_process": in_use, "active_swap": False, "sparse": hasattr(info, "st_blocks") and allocated < info.st_size,
        "age_days": age_days,
    }
    decision = storage_rules.decide_file(row)
    evidence = provenance.describe(path, hints, state, source, outputs, kind=node_kind)
    evidence["evidenceSummary"] = related.summary()
    if custom and not known:
        evidence["evidenceOnly"] = True
    if evidence["evidenceBlockers"]:
        decision.update(decision="protected", rule_id="TRACKED_OR_EVIDENCE",
                        reasons=["Conflicting evidence requires review"] if evidence["evidenceConflicts"] else
                        ["Git status or evidence retention requires protection"],
                        next_step="Retain this file")
    return {
        "schema": "fixmem.classification/v1",
        "path": str(path),
        "exists": True,
        "kind": kind,
        **evidence,
        "classification": decision["decision"],
        "rule_id": decision["rule_id"],
        "process_visibility": row["process_visibility"], "open_by_process": in_use, "age_days": age_days,
        "regenerable": decision["decision"] != "protected" and (
            evidence["regenerationVerified"] or decision["rule_id"] in {"CACHE_REVIEW", "GENERATED_OUTPUT"}),
        "cleanup": "never", "reviewRequired": True,
        "reasons": decision["reasons"],
        "next_step": decision["next_step"],
        "automatic_delete": False,
        "allocated_bytes": allocated, "allocationKnown": hasattr(info, "st_blocks"),
        "logical_bytes": info.st_size,
    }


def _explain_rules(root: Path, relative: str, document: dict[str, Any] | None, inventory: Inventory | None,
                   blocked: list[str], *, regular: bool,
                   processes: safety.ProcessSnapshot) -> tuple[list[dict[str, Any]], str, str]:
    """Keep actual target hits and policy decisions, never a project-sized match list."""
    if document is None:
        return [], "none", "unverified"
    entries = document["entries"]
    names = [entry["pattern"] for entry in entries]
    if any(patterns.unrestricted(name) for name in names):
        blocked.append("unsafe-root-wildcard")
    matching = []
    full = False
    partial = any(patterns.has_literal_parent(name, relative) for name in names)
    visibility = "unverified"
    checks = None
    if regular and relative != "." and any(patterns.matches(name, relative) for name in names):
        opened, hidden = processes.observed
        visibility = processes.visibility
        if hidden:
            blocked.append("open-files-unverified")
        checks = storage.CandidateChecks(root, opened)
    skipped_child = False
    for name, exists, is_link, numbers in patterns.grouped(root, names, inventory, focus=relative):
        rules = [entries[number] for number in sorted(numbers)]
        valid = []
        if exists and not is_link:
            valid = [entry for entry in rules if cachefile.kinds_match(root / name, [entry])]
        if name == relative:
            matching = valid
            full |= bool(valid)
            if checks is not None:
                reason, _ = checks.check(name, rules)
                if reason:
                    blocked.append(reason)
        elif relative.startswith(name + "/"):
            full |= bool(valid)
        elif relative == "." or name.startswith(relative + "/"):
            partial |= bool(valid)
            if checks is not None and not skipped_child:
                reason, _ = checks.check(name, rules)
                skipped_child = bool(reason)
    if skipped_child:
        blocked.append("contains-skipped-path")
    return matching, "full" if full else "partial" if partial else "none", visibility


def explain_path(path: Path, *, inventory: Inventory | None = None,
                 evidence_reports: correlation.Reports = (),
                 profile_rules: profiles.Rules = ()) -> dict[str, Any]:
    target = Path(path).absolute()
    processes = safety.ProcessSnapshot()
    classification = classify_path(target, inventory=inventory, evidence_reports=evidence_reports,
                                   profile_rules=profile_rules, processes=processes)
    if classification.get("reason") == "symlink-ancestor":
        return {"schema": "fixmem.path-explanation/v1", "path": str(target),
                "projectRoot": None, "relativePath": None, "cacheFile": None, "declared": False,
                "matchingEntries": [], "coverage": "none", "discovered": [],
                "classification": classification,
                "safety": {"blocked": True, "reasons": ["symlink-ancestor"], "processVisibility": "unverified"},
                "usage": None, "removableByClean": False, "read_only": True}
    is_link = classification.get("kind") == "symlink"
    regular = bool(classification.get("exists")) and not is_link and classification.get("kind") != "special"
    target = Path(os.path.normpath(target))
    root = find_project_root(target.parent if is_link else target,
                             boundary=inventory.root if inventory else None)
    if target == root:
        relative = "."
    else:
        try:
            relative = target.relative_to(root).as_posix()
        except ValueError:
            relative = target.name
            root = target if target.is_dir() else target.parent
    validation, document, _ = cachefile.validated_snapshot(root)
    cache_file = Path(validation["file"])
    blocked: list[str] = []
    matching, coverage, visibility = _explain_rules(
        root, relative, document, inventory, blocked, regular=regular, processes=processes
    )
    if "open_by_process" in classification:
        visibility = processes.visibility
        if classification["open_by_process"]:
            blocked.append("open-by-process")
        if visibility != "complete":
            blocked.append("open-files-unverified")
    discovered = []
    if is_link:
        blocked.append("symlink")
    elif regular:
        try:
            discovered = audit.discover_cache_candidates(
                root, inventory=inventory, evidence_reports=evidence_reports,
                profile_rules=profile_rules, focus=relative,
            )
        except OSError:
            blocked.append("discovery-incomplete")
        if not matching:
            if relative != "." and safety.is_protected_path(relative):
                blocked.append("protected-path")
            if reason := xdg.retention_reason(target):
                blocked.append(reason)
            if relative != "." and safety.GitIndex().tracks(target):
                blocked.append("git-tracked")
            content = safety.content_problem(target)
            if content:
                blocked.append(content)
            disk = safety.DiskImages(root).problem(target)
            if disk:
                blocked.append(disk)
    usage = None
    if regular:
        fields = accounting.Usage().report()
        if fields.keys() <= classification.keys():
            usage = {key: classification[key] for key in fields}
        else:
            usage = inventory.measure(target) if inventory is not None else None
            if usage is None:
                usage = storage.measure_path(target)
    if classification.get("reason") in {"compose-bind", "compose-unverified", "retained-declaration",
                                         "invalid-declaration"}:
        blocked.append(classification["reason"])
    if classification.get("kind") == "special":
        blocked.append("special-file")
    if not storage._HAS_DIR_FD:
        blocked.append("cleanup-backend-unsupported")
    if document:
        retention = cachefile.retention_reason(root, relative, include_manual=False)
        if retention:
            blocked.append(retention)
    declared = bool(matching)
    return {
        "schema": "fixmem.path-explanation/v1",
        "path": str(target),
        "projectRoot": str(root),
        "relativePath": relative,
        "cacheFile": {"path": str(cache_file), "valid": validation["passed"],
                      "findings": validation.get("findings", [])},
        "declared": declared,
        "matchingEntries": matching,
        "coverage": coverage,
        "discovered": discovered,
        "classification": classification,
        "safety": {"blocked": bool(blocked), "reasons": sorted(set(blocked)),
                   "processVisibility": visibility},
        "usage": usage,
        "removableByClean": declared and not blocked and visibility == "complete",
        "read_only": True,
    }


def _project_coverage(report: dict[str, Any]) -> dict[str, Any]:
    summary = report.get("summary", {})
    discovered = int(summary.get("discovered", 0))
    declared = int(summary.get("declared", 0))
    undeclared = int(summary.get("undeclared", 0))
    percent = round(100.0 * declared / discovered, 1) if discovered else 100.0
    return {
        "root": report["root"],
        "cacheFile": report["cacheFile"],
        "declaredPatterns": len(report.get("declaredPatterns", [])),
        "discovered": discovered,
        "declared": declared,
        "undeclared": undeclared,
        "coveragePercent": percent,
        "dangerousRules": report.get("dangerousRules", []),
        "undeclaredOwnedAllocatedBytes": summary.get("undeclaredOwnedAllocatedBytes", 0),
        "semanticPassed": report.get("semantic", {}).get("passed", True),
    }


def cache_coverage(path: Path, *, recursive: bool = False, max_depth: int = 4,
                   include_nested: bool = False, inventory: Inventory | None = None) -> dict[str, Any]:
    root = Path(path).resolve()
    report = audit.audit_workspace(root, max_depth=max_depth, recursive=recursive,
                                    include_nested=include_nested, inventory=inventory)
    if report.get("schema") != "fixmem.workspace-cache-audit/v1":
        return {"schema": "fixmem.cache-coverage/v1", "root": str(root),
                "projects": [_project_coverage(report)], "projectCount": 1, "read_only": True}
    projects = [_project_coverage(item) for item in report.get("projects", [])]
    return {
        "schema": "fixmem.cache-coverage/v1",
        "root": str(root),
        "projects": projects,
        "projectCount": len(projects),
        "summary": {
            "projects": len(projects),
            "discovered": sum(item["discovered"] for item in projects),
            "declared": sum(item["declared"] for item in projects),
            "undeclared": sum(item["undeclared"] for item in projects),
            "missingCacheFile": sum(1 for item in projects if not item["cacheFile"]["exists"]),
            "dangerousRules": sum(len(item["dangerousRules"]) for item in projects),
        },
        "read_only": True,
    }


def verify_cache(path: Path, *, recursive: bool = False, max_depth: int = 4) -> dict[str, Any]:
    try:
        root = checked_path(path)
    except (OSError, ValueError):
        return cachefile.validate_path(Path(path).absolute())
    if recursive and root.name not in cachefile.DECLARATION_NAMES and root.is_dir() and not storage._has_cache(root):
        projects = storage.discover_projects(root, max_depth=max_depth, require_cache=True)
        results = []
        for project in projects:
            validation = cachefile.validate_path(project)
            if validation["passed"]:
                report = audit.audit_project(project)
                risky = report.get("dangerousRules", [])
                findings = [{"code": "CACHE-SEMANTIC-001", "severity": "error",
                             "message": f"dangerous rule {item['pattern']}: {item['reason']}",
                             "path": str(cachefile.declaration_path(project))} for item in risky]
                validation = {**validation, "passed": not findings,
                              "findings": validation.get("findings", []) + findings}
            results.append(validation)
        payload = {"schema": "fixmem.workspace-cache-verification/v1", "root": str(root),
                   "passed": all(item["passed"] for item in results) if results else True,
                   "projectCount": len(results), "projects": results, "read_only": True}
        return payload
    validation = cachefile.validate_path(root)
    if validation["passed"]:
        project = root if root.is_dir() and root.name not in cachefile.DECLARATION_NAMES else root.parent
        report = audit.audit_project(project)
        risky = report.get("dangerousRules", [])
        if risky:
            findings = [{"code": "CACHE-SEMANTIC-001", "severity": "error",
                         "message": f"dangerous rule {item['pattern']}: {item['reason']}",
                         "path": str(cachefile.declaration_path(project))} for item in risky]
            validation = {**validation, "passed": False,
                          "findings": validation.get("findings", []) + findings}
    return validation
