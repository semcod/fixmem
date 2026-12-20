"""Recheck a reviewed optimizer selection against live cleanup plans."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from . import mounts, optimize, regeneration, safety, storage

PLAN_BYTES = 8 << 20
Record = dict[str, Any]


def _group(root: Path, report: Record, expected: str | None, scope: Record) -> dict[Path, list[Record]]:
    if (report.get("schema") != "fixmem.optimize-plan/v1" or report.get("complete") is not True
            or report.get("readOnly") is not True or report.get("dryRun") is not True):
        raise ValueError("expected a complete read-only optimization plan")
    digest = optimize.plan_id(report)
    if report.get("planId") != digest or (expected is not None and expected != digest):
        raise ValueError("optimization planId mismatch")
    if any(report.get(key) != value or type(report.get(key)) is not type(value) for key, value in scope.items()):
        raise ValueError("optimization root or safety options changed")
    if report.get("targetAchieved") is not True or report.get("achievable") is not True:
        raise ValueError("optimization cannot achieve its target")
    if type(report.get("requireOfflineRepro", False)) is not bool:
        raise ValueError("invalid offline regeneration policy")
    selected = report.get("selected")
    if (not isinstance(selected, list) or type(report.get("selectedCount")) is not int
            or report["selectedCount"] != len(selected)):
        raise ValueError("invalid optimization selection")
    projects = {str(path): path for path in optimize.projects_for(root, scope["maxDepth"])}
    grouped: dict[Path, list[Record]] = {}
    seen = set()
    total = 0
    for row in selected:
        if (not isinstance(row, dict) or not isinstance(row.get("projectRoot"), str)
                or not isinstance(row.get("path"), str) or type(row.get("reclaimBytes")) is not int
                or row["reclaimBytes"] <= 0):
            raise ValueError("invalid optimization operation")
        project = projects.get(row["projectRoot"])
        path = Path(row["path"])
        if (project is None or not path.parts or path.is_absolute() or ".." in path.parts
                or path.as_posix() != row["path"] or row.get("absolutePath") != str(project / path)):
            raise ValueError("optimization operation outside the current project scope")
        if project / path in seen:
            raise ValueError("duplicate optimization operation")
        if report.get("requireOfflineRepro") and row.get("regenerationCostSource") != "measured":
            raise ValueError("offline regeneration required for every selected path")
        seen.add(project / path)
        grouped.setdefault(project, []).append(row)
        total += row["reclaimBytes"]
    if (total != report.get("selectedReclaimBytes") or type(report.get("neededBytes")) is not int
            or not 0 <= report["neededBytes"] <= total or bool(selected) != bool(report["neededBytes"])):
        raise ValueError("inconsistent optimization totals")
    return grouped


def _validate(root: Path, grouped: dict[Path, list[Record]], report: Record,
              *, include_manual: bool, allow_hidden_processes: bool,
              image_roots: Sequence[Path]) -> dict[Path, Record]:
    table = mounts.snapshot()
    filesystem = {"device": root.stat().st_dev, "mountId": mounts.identity(root, table)}
    if filesystem != report.get("targetFilesystem"):
        raise ValueError("optimization target filesystem changed")
    processes = safety.open_paths()
    git = safety.GitIndex()
    plans = {}
    selected_paths = {project / row["path"] for project, rows in grouped.items() for row in rows}
    for project, selected in grouped.items():
        plan = storage.cleanup_plan(project, include_manual=include_manual, image_roots=image_roots,
                                    allow_hidden_processes=allow_hidden_processes,
                                    process_snapshot=processes, git_index=git)
        if not plan["passed"]:
            raise ValueError(f"live cleanup plan unavailable: {project}")
        available = {item["path"]: item for item in plan["candidates"]}
        checked = []
        for requested in selected:
            item = available.get(requested["path"])
            if item is None:
                raise ValueError(f"selected operation no longer eligible: {requested['absolutePath']}")
            # Only live cleanup rows can reach the remover. Cached inventory
            # generation, cost annotations and extra input fields carry no authority.
            fields = {key: requested.get(key) for key in item}
            if (requested.get("declarationSha256") != plan["declarationSha256"]
                    or requested.get("declarationFile") != plan["declarationFile"]
                    or requested.get("projectIdentity") != plan["projectIdentity"]
                    or storage._plan_hash(fields) != storage._plan_hash(item)
                    or requested["reclaimBytes"] != item["owned_allocated_bytes"]
                    or item["observation"]["dev"] != filesystem["device"]
                    or mounts.identity(project / item["path"], table) != filesystem["mountId"]):
                raise ValueError(f"selected operation changed: {requested['absolutePath']}")
            regeneration.check_selection(project, requested, selected_paths)
            checked.append(item)
        plans[project] = dict(plan, candidates=checked, planId=report["planId"])
    return plans


def reviewed_cleanup(root: Path, report: Record, *, apply: bool = False, confirmed: bool = False,
                     expected_plan_id: str | None = None, max_depth: int = 4,
                     include_manual: bool = False, allow_hidden_processes: bool = False,
                     image_roots: Sequence[Path] = (), allow_unreceipted: bool = False) -> Record:
    """Preview by default. Apply only the reviewed subset after a complete preflight."""
    root = Path(root).absolute()
    if apply and (not confirmed or not expected_plan_id):
        raise ValueError("applying an optimization requires --yes and --expect-plan PLAN_ID")
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("expected a canonical optimization root")
    scope = optimize.scope(root, max_depth, include_manual, allow_hidden_processes, image_roots)
    grouped = _group(root, report, expected_plan_id, scope)
    result = {"schema": "fixmem.optimization-cleanup/v1", "root": str(root), "planId": report["planId"],
              "dry_run": not apply, "planned": [item["absolutePath"] for item in report["selected"]],
              "projects": [], "removed": 0, "freed_owned_allocated_bytes": 0,
              "passed": True, "status": "verified"}
    with ExitStack() as locks:
        if apply:
            for project in sorted(grouped):
                lock = storage._CleanupLock(project)
                error = lock.acquire()
                if error:
                    raise ValueError(f"{error}: {project}")
                locks.callback(lock.release)
        plans = _validate(root, grouped, report, include_manual=include_manual,
                          allow_hidden_processes=allow_hidden_processes, image_roots=image_roots)
        if not apply:
            result["projects"] = [{"root": str(project), "candidates": plan["candidates"],
                                   "warnings": plan["warnings"]} for project, plan in plans.items()]
            return result
        result["status"] = "finished"
        selected = {project / row["path"]: row for project, rows in grouped.items() for row in rows}

        def recheck(project: Path, name: str, targets: set[Path]) -> None:
            regeneration.check_selection(project, selected[project / name], targets)

        receipts = storage._apply_locked_group(list(plans.values()), approval_id=report["planId"],
                                               allow_unreceipted=allow_unreceipted, check_selection=recheck)
        for receipt in receipts:
            result["projects"].append(receipt)
            result["removed"] += len(receipt["removed"])
            result["freed_owned_allocated_bytes"] += receipt["freed_owned_allocated_bytes"]
            if not receipt["passed"]:
                result.update(passed=False, status="failed")
    return result
