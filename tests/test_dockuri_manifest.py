from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "src" / "dockuri.json"
SRC_ROOT = REPO_ROOT / "src"
EXPECTED_SCHEMA = "wellmanifest.dockuri/manifest/v1"
EXPECTED_APP = "semcod-fixmem"
EXPECTED_VERSION = "1.0.0"
EXPECTED_REPOSITORY = "https://github.com/semcod/fixmem"
EXPECTED_AUTHORITY = "catalog_only_no_execution_grant"
ALLOWED_EFFECTS = frozenset({"pure", "read"})
EXPECTED_URI_PREFIX = "proc://semcod-fixmem/"


def _load_manifest() -> dict[str, Any]:
    raw = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        msg = "Manifest root must be a JSON object"
        raise TypeError(msg)
    return raw


def _resolve_runtime_ref(runtime_ref: str) -> Callable[..., Any]:
    src_root_str = str(SRC_ROOT)
    if src_root_str not in sys.path:
        sys.path.insert(0, src_root_str)

    rel_path, symbol_name = runtime_ref.split(":", maxsplit=1)
    prefix = "src/"
    if not rel_path.startswith(prefix):
        msg = f"Unexpected runtime ref root: {runtime_ref}"
        raise ValueError(msg)
    module_path = rel_path[len(prefix) :]
    if module_path.endswith("/__init__.py"):
        module_path = module_path[: -len("/__init__.py")]
    elif module_path.endswith(".py"):
        module_path = module_path[:-3]
    module_name = module_path.replace("/", ".")
    module = importlib.import_module(module_name)
    target = getattr(module, symbol_name)
    if not callable(target):
        msg = f"Runtime ref is not callable: {runtime_ref}"
        raise TypeError(msg)
    return target  # type: ignore[no-any-return]


def test_dockuri_manifest_structure_and_closed_schemas() -> None:
    manifest = _load_manifest()

    assert manifest["schema"] == EXPECTED_SCHEMA
    assert manifest["app"] == EXPECTED_APP
    assert manifest["version"] == EXPECTED_VERSION
    assert manifest["repository"] == EXPECTED_REPOSITORY
    assert manifest["authority"] == EXPECTED_AUTHORITY
    assert manifest["grants_execution_authority"] is False

    operations = manifest["operations"]
    assert isinstance(operations, list)
    assert len(operations) == 6

    seen_ids: set[str] = set()
    seen_uris: set[str] = set()
    for op in operations:
        assert isinstance(op, dict)
        op_id = op["id"]
        uri = op["uri"]
        description = op["description"]
        effects = op["effects"]
        runtime_ref = op["runtimeRef"]
        input_schema = op["inputSchema"]

        assert isinstance(op_id, str) and op_id
        assert op_id not in seen_ids
        seen_ids.add(op_id)

        assert isinstance(uri, str)
        assert uri.startswith(EXPECTED_URI_PREFIX)
        assert uri.endswith("/v1")
        assert uri not in seen_uris
        seen_uris.add(uri)

        assert isinstance(description, str) and description

        assert isinstance(effects, list) and effects
        assert set(effects).issubset(ALLOWED_EFFECTS)

        assert isinstance(runtime_ref, str) and ":" in runtime_ref
        rel_path, symbol_name = runtime_ref.split(":", maxsplit=1)
        assert (REPO_ROOT / rel_path).is_file()
        assert symbol_name

        assert isinstance(input_schema, dict)
        assert input_schema["type"] == "object"
        assert input_schema["additionalProperties"] is False
        assert isinstance(input_schema["properties"], dict)


def test_runtime_refs_resolve_and_invoke_all_six_operations() -> None:
    manifest = _load_manifest()
    by_id: dict[str, Callable[..., Any]] = {}
    for op in manifest["operations"]:
        by_id[op["id"]] = _resolve_runtime_ref(op["runtimeRef"])

    info = by_id["read_fixmem_api_info"]()
    assert info["schema"] == "fixmem.api/v1"
    assert isinstance(info["exports"], list) and info["exports"]

    snap = by_id["capture_fixmem_memory_snapshot"]()
    assert isinstance(snap, dict)
    assert {
        "ram_total_bytes",
        "ram_available_bytes",
        "swap_total_bytes",
    }.issubset(snap.keys())

    policy = by_id["evaluate_fixmem_swap_policy"](snap)
    assert isinstance(policy, dict)
    assert policy["apply_authorized"] is False
    assert isinstance(policy["target"], int)

    parse_size = by_id["parse_fixmem_size"]
    assert parse_size("256MB") == 256000000

    parse_vmswap = by_id["parse_fixmem_proc_vmswap_bytes"]
    assert parse_vmswap("Name:\tpy\nVmSwap:\t128 kB\n") == 131072

    match_pattern = by_id["match_fixmem_pattern"]
    assert match_pattern("*.pyc", "foo.pyc") is True
    assert match_pattern("*.pyc", "foo.py") is False
