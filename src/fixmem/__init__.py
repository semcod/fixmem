"""fixmem: RAM/storage inspection and project .cache lifecycle."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

_version_file = Path(__file__).resolve().parent.parent.parent / "VERSION"
if _version_file.is_file():
    __version__ = _version_file.read_text(encoding="utf-8").strip()
else:
    try:
        __version__ = version("fixmem")
    except PackageNotFoundError:
        __version__ = "0.0.0"

API_VERSION = "1"
__all__ = ["__version__", "API_VERSION"]

from .cachefile import (  # noqa: E402
    SCHEMA,
    add_entry,
    default_entries,
    load_cache,
    match_entries,
    validate_document,
    validate_path,
    write_cache,
)
from .memory import (  # noqa: E402
    capture_memory_snapshot,
    fixswap_policy,
    memory_status,
    scan_process_memory,
)
from .audit import audit_project, audit_workspace, discover_cache_candidates, write_cache_suggestions  # noqa: E402
from .diagnostics import cache_coverage, classify_path, explain_path, verify_cache  # noqa: E402
from .storage import (  # noqa: E402
    apply_cleanup,
    apply_workspace_cleanup,
    cleanup_plan,
    cleanup_workspace_plan,
    discover_projects,
    measure_path,
    scan_project,
    scan_workspace,
    storage_status,
)
from .analysis import analyze_project  # noqa: E402
from .index import INDEX_RELATIVE_PATH, benchmark as benchmark_index, build_index as build_inventory_index  # noqa: E402
from .inventory import open_inventory  # noqa: E402
from .watch import InventoryWatch  # noqa: E402
from .observe import run_observe, snapshot as observe_snapshot  # noqa: E402
from .optimize import optimize as optimize_plan, parse_size, select_candidates  # noqa: E402
from .repro import run_repro  # noqa: E402
from .state_retention import scan_state_retention  # noqa: E402
from .storage_rules import decide_file, file_kind  # noqa: E402
from .xdg import classify_path as classify_xdg_path, report as xdg_report, roots as xdg_roots  # noqa: E402

__all__ = [
    "__version__",
    "SCHEMA",
    "add_entry",
    "default_entries",
    "load_cache",
    "match_entries",
    "validate_document",
    "validate_path",
    "write_cache",
    "capture_memory_snapshot",
    "fixswap_policy",
    "memory_status",
    "scan_process_memory",
    "apply_cleanup",
    "cleanup_plan",
    "measure_path",
    "scan_project",
    "storage_status",
    "audit_project",
    "audit_workspace",
    "discover_cache_candidates",
    "write_cache_suggestions",
    "cache_coverage",
    "classify_path",
    "explain_path",
    "verify_cache",
    "apply_workspace_cleanup",
    "cleanup_workspace_plan",
    "discover_projects",
    "scan_workspace",
    "analyze_project",
    "INDEX_RELATIVE_PATH",
    "benchmark_index",
    "build_inventory_index",
    "open_inventory",
    "InventoryWatch",
    "run_observe",
    "run_repro",
    "observe_snapshot",
    "optimize_plan",
    "parse_size",
    "select_candidates",
    "scan_state_retention",
    "decide_file",
    "file_kind",
    "classify_xdg_path",
    "xdg_report",
    "xdg_roots",
    "api_info",
]


def api_info() -> dict[str, Any]:
    """Return stable API metadata for Python consumers."""
    return {
        "schema": "fixmem.api/v1",
        "apiVersion": API_VERSION,
        "packageVersion": __version__,
        "exports": sorted(__all__),
    }
