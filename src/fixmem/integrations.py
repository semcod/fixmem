"""Read-only environment integration report."""

from __future__ import annotations

import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from . import cachefile

TOOLS = ("fixos", "fixswap", "hostguard", "wellman")


def report(*, probes: Sequence[str] = (), root: Path = Path("."), timeout: float = 4,
           hostguard_policy: Path | None = None) -> dict[str, Any]:
    if not 0 < timeout <= 60 or set(probes) - set(TOOLS):
        raise ValueError("expected named sibling tools and a timeout in (0, 60] seconds")
    if hostguard_policy is not None and "hostguard" not in probes:
        raise ValueError("--hostguard-policy requires --probe hostguard")
    tools = []
    for name in TOOLS:
        path = shutil.which(name)
        item: dict[str, Any] = {"name": name, "command": name, "available": path is not None, "path": path}
        if name in probes:
            from .adapters import probe
            item["probe"] = probe(name, path, root, timeout, policy_file=hostguard_policy)
        tools.append(item)
    return {
        "schema": "fixmem.integrations/v1",
        "tools": tools,
        **({"passed": all(item["probe"]["status"] == "ok" for item in tools if "probe" in item)}
           if probes else {}),
        "capabilities": {
            "cacheSchema": cachefile.SCHEMA,
            "fixosStorageRules": True,
            "fixosStateRetention": True,
            "fixswapMemoryPolicy": True,
            "hostguardAdvisoryOnly": True,
            "jsonl": True,
            "llmRequired": False,
            "networkRequired": False,
        },
        "readOnly": True,
    }


def pressure_samples(root: Path, *, count: int, interval: float | None, inventory: Path | None,
                     max_age: float, hostguard_policy: Path | None) -> Iterator[dict[str, Any]]:
    from .pressure import samples

    minimum = 1
    if hostguard_policy is not None:
        from .adapters import ProbeError, load_policy, probe

        try:
            policy = load_policy(hostguard_policy)
        except ProbeError as error:
            raise ValueError(str(error)) from error
        executable = shutil.which("hostguard")
        minimum = policy["probe"]["intervalSeconds"]
        if count > 1 and interval is not None and interval < minimum:
            raise ValueError("sample interval is shorter than the hostguard policy permits")
    for row in samples(root, count=count, interval=minimum if interval is None else interval,
                       inventory=inventory, max_age=max_age):
        if hostguard_policy is not None:
            row["hostguard"] = probe("hostguard", executable, root, 4, policy=policy, host=row["host"])
        yield row
