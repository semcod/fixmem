"""fixmem: RAM/storage inspection and project .cache lifecycle."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

_version_file = Path(__file__).resolve().parent.parent.parent / "VERSION"
if _version_file.is_file():
    __version__ = _version_file.read_text(encoding="utf-8").strip()
else:
    try:
        __version__ = version("fixmem")
    except PackageNotFoundError:
        __version__ = "0.0.0"

__all__ = ["__version__"]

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
    cleanup_plan,
    measure_path,
    scan_project,
    storage_status,
)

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
]
