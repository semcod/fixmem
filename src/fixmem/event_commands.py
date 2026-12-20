"""Opt-in command boundary. The event writer observes existing approval checks."""

from __future__ import annotations

import re
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from . import event_store
from .operation_log import ExportError, History, digest, validate_correlation

_ACTIVE: ContextVar[History | None] = ContextVar("fixmem_event_history", default=None)


def _request(args):
    key = args.idempotency_key if args.idempotency_key is not None else secrets.token_hex(32)
    if not 1 <= len(key) <= 240:
        raise ValueError("--idempotency-key expects 1 to 240 characters")
    request = digest(["fixmem", key])
    correlation = args.correlation_id if args.correlation_id is not None else "fixmem:" + request[:32]
    validate_correlation(correlation)
    omitted = {"json", "func", "resolver", "event_log", "idempotency_key", "correlation_id"}
    fields = {k: v for k, v in vars(args).items() if k not in omitted}
    fields["path"] = Path(args.path).absolute()
    planning = args.command == "optimize" or (args.command == "clean" and not args.apply)
    return {"subject": "request:" + request, "command": args.command, "mode": "PLAN" if planning else "APPLY",
            "correlation": correlation, "inputs": digest(fields)}


@contextmanager
def recording(args):
    request = _request(args)
    with event_store.locked(args.event_log, project=Path(args.path)) as stream:
        history = History(stream)
        history.append("requested", **request)
        token = _ACTIVE.set(history)
        try:
            yield
        finally:
            _ACTIVE.reset(token)
            _incomplete(history)


def _incomplete(history):
    # A failed append can leave an uncertain tail. Never link to it.
    row = history.current
    if history.broken or row["finished"]:
        return
    if row["approved"]:
        history.append("failed", "plan:" + row["planId"])
    elif row["state"] == "requested":
        history.append("blocked" if row["command"] in ("clean", "optimize") else "failed", row["request"])


def rejected():
    history = _ACTIVE.get()
    if history is not None:
        _incomplete(history)


def approved(plan_id: str) -> None:
    """Called under all cleanup locks after live validation and before any removal."""
    history = _ACTIVE.get()
    if history is not None:
        history.append("planned", "plan:" + plan_id)
        history.append("approved", "plan:" + plan_id)


def _receipts(report):
    records = report.get("projects", [report])
    if records and all(item.get("receiptWritten") and item.get("receipt") for item in records):
        return "receipt://fixmem/" + digest(records)
    return None


def completed(report):
    history = _ACTIVE.get()
    if history is None:
        return
    try:
        _complete(history, report)
    except ExportError as error:
        error.report = report
        raise


def _complete(history, report):
    row = history.current
    command = row["command"]
    if row["approved"]:
        history.append("executed" if report.get("passed") else "failed", "plan:" + row["planId"],
                       receipt=_receipts(report))
    elif command in ("clean", "optimize"):
        if (row["mode"] == "PLAN" and re.fullmatch("[0-9a-f]{64}", report.get("planId") or "")
                and report.get("passed", True) and report.get("complete", True)
                and report.get("targetAchieved", True)):
            history.append("planned", "plan:" + report["planId"])
        else:
            history.append("blocked", row["request"])
    elif command == "index" and report.get("generation"):
        identity = digest([report.get("databaseId"), report.get("root")])
        history.append("published" if report.get("complete") else "paused",
                       f"inventory:{identity}/{report['generation']}")
    else:
        phase = "failed"
        if command == "observe" and report.get("complete") and report.get("exitCode") == 0:
            phase = "completed"
        if command == "repro" and report.get("passed") and report.get("contentVerified"):
            phase = "verified"
        history.append(phase, "result:" + digest(report))
