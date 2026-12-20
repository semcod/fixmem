"""Durable plan and bounded progress records for an approved cleanup."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from .fileio import atomic_write


def free_bytes(root: Path) -> int | None:
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return None


class CleanupReceipt:
    """The completed operations always form a prefix of the ordered plan.

    The small progress file is replaced before each attempt. A 'started'
    receipt with a non-null activePath has one operation of unknown outcome.
    The final receipt is authoritative once it is successfully published.
    """

    def __init__(self, plan: dict[str, Any], approval_id: str, targets: set[Path], writer):
        self.root = Path(plan["root"])
        self.writer = writer
        self.targets = targets
        now = time.gmtime()
        name = f"{time.strftime('%Y%m%dT%H%M%SZ', now)}-{os.getpid()}-{secrets.token_hex(8)}.json"
        self.paths = [self.root / ".fixmem" / "receipts" / name]
        fallback = os.environ.get("FIXMEM_EMERGENCY_DIR")
        if fallback:
            self.paths.append(Path(fallback).expanduser().absolute() / f"{self.root.name}-{name}")
        self.data: dict[str, Any] = {
            "schema": "fixmem.cleanup-receipt/v1",
            "recordedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", now),
            "root": str(self.root),
            "planId": plan["planId"],
            "approvalId": approval_id,
            "declarationSha256": plan["declarationSha256"],
            "declarationFile": plan["declarationFile"],
            "policy": plan["policy"],
            "dry_run": False,
            "status": "started",
            "passed": False,
            "receiptWritten": False,
            "planned": [item["path"] for item in plan["candidates"]],
            "activePath": None, "removed": [], "failed": [],
            "skipped": plan["skipped"], "warnings": list(plan["warnings"]),
            "freed_owned_allocated_bytes": 0,
            "observedFreeBeforeBytes": None, "observedFreeAfterBytes": None,
            "observedFreeDeltaBytes": None,
        }

    def _progress(self, path: Path) -> None:
        record = {"schema": "fixmem.cleanup-progress/v1", "planId": self.data["planId"],
                  "approvalId": self.data["approvalId"], "completedCount": len(self.data["removed"]),
                  "activePath": self.data["activePath"], "status": self.data["status"]}
        atomic_write(path, json.dumps(record) + "\n")

    def record(self) -> OSError | None:
        last_error = None
        for path in sorted(self.paths, key=lambda p: str(p) != self.data.get("receipt")):
            if any(parent in self.targets for parent in path.parents) or path in self.targets:
                last_error = OSError("receipt would be inside a cleanup target")
                continue
            try:
                progress = path.with_suffix(".progress")
                if self.data["status"] == "started":
                    self._progress(progress)
                snapshot = {**self.data, "receipt": str(path), "receiptWritten": True,
                            "progressFile": str(progress)}
                self.writer(path, snapshot)
                self.data.update(snapshot)
                return None
            except (OSError, ValueError) as error:
                last_error = OSError(str(error))
        self.data["receiptWritten"] = False
        self.data["warnings"].append(f"receipt not written: {last_error}")
        return last_error

    def begin(self, name: str, *, allow_unreceipted: bool) -> bool:
        self.data["activePath"] = name
        if not self.data["receiptWritten"]:
            return allow_unreceipted
        try:
            self._progress(Path(self.data["progressFile"]))
        except (OSError, ValueError) as error:
            self.data["warnings"].append(f"progress not written: {error}")
            if not allow_unreceipted:
                self.data["activePath"] = None
                self.data["failed"].append({"path": name, "error": f"progress not written: {error}"})
                return False
        return True

    def finish(self, status: str, *, allow_unreceipted: bool) -> None:
        receipt = self.data
        receipt.update(status=status, passed=status == "finished")
        if receipt["observedFreeBeforeBytes"] is not None:
            after = free_bytes(self.root)
            receipt["observedFreeAfterBytes"] = after
            if after is not None:
                receipt["observedFreeDeltaBytes"] = after - receipt["observedFreeBeforeBytes"]
        if receipt["receiptWritten"]:
            try:
                self._progress(Path(receipt["progressFile"]))
            except (OSError, ValueError) as error:
                receipt["warnings"].append(f"final progress not written: {error}")
        if self.record() is not None:
            if not allow_unreceipted:
                receipt.update(status="receipt-update-failed", passed=False)
            elif receipt["passed"]:
                receipt["status"] = "finished-unreceipted"
