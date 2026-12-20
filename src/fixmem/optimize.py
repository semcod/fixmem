"""Read-only target-free optimization over cleanup candidates."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import mounts, regeneration, safety, storage
from .budget import checkpoint
from .inventory import Inventory

SIZE_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGTPE]?i?B?)?\s*$", re.IGNORECASE)
UNITS = {
    "": 1, "b": 1,
    "k": 1000, "kb": 1000, "kib": 1024,
    "m": 1000 ** 2, "mb": 1000 ** 2, "mib": 1024 ** 2,
    "g": 1000 ** 3, "gb": 1000 ** 3, "gib": 1024 ** 3,
    "t": 1000 ** 4, "tb": 1000 ** 4, "tib": 1024 ** 4,
    "p": 1000 ** 5, "pb": 1000 ** 5, "pib": 1024 ** 5,
    "e": 1000 ** 6, "eb": 1000 ** 6, "eib": 1024 ** 6,
}


def parse_size(value: str) -> int:
    match = SIZE_PATTERN.match(str(value))
    if not match or not match.group(1):
        raise ValueError(f"invalid size: {value}")
    whole, _, fraction = match.group(1).partition(".")
    if len(whole) + len(fraction) > 128:
        raise ValueError("size exceeds 128 digits")
    unit = (match.group(2) or "").casefold()
    if unit not in UNITS:
        raise ValueError(f"invalid size unit: {value}")
    # Keep every requested byte above 2**53. Fractional bytes round down.
    return int(whole + fraction) * UNITS[unit] // 10 ** len(fraction)


def estimate_regeneration_cost(path: str, reason: str, disposition: str, cleanup: str) -> dict[str, Any]:
    lowered = path.casefold()
    if "__pycache__" in lowered or lowered.endswith((".pyc", ".pyo")):
        return {"regenerationClass": "bytecode", "regenerationCostSeconds": 2,
                "regenerationReason": "Re-import Python modules"}
    if ".pytest_cache" in lowered:
        return {"regenerationClass": "test-cache", "regenerationCostSeconds": 30,
                "regenerationReason": "Run the test suite again"}
    if ".ruff_cache" in lowered:
        return {"regenerationClass": "lint-cache", "regenerationCostSeconds": 15,
                "regenerationReason": "Run lint again"}
    if ".mypy_cache" in lowered:
        return {"regenerationClass": "type-cache", "regenerationCostSeconds": 30,
                "regenerationReason": "Run type checking again"}
    if "libguestfs" in lowered:
        return {"regenerationClass": "appliance-cache", "regenerationCostSeconds": 300,
                "regenerationReason": "Rebuild the libguestfs appliance cache"}
    if "node_modules" in lowered:
        return {"regenerationClass": "dependencies", "regenerationCostSeconds": 600,
                "regenerationReason": "Reinstall dependencies"}
    if any(part in {"target", "build", "dist"} for part in Path(path).parts):
        return {"regenerationClass": "build-output", "regenerationCostSeconds": 300,
                "regenerationReason": "Rebuild the project"}
    if lowered.startswith(("work/", "runs/")) or "/work/" in lowered or "/runs/" in lowered:
        return {"regenerationClass": "work-output", "regenerationCostSeconds": 180,
                "regenerationReason": "Re-run the producing job"}
    if ".code2llm" in lowered:
        return {"regenerationClass": "analysis-cache", "regenerationCostSeconds": 120,
                "regenerationReason": "Regenerate code analysis output"}
    if disposition == "generated":
        return {"regenerationClass": "generated", "regenerationCostSeconds": 60,
                "regenerationReason": "Regenerate from source"}
    if disposition == "temporary":
        return {"regenerationClass": "temporary", "regenerationCostSeconds": 300,
                "regenerationReason": "Re-run the producing job"}
    return {"regenerationClass": "unknown", "regenerationCostSeconds": 600,
            "regenerationReason": "Conservative estimate for an unknown producer"}


def projects_for(root: Path, max_depth: int, inventory: Inventory | None = None) -> list[Path]:
    if storage._has_cache(root):
        return [root]
    return storage.discover_projects(root, max_depth=max_depth, require_cache=True,
                                     include_nested=True, inventory=inventory)


def plan_id(report: dict[str, Any]) -> str:
    """Bind the entire reviewed JSON payload, including selection and safety options."""
    return storage._plan_hash({key: value for key, value in report.items() if key != "planId"})


def scope(root: Path, max_depth: int, include_manual: bool,
          allow_hidden_processes: bool, image_roots: Sequence[Path]) -> dict[str, Any]:
    return {"root": str(root), "rootInode": root.stat().st_ino,
            "includeManual": include_manual, "allowUnverifiedOpenFiles": allow_hidden_processes,
            "maxDepth": max_depth, "imageRoots": sorted({str(Path(item).resolve()) for item in image_roots})}


def _candidates(root: Path, *, max_depth: int, include_manual: bool, allow_hidden_processes: bool = False,
                image_roots: Sequence[Path] = (), inventory: Inventory | None = None,
                errors: list[str] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    root = Path(root).resolve()
    projects = projects_for(root, max_depth, inventory)
    candidates: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    options = {"inventory": inventory} if inventory is not None else {}
    if len(projects) > 1:
        options.update(process_snapshot=safety.open_paths(), git_index=safety.GitIndex())
    for project in projects:
        plan = storage.cleanup_plan(project, include_manual=include_manual, image_roots=image_roots,
                                    allow_hidden_processes=allow_hidden_processes, **options)
        if not plan.get("passed"):
            warnings.append(f"{project}: {plan.get('error', 'cleanup plan failed')}")
            if errors is not None:
                errors.append(warnings[-1])
            continue
        for warning in plan.get("warnings", []):
            if warning not in warnings:
                warnings.append(warning)
        for item in plan.get("candidates", []):
            absolute = str(project / item["path"])
            if absolute in candidates:
                continue
            cost = estimate_regeneration_cost(
                item["path"], item.get("reason", ""), item.get("disposition", ""), item.get("cleanup", ""))
            candidates[absolute] = {
                **item,
                "projectRoot": str(project),
                "projectIdentity": plan.get("projectIdentity"),
                "declarationSha256": plan.get("declarationSha256"),
                "declarationFile": plan.get("declarationFile"),
                "absolutePath": absolute,
                "reclaimBytes": int(item.get("owned_allocated_bytes", 0)),
                **cost,
            }
    return sorted(candidates.values(), key=lambda row: (row["projectRoot"], row["path"])), warnings


def _greedy(usable: list[dict[str, Any]], needed_bytes: int) -> list[dict[str, Any]]:
    selected = []
    reclaimed = 0
    for item in sorted(usable, key=lambda row: (
            row["regenerationCostSeconds"] / row["reclaimBytes"],
            -row["reclaimBytes"], row["absolutePath"])):
        selected.append(item)
        reclaimed += int(item["reclaimBytes"])
        if reclaimed >= needed_bytes:
            break
    # Avoid paying to regenerate an unnecessary item after crossing the target.
    kept = []
    for item in sorted(selected, key=lambda row: -row["regenerationCostSeconds"]):
        if reclaimed - item["reclaimBytes"] >= needed_bytes:
            reclaimed -= item["reclaimBytes"]
        else:
            kept.append(item)
    return kept


def select_candidates(candidates: Iterable[dict[str, Any]], needed_bytes: int,
                      strategy: str = "min-regeneration-cost") -> tuple[list[dict[str, Any]], bool]:
    selected, achievable, _ = _choose(candidates, needed_bytes, strategy)
    return selected, achievable


def _choose(candidates, needed_bytes, strategy):
    usable = [item for item in candidates if int(item.get("reclaimBytes", 0)) > 0]
    if needed_bytes <= 0:
        return [], True, "already-free"
    if strategy not in {"min-regeneration-cost", "largest-first"}:
        raise ValueError(f"unknown optimize strategy: {strategy}")
    total = sum(int(item["reclaimBytes"]) for item in usable)
    if total < needed_bytes:
        selected = sorted(usable, key=lambda item: (-int(item["reclaimBytes"]), item["absolutePath"]))
        return selected, False, "insufficient-space"
    if strategy == "largest-first":
        selected = []
        reclaimed = 0
        for item in sorted(usable, key=lambda row: (-int(row["reclaimBytes"]), row["absolutePath"])):
            selected.append(item)
            reclaimed += int(item["reclaimBytes"])
            if reclaimed >= needed_bytes:
                break
        return selected, True, "largest-first"

    # A cheaper combination covering at least as many bytes dominates a more
    # expensive one. Store selections as bitsets instead of copying path tuples.
    best = {0: (0, 0)}
    transitions = 0
    for index, item in enumerate(usable):
        checkpoint()
        transitions += len(best)
        if index >= 4096 or len(best) > 8192 or transitions > 1_000_000:
            return _greedy(usable, needed_bytes), True, "bounded-greedy"
        cost = max(1, round(item["regenerationCostSeconds"] * 1_000_000_000))
        reclaim = int(item["reclaimBytes"])
        for old_cost, (old_bytes, selection) in list(best.items()):
            if old_bytes >= needed_bytes:
                continue
            new_cost = old_cost + cost
            new_bytes = old_bytes + reclaim
            if new_cost not in best or new_bytes > best[new_cost][0]:
                best[new_cost] = new_bytes, selection | (1 << index)
        maximum = -1
        for key in sorted(best):
            if maximum >= needed_bytes or best[key][0] <= maximum:
                del best[key]
            else:
                maximum = best[key][0]
    mask = best[max(best)][1]
    return [row for i, row in enumerate(usable) if (mask >> i) & 1], True, "minimum-cost"


def optimize(root: Path, *, target_free_bytes: int, strategy: str = "min-regeneration-cost",
             include_manual: bool = False, max_depth: int = 4, allow_hidden_processes: bool = False,
             image_roots: Sequence[Path] = (), inventory: Inventory | None = None,
             repro_reports: Iterable[dict[str, Any]] = (), require_offline_repro: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    if not root.exists():
        raise ValueError(f"not found: {root}")
    current_free = shutil.disk_usage(root).free
    needed = max(0, int(target_free_bytes) - current_free)
    errors: list[str] = []
    candidates, warnings = _candidates(
        root, max_depth=max_depth, include_manual=include_manual,
        allow_hidden_processes=allow_hidden_processes, image_roots=image_roots, inventory=inventory, errors=errors)
    table = mounts.snapshot()
    target_device = root.stat().st_dev
    target_mount = mounts.identity(root, table)
    eligible = []
    excluded: dict[tuple[int, int | None], dict[str, Any]] = {}
    for item in candidates:
        checkpoint()
        observation = item.get("observation")
        if not observation:
            warnings.append(f"Missing filesystem identity for {item['absolutePath']}")
            continue
        device = observation["dev"]
        mount = mounts.identity(Path(item["absolutePath"]), table)
        if (device, mount) == (target_device, target_mount):
            eligible.append(item)
        else:
            group = excluded.setdefault((device, mount), {
                "device": device, "mountId": mount, "candidates": 0, "reclaimBytes": 0,
            })
            group["candidates"] += 1
            group["reclaimBytes"] += item["reclaimBytes"]
    if excluded:
        warnings.append(f"Excluded {len(candidates) - len(eligible)} candidates on other mounts")
    candidates = eligible
    regeneration.apply_timings(candidates, repro_reports, warnings)
    required = set()
    for item in candidates:
        if item["regenerationCostSource"] == "measured":
            required.update(regeneration.required_paths(item))
    retained = []
    unavailable = []
    unverified = 0
    available = []
    for item in candidates:
        if required and Path(item["absolutePath"]) in required:
            retained.append(item["absolutePath"])
        elif item.get("regenerationSourceAvailable") is False:
            unavailable.append(item["absolutePath"])
            unverified += int(require_offline_repro)
        elif require_offline_repro and item["regenerationCostSource"] != "measured":
            unverified += 1
        else:
            available.append(item)
    if retained:
        warnings.append(f"Retained {len(retained)} candidate(s) needed by verified regeneration")
    if unverified:
        warnings.append(f"Excluded {unverified} candidate(s) without verified offline regeneration")
    if unavailable:
        warnings.append(f"Excluded {len(unavailable)} candidate(s) with missing or changed reproduction inputs")
    selected, achievable, method = _choose(available, needed, strategy)
    if method == "bounded-greedy":
        warnings.append("Bounded greedy selection may exceed the minimum regeneration cost")
    selected_bytes = sum(int(item["reclaimBytes"]) for item in selected)
    selected_cost = sum(item["regenerationCostSeconds"] for item in selected)
    resulting_free = current_free + selected_bytes
    report = {
        "schema": "fixmem.optimize-plan/v1",
        **scope(root, max_depth, include_manual, allow_hidden_processes, image_roots),
        "complete": not errors,
        "strategy": strategy,
        "selectionMethod": method, "automaticCleanup": False,
        "targetFilesystem": {"device": target_device, "mountId": target_mount},
        "otherFilesystems": list(excluded.values()),
        "targetFreeBytes": int(target_free_bytes),
        "currentFreeBytes": current_free,
        "neededBytes": needed,
        "selected": selected,
        "selectedCount": len(selected),
        "selectedReclaimBytes": selected_bytes,
        "measuredCandidates": sum(item["regenerationCostSource"] == "measured" for item in candidates),
        "requireOfflineRepro": require_offline_repro,
        "excludedUnverified": unverified,
        "excludedUnavailableSources": unavailable,
        "retainedRegenerationInputs": retained,
        "estimatedRegenerationSeconds": selected_cost,
        "estimatedRegenerationMinutes": round(selected_cost / 60.0, 1),
        "resultingFreeBytes": resulting_free,
        "targetAchieved": resulting_free >= int(target_free_bytes),
        "achievable": achievable,
        "candidatesConsidered": len(candidates),
        "warnings": warnings,
        "dryRun": True,
        "readOnly": True,
    }
    report["planId"] = plan_id(report)
    return report
