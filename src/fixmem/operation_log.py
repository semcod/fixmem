"""A closed wellmanifest.logs projection and a read-only lifecycle reducer."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import event_store

ZERO = "0" * 64
COMMANDS = ("clean", "optimize", "index", "observe", "repro")
_ID = r"[0-9a-f]{64}"
_CORRELATION = re.compile(r"(?:PLF-[0-9]{1,12}|ticket-[0-9]{1,12}|[0-9a-f]{32}|fixmem:[0-9a-f]{32})")
_OUTCOMES = {
    "requested": "OBSERVED", "planned": "OBSERVED", "approved": "ACCEPTED", "blocked": "REJECTED",
    "executed": "SUCCEEDED", "failed": "FAILED", "paused": "OBSERVED", "published": "SUCCEEDED",
    "completed": "SUCCEEDED", "verified": "SUCCEEDED",
}
_END = {"index": ("paused", "published"), "observe": ("completed",), "repro": ("verified",),
        "optimize": ("planned",), "clean": ("planned",)}


class ExportError(Exception):
    """No further append is safe until the last durable prefix is inspected."""

    report = None


def validate_correlation(value: str) -> None:
    if not _CORRELATION.fullmatch(value):
        raise ValueError("--correlation-id expects PLF- or ticket- followed by 1 to 12 digits, "
                         "or 32 lowercase hexadecimal characters")


def digest(value: Any) -> str:
    """Hash local input without putting it into the stream or duplicating large reports."""
    result = hashlib.sha256()
    for part in json.JSONEncoder(sort_keys=True, separators=(",", ":"), default=str).iterencode(value):
        result.update(part.encode())
    return result.hexdigest()


def _line(event):
    return json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def _check(condition):
    if not condition:
        raise ValueError("invalid fixmem event or lifecycle transition")


def _envelope(command, phase, mode, correlation, inputs, subject, cause, receipt,
              sequence, previous, when):
    outcome = _OUTCOMES[phase]
    rejected = outcome in ("FAILED", "REJECTED")
    # The request subject contains a digest of the local deduplication key.
    # A successor has one causal parent. Its ID is stable across re-exports.
    event_id = digest([cause, phase, subject])
    event = {
        "schema": "wellmanifest.logs/event/v1", "stream": "fixmem", "sequence": sequence,
        "eventType": f"fixmem.{command}.{phase}", "eventId": "event:fixmem:" + event_id,
        "mode": mode, "severity": "ERROR" if rejected else "INFO", "occurredAt": when,
        "correlationId": correlation, "causationId": cause, "producer": "service:fixmem",
        "source": "fixmem." + command, "code": "FIXMEM-OPERATION-001" if rejected else None,
        "subjectRef": subject, "outcome": outcome, "subjectState": phase, "inputHash": inputs,
        "evidence": [], "receiptRef": receipt, "previousHash": previous,
        "rawOutputIncluded": False, "secretMaterialIncluded": False,
    }
    return {**event, "eventHash": digest(event)}


def _request(event):
    _, command, phase = event["eventType"].split(".")
    mode = event["mode"]
    _check(command in COMMANDS and phase == "requested" and mode in ("PLAN", "APPLY"))
    _check(command == "clean" or (mode == "PLAN") == (command == "optimize"))
    _check(_CORRELATION.fullmatch(event["correlationId"]) and re.fullmatch(_ID, event["inputHash"]))
    _check(re.fullmatch("request:" + _ID, event["subjectRef"]))
    return {"eventId": event["eventId"], "command": command, "mode": mode,
            "correlationId": event["correlationId"], "inputHash": event["inputHash"],
            "request": event["subjectRef"], "approved": False, "finished": False}


def _advance(row, phase, subject, receipt):
    command = row["command"]
    previous = row.get("state")
    _check(not row["finished"])
    if phase == "requested":
        _check(previous is None)
    elif phase == "approved":
        _check(previous == "planned" and row["mode"] == "APPLY" and command == "clean")
        row["approved"] = True
    elif phase == "executed":
        _check(previous == "approved")
    elif phase in ("blocked", "failed"):
        _check(previous in ("requested", "approved", "planned"))
        _check(phase == "failed" or not row["approved"])
    else:
        _check(previous == "requested" and phase in _END[command])

    if phase == "planned":
        _check(re.fullmatch("plan:" + _ID, subject))
        row["planId"] = subject[5:]
    elif phase in ("published", "paused"):
        _check(re.fullmatch("inventory:" + _ID + "/[1-9][0-9]{0,18}", subject))
        row["generation"] = int(subject.rsplit("/", 1)[1])
    elif "planId" in row:
        _check(subject == "plan:" + row["planId"])
    elif phase in ("verified", "completed") or (phase == "failed" and subject.startswith("result:")):
        _check(re.fullmatch("result:" + _ID, subject))
    else:
        _check(subject == row["request"])
    if receipt is not None:
        _check(row["approved"] and phase in ("executed", "failed")
               and re.fullmatch("receipt://fixmem/" + _ID, receipt))
        row["receiptRef"] = receipt
    row["state"] = phase
    row["finished"] = phase not in ("requested", "approved") and not (phase == "planned" and row["mode"] == "APPLY")


class History:
    """One writer holds the stream lock from request through the final result."""

    def __init__(self, stream: event_store.Stream):
        self.stream = stream
        self.events = []
        self.requests = {}
        self.broken = False
        self.head = ZERO
        for line in stream.lines():
            try:
                self._accept(json.loads(line), line)
            except (KeyError, AttributeError, IndexError, TypeError, RecursionError, ValueError, OverflowError):
                raise ValueError("invalid event chain or request history") from None

    def _accept(self, event, line):
        phase = event["subjectState"]
        if phase == "requested":
            row = _request(event)
            _check(row["request"] not in self.requests)
            self.requests[row["request"]] = row
            cause = None
        else:
            row = self.requests[self.current["request"]]
            cause = self.events[-1]["eventId"]
        when = event["occurredAt"]
        _check(len(when) == 27 and datetime.strptime(when, "%Y-%m-%dT%H:%M:%S.%fZ"))
        _advance(row, phase, event["subjectRef"], event["receiptRef"])
        expected = _envelope(row["command"], phase, "PLAN" if phase == "planned" else row["mode"],
                             row["correlationId"], row["inputHash"], event["subjectRef"], cause,
                             event["receiptRef"], len(self.events) + 1, self.head, when)
        _check(_line(expected) == line)
        self.head = expected["eventHash"]
        self.current = row
        self.events.append(expected)

    def append(self, phase, subject, *, command=None, mode=None, correlation=None, inputs=None, receipt=None):
        if phase == "requested":
            validate_correlation(correlation)
            if subject in self.requests:
                previous = self.requests[subject]
                if previous["inputHash"] != inputs or previous["correlationId"] != correlation:
                    raise ValueError("idempotency key conflict")
                raise ValueError("request already recorded, inspect the stream before retrying")
            if len(self.events) + 4 > event_store.MAX_EVENTS:
                raise ValueError("event stream full, archive it and choose a new directory")
            cause = None
        else:
            row = self.current
            command, mode = row["command"], row["mode"]
            correlation, inputs = row["correlationId"], row["inputHash"]
            cause = self.events[-1]["eventId"]
        event = _envelope(command, phase, "PLAN" if phase == "planned" else mode, correlation, inputs,
                          subject, cause, receipt, len(self.events) + 1, self.head,
                          datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
        line = _line(event)
        self.broken = True
        try:
            self._accept(event, line)
            self.stream.append(line)
        except (OSError, ValueError) as error:
            raise ExportError("event append failed, check the stream and receipts before retrying") from error
        self.broken = False


def replay(path: Path, projection: str = "summary") -> dict[str, Any]:
    """Validate the entire history before exposing the first record. No command dispatch."""
    with event_store.locked(path) as stream:
        history = History(stream)
    result = {"schema": "fixmem.replay/v1", "readOnly": True, "head": history.head,
              "eventCount": len(history.events), "projection": projection}
    if projection == "summary":
        return {**result, "requests": list(history.requests.values())}
    if projection == "planfile":
        rows = [{"idempotency_key": e["eventId"], "collection": "fixmem_events", "evidence": e,
                 "actor": "fixmem", "reason": "Record an observed fixmem lifecycle event."} for e in history.events]
    elif projection == "koru":
        rows = [{"type": "FixmemEvent", "schema_version": "1.0", "ts": e["occurredAt"],
                 "correlation_id": e["correlationId"], "payload": {"event": e, "idempotency_key": e["eventId"]}}
                for e in history.events]
    else:
        raise ValueError("unknown event projection")
    return {**result, "records": rows}
