"""Discover likely cache paths not declared in a project's .cache file."""

from __future__ import annotations

import os
import stat
from bisect import insort
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import accounting, cachefile, compose, correlation, profiles, provenance, safety, storage
from .fileio import UNCHECKED, checked_path, linked as is_linked, regular_header, walk_live
from .patterns import grouped_with_kind, has_literal_parent, matches, related as related_path, suggestion, unrestricted
from .inventory import Inventory
from .profiles import KNOWN_DIRS as KNOWN_DIRS, KNOWN_FILES as KNOWN_FILES, SPECIAL_PATHS as SPECIAL_PATHS

SCHEMA = "fixmem.cache-audit/v1"

CACHEDIR_TAG_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"
_FILE_SUFFIXES = (".pyc", ".pyo", ".egg-info")


def has_cachedir_tag(directory: Path) -> bool:
    tag = Path(directory) / "CACHEDIR.TAG"
    return regular_header(tag, len(CACHEDIR_TAG_SIGNATURE)) == CACHEDIR_TAG_SIGNATURE


SKIP_DIRS = {
    ".cache", ".cache.json", ".fixmem", ".ssh", ".gnupg", ".git", ".hg", ".svn", ".venv", "venv", "env", ".worktrees", ".subactor",
    "inputs", "heyasa-candidates", "heyasa-lab-images", "runs", "work",
    "project", ".planfile", ".koru", ".idea", ".benchmarks", ".github", ".vscode",
}


def declaration_coverage(path: str, declared_paths: set[str], patterns: list[str]) -> str:
    if path in declared_paths or any(parent.as_posix() in declared_paths for parent in Path(path).parents):
        return "full"
    prefix = path.rstrip("/") + "/"
    if any(item.startswith(prefix) for item in declared_paths) or any(
        has_literal_parent(pattern, path) for pattern in patterns
    ):
        return "partial"
    return "none"


def _configured(relative: str, kind: str) -> dict[str, Any]:
    return {"path": relative, "suggestedPattern": suggestion(relative), "kind": kind,
            "disposition": "generated", "cleanup": "manual", "confidence": "low",
            "source": "manifest",
            "reason": "Project configuration names this output. Verify regeneration before cleanup."}


def discover_cache_candidates(root: Path, *, include_hidden: bool = True,
                              inventory: Inventory | None = None,
                              evidence_reports: correlation.Reports = (),
                              profile_rules: profiles.Rules = (), focus: str | None = None) -> list[dict[str, Any]]:
    """Walk a project and attach current evidence without approving removal."""
    root = Path(root).resolve()
    related = correlation.correlate(root, evidence_reports, inventory=inventory)
    return _discover(root, include_hidden, inventory, related, profile_rules, focus=focus)


def _discovery_tree(root: Path, inventory: Inventory | None, focus: str | None, file_suffixes: tuple[str, ...]):
    """Offer the path to one target for pruning, then enumerate its subtree."""
    current = root
    if focus is not None:
        target = Path(focus)
        if target.is_absolute() or ".." in target.parts:
            raise ValueError("focus must stay inside the project")
        for name in target.parts:
            path = current / name
            try:
                info = path.lstat()
            except (FileNotFoundError, NotADirectoryError):
                return
            if is_linked(info):
                return
            if not stat.S_ISDIR(info.st_mode):
                yield current, [], [name]
                return
            descend = [name]
            yield current, descend, []
            if not descend:
                return
            current = path
    if inventory is None:
        yield from walk_live(current)
    else:
        yield from inventory.walk(current, file_suffixes=file_suffixes)


def _discover(root: Path, include_hidden: bool, inventory: Inventory | None,
              related: correlation.Correlation, profile_rules: profiles.Rules,
              nested_roots: frozenset[Path] = frozenset(), *, focus: str | None = None) -> list[dict[str, Any]]:
    hints = provenance.producers(root)
    technologies = profiles.technology_hints(root)
    recognized_hidden = {part.as_posix() for name in (*technologies, *hints)
                         for part in (Path(name), *Path(name).parents) if part.name.startswith(".")}
    candidates: list[dict[str, Any]] = []
    ancestors = {parent.as_posix() for name in related.paths for parent in Path(name).parents}
    boundaries: set[str] = set()

    def consider(relative: str, kind: str, tagged: bool = False) -> bool:
        signal = profiles.identify(relative, kind, tagged=tagged)
        rules = profiles.matching(relative, kind, profile_rules)
        if kind == "directory":
            rules.extend(technologies.get(relative, []))
        if rules:
            hints.setdefault(relative, []).extend(rules)
        if signal is not None:
            workspace = Path(relative).name == "work" and not tagged
            if workspace and (relative in ancestors or relative in related.paths or profile_rules):
                return False
            candidates.append({"path": relative, "kind": kind, **signal,
                               "suggestedPattern": suggestion(relative, children=workspace),
                               "confidence": "low" if workspace else "high"})
        elif relative in hints:
            candidate = _configured(relative, kind)
            if rules:
                candidate.update(source="technology-profile", evidenceOnly=True,
                                 disposition="evidence", cleanup="never",
                                 reason="A supplied profile names this output. Verify the producer and recovery.")
            candidates.append(candidate)
        else:
            return False
        return True

    # Configured outputs can have arbitrary names. The SQL suffix filter
    # is only a superset of the built-in checks performed below.
    suffixes = () if hints or profile_rules else (*KNOWN_FILES, *_FILE_SUFFIXES)
    tree = _discovery_tree(root, inventory, focus, suffixes)
    for current, dirs, files in tree:
        current_path = Path(current)
        parent = current_path.relative_to(root).as_posix()
        prefix = "" if parent == "." else parent + "/"
        keep: list[str] = []
        for name in sorted(dirs):
            path = current_path / name
            if (name in SKIP_DIRS and name != "work") or safety.protected_name(name) or path.is_symlink():
                continue
            relative = prefix + name
            if path in nested_roots or storage._has_cache(path) or safety.has_git_repository_marker(path):
                boundaries.add(relative)
                continue
            tagged = has_cachedir_tag(path)
            if (not include_hidden and name.startswith(".") and name not in KNOWN_DIRS
                    and relative not in recognized_hidden and not tagged):
                continue
            if not consider(relative, "directory", tagged) and (name != "work" or profile_rules):
                keep.append(name)
        dirs[:] = keep
        for name in files:
            relative = prefix + name
            if (not profile_rules and name not in KNOWN_FILES and not name.endswith(_FILE_SUFFIXES)
                    and relative not in hints):
                continue
            path = current_path / name
            if safety.protected_name(name) or path.is_symlink() or not path.is_file():
                continue
            consider(relative, "file")
    # Collapse exact/nested duplicates and keep deterministic order.
    unique: dict[str, dict[str, Any]] = {}
    for item in sorted(candidates, key=lambda row: (len(Path(row["path"]).parts), row["path"])):
        if item["path"] in unique:
            continue
        if any(parent.as_posix() in unique for parent in Path(item["path"]).parents):
            continue
        unique[item["path"]] = item
    for name in sorted(related.paths):
        if focus != "." and not related_path(name, focus):
            continue
        if name in unique or any(p.as_posix() in boundaries for p in (Path(name), *Path(name).parents)):
            continue
        if not include_hidden and any(part.startswith(".") for part in Path(name).parts):
            continue
        if name in ancestors and all(row["source"] == "observe" for row in related.paths[name]):
            continue  # Creating an enclosing directory does not establish a producer for the tree.
        if any(parent.as_posix() in unique and not unique[parent.as_posix()].get("evidenceOnly")
               for parent in Path(name).parents):
            continue
        unique[name] = {
            "path": name, "suggestedPattern": suggestion(name), "kind": related.kinds[name],
            "disposition": "evidence", "cleanup": "never", "confidence": "low",
            "source": "output-evidence", "evidenceOnly": True,
            "reason": "Output mentioned by a supplied report. Retain until explicitly reviewed.",
        }
    states = provenance.git_states([root / name for name in unique],
                                   budget=inventory.budget if inventory else None)
    for name, item in unique.items():
        path = root / name
        source = None if item.get("source") in {"manifest", "output-evidence", "technology-profile"} else item.get("source", "profile")
        item.update(provenance.describe(path, hints.get(name, []), states.get(path, "unknown"),
                                        source, related.paths.get(name, ()), kind=item["kind"]))
        if item["category"] == "evidence" or item["evidenceConflicts"]:
            item.update(disposition="evidence", cleanup="never")
    return list(unique.values())


def dangerous_rules(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flag broad or unsafe declarations that need semantic review."""
    findings: list[dict[str, Any]] = []
    risky_exact = {
        "work": "Broad work directory can hold unfinished work, VMs or evidence",
        "work/*": "work/* treats every item under work/ as disposable without checking contents",
        "*": "Root wildcard can match source, secrets and protected data",
        "**": "Recursive wildcard can match source, secrets and protected data",
        "build": "build/ may contain release artifacts or unique outputs; verify contents",
        "dist": "dist/ may contain release artifacts; verify contents",
        "node_modules": "node_modules is a dependency tree; verify package manager recovery",
        "target": "target/ is a build output tree; verify no unique artifacts",
        ".venv": "Virtual environment may contain local editable state; verify recovery",
        "venv": "Virtual environment may contain local editable state; verify recovery",
        "*.egg-info": "Egg metadata may be part of a source distribution; verify",
        "**/*.egg-info": "Egg metadata may be part of a source distribution; verify",
    }
    for entry in entries:
        pattern = entry.get("pattern", "")
        reason = risky_exact.get(pattern)
        if reason is None:
            if unrestricted(pattern):
                reason = "Unrestricted wildcard can match source, secrets and protected data"
            elif "/" in pattern and unrestricted(pattern.partition("/")[2]):
                reason = "Top-level wildcard treats every child as disposable"
        if reason:
            findings.append({
                "pattern": pattern,
                "severity": "review",
                "reason": reason,
                "entry": entry,
            })
    return findings


REVIEW_DIR_NAMES = {
    "build", "dist", "node_modules", "target", ".venv", "venv", ".tox",
    ".nox", ".next", ".nuxt", ".turbo", ".eggs", "work",
}


def review_reason(candidate: dict[str, Any]) -> str | None:
    path = str(candidate.get("path", ""))
    pattern = str(candidate.get("suggestedPattern", ""))
    name = Path(path).name
    if candidate.get("evidenceConflicts"):
        return "Conflicting evidence requires review"
    if candidate.get("evidenceOnly"):
        return "Producer evidence alone does not authorize a declaration or cleanup"
    if candidate.get("gitStatus") == "unverified":
        return "Git status could not be verified"
    if candidate.get("gitStatus") == "tracked":
        return "Git tracks this path or its contents"
    if candidate.get("category") == "evidence":
        return "Evidence may need to be retained"
    if candidate.get("coverage") == "partial":
        return "Only descendants are declared. Review before widening coverage."
    if candidate.get("source") == "cachedir-tag":
        return "CACHEDIR.TAG declares cache; verify the owning application can recreate it before writing"
    if candidate.get("cleanup") == "manual":
        return "Manual output requires review before adding a declaration"
    if candidate.get("confidence") == "low":
        return "low-confidence discovery heuristic"
    if name in REVIEW_DIR_NAMES or name.endswith(".egg-info"):
        return f"{name} may contain unique data or requires dependency recovery; review before writing"
    rules = dangerous_rules([{"pattern": pattern}])
    if rules:
        return rules[0]["reason"]
    return None


def valid_match(root: Path, match: dict[str, Any]) -> bool:
    path = root / match["path"]
    try:
        return (not match["is_symlink"] and checked_path(path) == path
                and cachefile.kinds_match(path, [match["entry"]]))
    except (OSError, ValueError):
        return False


def _sample(paths: list[str], relative: str, limit: int) -> None:
    if len(paths) < limit or relative < paths[-1]:
        insort(paths, relative)
        if len(paths) > limit:
            paths.pop()


def _check_matches(root: Path, document: dict[str, Any], inventory: Inventory | None, candidates: set[str]):
    """Stream valid matches. Only candidate coverage and bounded examples survive the walk."""
    rules = {entry["pattern"]: entry for entry in document["entries"]}
    patterns = list(rules)
    checks = {name: {"pattern": name, "matches": 0, "invalid": [], "invalidCount": 0,
                     "exclusiveMatches": 0, "exclusiveExamples": []} for name in rules}
    hits: set[str] = set()
    prefixes = {parent.as_posix() for name in candidates for parent in Path(name).parents}
    relevant = candidates | prefixes
    descendants: dict[str, set[tuple[str, str]]] = {}
    overlaps: dict[tuple[str, str], dict[str, Any]] = {}
    root_prefix = os.path.join(root, "")

    @lru_cache(maxsize=256)
    def ancestors(directory: str):
        policies = set()
        above = []
        while directory:
            if directory in candidates:
                above.append(directory)
            # Every ancestor of a real, non-linked match is a directory.
            policies.update(name for name, rule in rules.items()
                            if rule["kind"] != "file" and matches(name, directory))
            directory = directory.rpartition("/")[0]
        return policies, above

    for relative, exists, linked, numbers, stored_kind in grouped_with_kind(root, patterns, inventory):
        # Inventory.children checks its budget and the directory's identity
        # around each listing. Only live and literal matches need a new stat.
        if inventory is not None and stored_kind is None:
            inventory.check_budget(boundary=False)
        kind = stored_kind if stored_kind in ("directory", "file") else None
        if stored_kind is None and exists and not linked:
            try:
                info = os.lstat(root_prefix + relative)
                if not is_linked(info):
                    if stat.S_ISDIR(info.st_mode):
                        kind = "directory"
                    elif stat.S_ISREG(info.st_mode):
                        kind = "file"
            except OSError:
                pass
        names = set()
        for number in numbers:
            name = patterns[number]
            check = checks[name]
            check["matches"] += 1
            if kind is None or rules[name]["kind"] not in ("any", kind):
                check["invalidCount"] += 1
                _sample(check["invalid"], relative, 64)
            else:
                names.add(name)
        if not names:
            continue
        if relative in relevant:
            hits.add(relative)
        enclosing, above = (ancestors(relative.rpartition("/")[0])
                            if candidates or len(rules) > 1 else (set(), []))
        for name in names:
            others = (enclosing | names) - {name}
            if not others:
                checks[name]["exclusiveMatches"] += 1
                _sample(checks[name]["exclusiveExamples"], relative, 3)
            for candidate in above:
                descendants.setdefault(candidate, set()).add((rules[name]["disposition"], rules[name]["cleanup"]))
            for other in others:
                pair = overlaps.setdefault((name, other), {"count": 0, "examples": []})
                pair["count"] += 1
                _sample(pair["examples"], relative, 3)
    issues = []
    for (name, other), pair in sorted(overlaps.items()):
        inverse = overlaps.get((other, name))
        # Prefer the direction in which the narrower rule is fully redundant.
        if inverse and (checks[name]["matches"], name) > (checks[other]["matches"], other):
            continue
        if any(rules[name][key] != rules[other][key] for key in ("cleanup", "disposition")):
            kind = "conflict"
        elif pair["count"] == checks[name]["matches"]:
            kind = "redundant"
        else:
            kind = "overlap"
        issues.append({"type": kind, "pattern": name, "otherPattern": other, **pair})
    return hits, descendants, list(checks.values()), issues


def audit_project(root: Path, *, include_hidden: bool = True,
                  inventory: Inventory | None = None, evidence_reports: correlation.Reports = (),
                  analyze: bool = False, profile_rules: profiles.Rules = (),
                  nested_roots: frozenset[Path] = frozenset()) -> dict[str, Any]:
    report = _project_findings(Path(root).resolve(), include_hidden, inventory, evidence_reports, analyze,
                               profile_rules, nested_roots)
    _measure_undeclared([report], inventory)
    return report


def _measure_undeclared(reports, inventory):
    targets = {Path(report["root"]): [Path(report["root"]) / item["path"] for item in report["undeclared"]]
               for report in reports}
    measured = accounting.measure(targets, inventory=inventory)
    for report in reports:
        root = Path(report["root"])
        for item in report["undeclared"]:
            item.update(measured.paths[root / item["path"]].report())
            if inventory is not None:
                item["inventoryGeneration"] = inventory.generation
        report["summary"].update(undeclaredOwnedAllocatedBytes=measured.projects[root].owned_allocated_bytes,
                                 undeclaredUsage=measured.projects[root].report())
    return measured.total


def _project_findings(root, include_hidden, inventory, evidence_reports, analyze, profile_rules,
                      nested_roots=frozenset()):
    if inventory is not None:
        inventory.check_project(root)
    if analyze:
        from .analysis import analyze_project
        analysis = analyze_project(root, inventory=inventory, nested_roots=nested_roots,
                                   include_hidden=include_hidden)
        evidence_reports = (*evidence_reports, analysis)
    related = correlation.correlate(root, evidence_reports, inventory=inventory)
    cache_status, document, revision = cachefile.validated_snapshot(root)
    path = Path(cache_status["file"])
    occupied = cachefile.declaration_present(root)
    conflict = any(item["code"] == cachefile.DeclarationDirectory.code for item in cache_status["findings"])
    patterns: list[str] = []
    checks = []
    issues = []
    declared_paths: set[str] = set()
    descendants = {}
    candidates = _discover(root, include_hidden, inventory, related, profile_rules, nested_roots)
    if document is not None:
        patterns = [entry["pattern"] for entry in document["entries"]]
        declared_paths, descendants, checks, issues = _check_matches(
            root, document, inventory, {candidate["path"] for candidate in candidates}
        )
    if inventory is not None:
        inventory.check_budget()
    mounts = compose.inspect(root)
    discovered = []
    for candidate in candidates:
        if inventory is not None:
            inventory.check_budget(boundary=False)
        candidate = dict(candidate)
        name = candidate["path"]
        candidate["declared"] = name in declared_paths or any(
            part.as_posix() in declared_paths for part in Path(name).parents
        )
        policy = (candidate["disposition"], candidate["cleanup"])
        below = descendants.get(name, set())
        if not candidate["declared"] and document:
            for entry in document["entries"]:
                if has_literal_parent(entry["pattern"], name):
                    below.add((entry["disposition"], entry["cleanup"]))
        candidate["coverage"] = "full" if candidate["declared"] else "partial" if below else "none"
        candidate["suggestedEntry"] = {
            "pattern": candidate["suggestedPattern"],
            "kind": candidate["kind"],
            "disposition": candidate["disposition"],
            "cleanup": candidate["cleanup"],
            "reason": candidate["reason"],
        }
        if candidate.get("evidenceOnly") or candidate["evidenceConflicts"] or candidate["suggestedPattern"] is None:
            candidate["suggestedEntry"] = None
        protection = mounts.reason(root / candidate["path"])
        if protection:
            candidate["protection"] = protection
            candidate["evidence"].append({"source": "compose", "reason": protection})
        elif candidate["suggestedPattern"] is None:
            protection = "unrepresentable-path"
            candidate["protection"] = protection
        elif not candidate["declared"] and below - {policy}:
            protection = "conflicting-descendant-policy"
            candidate["protection"] = protection
            candidate["evidence"].append({"source": ".cache", "reason": protection})
        reason = protection or review_reason(candidate)
        if occupied and not cache_status["passed"]:
            reason = "Directory occupies declaration path" if conflict else "Invalid declaration"
        if not candidate["declared"] and candidate["suggestedPattern"] in patterns:
            reason = "Existing declaration needs manual review"
        candidate["reviewRequired"] = reason is not None
        candidate["reviewReason"] = reason
        candidate["safeToWrite"] = reason is None
        discovered.append(candidate)
    undeclared = [item for item in discovered if not item["declared"]]
    entries_for_rules = document["entries"] if document else []
    risky = dangerous_rules(entries_for_rules)
    for issue in issues:
        if issue["type"] == "conflict":
            risky.append({**issue, "severity": "error",
                          "reason": f"Conflicting lifecycle policy with {issue['otherPattern']}"})
    for check in checks:
        if check["invalid"]:
            risky.append({"pattern": check["pattern"], "severity": "error",
                          "reason": "Linked, special or wrong-kind matches", "paths": check["invalid"]})
    return {
        "schema": SCHEMA,
        "root": str(root),
        "complete": not analyze or analysis["complete"],
        "cacheFile": {
            "path": str(path), "exists": occupied,
            "sha256": revision,
            "directoryConflict": conflict,
            "valid": cache_status["passed"], "findings": cache_status.get("findings", []),
        },
        "compose": mounts.report(root),
        "evidenceSummary": related.summary(),
        **({"analysis": {name: analysis[name] for name in
                         ("complete", "errors", "exclusions", "filesScanned", "stoppedReason", "summary")}}
           if analyze else {}),
        "declaredPatterns": patterns,
        "declarationChecks": checks,
        "declarationIssues": issues,
        "unmatchedPatterns": [check["pattern"] for check in checks if not check["matches"]],
        "discovered": discovered,
        "undeclared": undeclared,
        "dangerousRules": risky,
        "semantic": {
            "passed": cache_status["passed"] and not risky,
            "dangerousRules": len(risky),
        },
        "summary": {
            "discovered": len(discovered),
            "declared": len(discovered) - len(undeclared),
            "undeclared": len(undeclared),
            "dangerousRules": len(risky),
        },
        "read_only": True,
    }


def write_cache_suggestions(root: Path, *, project: str | None = None,
                             include_review: bool = False,
                             nested_roots: frozenset[Path] = frozenset(),
                             expected_sha256=UNCHECKED, expected_diff=None, expected_file=None,
                             include_hidden: bool = True) -> dict[str, Any]:
    root = checked_path(root, allow_missing=True)
    with cachefile.declaration_lock(root):
        report = audit_project(root, nested_roots=nested_roots, include_hidden=include_hidden)
        state = report["cacheFile"]
        if state["directoryConflict"]:
            raise cachefile.DeclarationDirectory(root / ".cache")
        if state["exists"] and not state["valid"]:
            raise ValueError("existing .cache is invalid, fix it before merging suggestions")
        if (expected_file is not None and expected_file != state["path"]
                or expected_sha256 is not UNCHECKED and expected_sha256 != state["sha256"]):
            raise ValueError(f"declaration changed after preview: {root / '.cache'}")
        preview = preview_suggestions(report, include_review=include_review)
        if expected_diff is not None and expected_diff != preview["diff"]:
            raise ValueError(f"suggestions changed after preview: {root}")
        entries = preview["diff"]["added"]
        document = cachefile._write_locked(root, entries, project=project, merge=state["valid"],
                                            expected_sha256=state["sha256"])
        return {
            "schema": "fixmem.cache-write/v1", "root": str(root), "file": str(cachefile.declaration_path(root)),
            "added": len(entries), "entries": len(document["entries"]), "addedEntries": entries,
            **preview,
        }


def preview_suggestions(report: dict[str, Any], *, include_review: bool = False) -> dict[str, Any]:
    """Use the same eligibility checks for a read-only diff and a locked update."""
    root = Path(report["root"])
    state = report["cacheFile"]
    entries = []
    skipped_review = []
    preview = {"baseSha256": state["sha256"], "baseFile": state["path"], "diff": {"added": entries, "removed": []},
               "skippedReview": skipped_review}
    if state["exists"] and not state["valid"]:
        return preview
    seen: set[str] = set()
    for item in report["undeclared"]:
        if item.get("evidenceOnly"):
            continue
        if item["suggestedEntry"] is None:
            skipped_review.append({"path": item["path"], "pattern": None, "reason": item["reviewReason"]})
            continue
        entry = dict(item["suggestedEntry"])
        if entry["pattern"] in seen:
            continue
        if (item.get("protection") or item.get("gitStatus") in {"tracked", "unverified"}
                or entry["pattern"] in report["declaredPatterns"]
                or (item.get("reviewRequired") and not include_review)):
            skipped_review.append({"pattern": entry["pattern"], "reason": item.get("reviewReason")})
            continue
        target = root / item["path"]
        if entry["disposition"] in {"generated", "temporary"}:
            problem = safety.content_problem(
                target, allow_databases=safety.is_tool_cache(target, entry["disposition"])
            )
            if problem:
                skipped_review.append({"pattern": entry["pattern"], "reason": problem})
                continue
        seen.add(entry["pattern"])
        entries.append(entry)
    return preview


def audit_workspace(root: Path, *, max_depth: int = 4, recursive: bool = False,
                    include_nested: bool = False, include_hidden: bool = True,
                    inventory: Inventory | None = None, evidence_reports: correlation.Reports = (),
                    analyze: bool = False, profile_rules: profiles.Rules = ()) -> dict[str, Any]:
    root = Path(root).resolve()

    if not include_nested and storage._has_cache(root):
        return audit_project(root, include_hidden=include_hidden, inventory=inventory,
                             evidence_reports=evidence_reports, analyze=analyze, profile_rules=profile_rules)
    projects = storage.discover_projects(root, max_depth=max_depth, require_cache=not recursive,
                                         include_nested=include_nested, inventory=inventory)
    nested_roots = frozenset(projects)
    results = [_project_findings(project, include_hidden, inventory, evidence_reports, analyze,
                                 profile_rules, nested_roots) for project in projects]
    totals = _measure_undeclared(results, inventory)
    return {
        "schema": "fixmem.workspace-cache-audit/v1",
        "root": str(root),
        "complete": all(item["complete"] for item in results),
        "passed": all(item["complete"] and item["semantic"]["passed"] for item in results),
        "projects": results,
        "projectCount": len(results),
        "summary": {
            "projects": len(results),
            "missingCacheFile": sum(1 for item in results if not item["cacheFile"]["exists"]),
            "undeclared": sum(item["summary"]["undeclared"] for item in results),
            "dangerousRules": sum(item["summary"]["dangerousRules"] for item in results),
            "undeclaredOwnedAllocatedBytes": totals.owned_allocated_bytes,
            "undeclaredUsage": totals.report(),
        },
        "read_only": True,
    }
