"""Run a read-only report against a live tree, saved snapshot or resumable scan."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from . import index, regeneration
from .budget import BudgetExceeded, ScanBudget, report_limits
from .inventory import Inventory, StaleListing, open_inventory, open_snapshot


def incomplete(name: str, root: Path, phase: str, reason: str, budget: ScanBudget | None,
               scan: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"schema": f"fixmem.incomplete-{name}/v1", "root": str(root), "complete": False,
            "phase": phase, "stoppedReason": reason, "passed": False,
            "exitCode": 130 if reason == "cancelled" else 1,
            **({"resources": budget.usage()} if budget is not None else {}),
            **({"inventory": scan} if scan is not None else {})}


def run(name: str, root: Path, build: Callable[[Inventory | None], dict[str, Any]], *,
        budget: ScanBudget | None = None, saved: Path | None = None,
        requested: list[Path] | None = None,
        incremental: bool = False, resume: bool = False) -> dict[str, Any]:
    """Only explicit incremental mode can create or change an inventory."""
    if saved is not None and (incremental or resume):
        raise ValueError("--inventory is read-only and incompatible with --incremental and --resume")
    scan = None
    phase = "report"
    try:
        if incremental or resume:
            phase = "inventory"
            budget = budget or ScanBudget()
            scan = index.scan_with_budget(root, budget, resume=resume, resume_report=True)
        while True:
            if scan is not None and not scan["complete"]:
                return incomplete(name, root, "inventory", scan["stoppedReason"], budget, scan)
            phase = "report"
            try:
                with report_limits(budget):
                    if scan is not None:
                        reader = open_inventory(scan, budget=budget)
                    elif saved is not None:
                        reader = open_snapshot(regeneration.read_json_report(saved), requested or [root], budget=budget)
                    else:
                        reader = nullcontext()
                    with reader as inventory:
                        result = build(inventory)
                break
            except StaleListing:
                if scan is None or not scan["resumedReport"]:
                    raise
                # One retry under the same limits, even when the tree keeps changing.
                phase = "inventory"
                scan = index.scan_with_budget(root, budget)
                scan["restartedAfterChange"] = True
    except (BudgetExceeded, KeyboardInterrupt) as error:
        if scan is not None and phase == "report":
            index.report_checkpoint(scan, pending=True)
        reason = "cancelled" if isinstance(error, KeyboardInterrupt) else str(error)
        return incomplete(name, root, phase, reason, budget, scan)
    if scan is not None:
        if scan["resumedReport"]:
            index.report_checkpoint(scan, pending=False)
        result["inventory"] = scan
    if budget is not None:
        result["resources"] = budget.usage()
    return result
