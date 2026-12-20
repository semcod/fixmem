"""Read-only environment integration report."""

from __future__ import annotations

import shutil
from typing import Any

from . import cachefile

TOOLS = ("fixos", "fixswap", "hostguard", "wellman")


def report() -> dict[str, Any]:
    tools = []
    for name in TOOLS:
        path = shutil.which(name)
        tools.append({"name": name, "command": name, "available": path is not None, "path": path})
    return {
        "schema": "fixmem.integrations/v1",
        "tools": tools,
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
