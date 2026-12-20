"""Versioned read-only capability probes. Project only validated aggregate fields."""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

from . import pressure
from .fileio import checked_path
from .probe_worker import ProbeError, Worker, document
from .regeneration import read_json_report

# Lower bound from a checked CLI or contract, upper bound at an incompatible series.
_VERSIONS = {
    "fixos": ((2, 8, 0), (3, 0, 0)),
    "fixswap": ((0, 9, 5), (0, 10, 0)),
    "hostguard": ((0, 1, 0), (0, 2, 0)),
    "wellman": ((0, 25, 0), (1, 0, 0)),
}


def _require(condition):
    if not condition:
        raise ProbeError("incompatible-schema")


def _number(value, maximum=2**63 - 1):
    _require(type(value) is int and 0 <= value <= maximum)
    return value


def _unique(items):
    result = dict(items)
    _require(len(result) == len(items))
    return result


def _finite(value):
    number = float(value)
    _require(math.isfinite(number))
    return number


def _json(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)


def _version(name: str, worker: Worker) -> str:
    if name == "fixswap":
        schema = _json(worker.call("schema"))
        _require(schema["openapi"] == "3.0.3" and schema["info"]["title"] == "fixswap operation contract")
        operation = schema["paths"]["/memory/status"]["post"]
        _require(operation["operationId"] == "memory_status" and operation["x-fixswap-dsl"] == "memory.status"
                 and operation["x-fixswap-local-only"] is True)
        version = schema["info"]["version"]
    else:
        first = worker.call("--version").decode("utf-8").splitlines()[0]
        prefix = "fixos v" if name == "fixos" else name + " "
        _require(first.startswith(prefix))
        version = first[len(prefix):]
    _require(re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", version))
    return version


def _storage(worker: Worker, root: Path):
    result = _json(worker.call("storage", "--json", "--limit", "1", "--max-seconds", "1",
                               "--max-entries", "256", "--", str(root), root=root))
    _require(result["schema"] == "fixos.storage-triage/v1" and result["roots"] == [str(root)]
             and result["llm_used"] is False and _number(result["data_mutations"]) == 0)
    limits = result["limits"]
    _require(type(limits["max_seconds"]) in (int, float) and limits["max_seconds"] == 1
             and _number(limits["max_entries"]) == 256 and _number(limits["result_limit"]) == 1)
    _require(isinstance(result["filesystems"], list) and len(result["filesystems"]) == 1)
    fs = result["filesystems"][0]
    _require(fs["path"] == str(root))
    total = _number(fs["total_bytes"])
    scan = result["scan"]
    _require(type(scan["budget_exhausted"]) is bool)
    complete = not _number(scan["errors"]) and not scan["budget_exhausted"]
    _require(scan["status"] == ("complete" if complete else "partial"))
    return {"totalBytes": total, "availableBytes": _number(fs["available_bytes"], total),
            "entriesScanned": _number(scan["entries_scanned"], 256), "complete": complete}


def _swap(worker: Worker):
    result = _json(worker.call("status"))
    _require(result["apply"] is False)
    total = _number(result["total_kib"])
    available = _number(result["available_kib"], total)
    percentage = result["available_percent"]
    _require(total and type(percentage) in (float, int) and percentage == round(100 * available / total, 2))
    swap = _number(result["swap_total_kib"])
    used = _number(result["swap_used_kib"], swap)
    return {"ramTotalBytes": total * 1024, "ramAvailableBytes": available * 1024,
            "swapTotalBytes": swap * 1024, "swapUsedBytes": used * 1024,
            "swappiness": _number(result["current"], 200), "advisoryTarget": _number(result["target"], 200)}


def _standards(worker: Worker):
    result = _json(worker.call("standards", "--json"))
    _require(isinstance(result, list) and result)
    names = {row["id"] for row in result}
    _require(len(names) == len(result) and all(re.fullmatch(r"wellmanifest/[a-zA-Z0-9_.-]+", n) for n in names))
    return {"standardCount": len(names), "cacheRegistered": "wellmanifest/cache" in names}


def load_policy(path: Path | None) -> dict[str, Any]:
    if path is None:
        raise ProbeError("policy-required")
    try:
        data = read_json_report(path, limit=1 << 20)
        policy = data["policy"]
        probe = data["probe"]
        required = {"pid:1", "guardian_self", "allowlisted_instance"}
        if (data["schema"] == "wellmanifest.hostguard/policy/v1"
                and re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", data["id"])
                and type(probe["intervalSeconds"]) is int and 5 <= probe["intervalSeconds"] <= 86400
                and probe["source"] == "live-host" and probe.get("dockerSock", "none") == "none"
                and policy["unknownPolicy"] == "reject" and policy["defaultAction"] == "observe"
                and policy["kill"]["granted"] is False and isinstance(policy["kill"]["never"], list)
                and required <= set(policy["kill"]["never"])
                and policy.get("block", {}).get("granted", False) is False):
            json.dumps(data, allow_nan=False)
            return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    raise ProbeError("invalid-policy")


def _hostguard(worker: Worker, policy, host):
    snapshot = {"schema": "wellmanifest.hostguard/snapshot/v1", "source": "live-host",
                "hostId": "linux.generic", "selfPid": os.getpid(), "host": host, "processes": []}
    with document(policy) as rule, document(snapshot) as sample:
        result = _json(worker.call("check", f"/proc/self/fd/{rule}", "--snapshot", f"/proc/self/fd/{sample}",
                                   "--format", "json", fds=(rule, sample)))
    _require(result["schema"] == "wellmanifest.hostguard/cycle/v1" and result["policyId"] == policy["id"]
             and result["source"] == "live-host" and result["intervalSeconds"] == policy["probe"]["intervalSeconds"]
             and result["receipts"] == [] and result["appliedKills"] == [] and result["killProposals"] == [])
    for field in ("observations", "tickets", "events"):
        _require(isinstance(result[field], list) and all(isinstance(item, dict) for item in result[field]))
    return {"observations": len(result["observations"]), "ticketSuggestions": len(result["tickets"]),
            "intervalSeconds": result["intervalSeconds"], "advisoryOnly": True}


def probe(name: str, path: str | None, root: Path, timeout: float, *,
          policy_file: Path | None = None, policy=None, host=None) -> dict[str, Any]:
    if not path:
        return {"status": "unavailable"}
    record = {}
    try:
        if name == "hostguard" and policy is None:
            policy = load_policy(policy_file)
        if name in {"hostguard", "fixos"}:
            root = checked_path(root)
            if not root.is_dir():
                raise ProbeError("invalid-root")
        worker = Worker(path, timeout)
        version = _version(name, worker)
        record["version"] = version
        record["versionSource"] = "operation-contract" if name == "fixswap" else "executable"
        minimum, maximum = _VERSIONS[name]
        if not minimum <= tuple(map(int, version.split("."))) < maximum:
            raise ProbeError("unsupported-version")
        if name == "fixos":
            result = _storage(worker, root)
        elif name == "fixswap":
            result = _swap(worker)
        elif name == "wellman":
            result = _standards(worker)
        else:
            result = _hostguard(worker, policy, host if host is not None else pressure.capture(root)["host"])
        return {**record, "status": "ok" if result.get("complete", True) else "partial", "result": result}
    except ProbeError as error:
        return {**record, "status": str(error)}
    except OSError:
        return {**record, "status": "failed"}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError, OverflowError):
        return {**record, "status": "incompatible-schema"}
