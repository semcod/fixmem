from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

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
CLOSED_PRIMITIVE_TYPES = frozenset({"string", "integer", "number", "boolean", "null"})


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


def _assert_schema_closed(schema: Any, path: str = "$") -> None:
    assert isinstance(schema, dict), f"{path}: schema must be an object"
    if "anyOf" in schema:
        branches = schema["anyOf"]
        assert isinstance(branches, list) and branches, f"{path}: anyOf must be non-empty list"
        for idx, branch in enumerate(branches):
            _assert_schema_closed(branch, f"{path}.anyOf[{idx}]")
        return

    schema_type = schema.get("type")
    if schema_type == "object":
        assert schema.get("additionalProperties") is False, (
            f"{path}: object schema must set additionalProperties=false"
        )
        props = schema.get("properties")
        assert isinstance(props, dict), f"{path}: object schema must declare properties"
        for prop_name, prop_schema in props.items():
            _assert_schema_closed(prop_schema, f"{path}.properties.{prop_name}")
        return

    if schema_type == "array":
        assert "items" in schema, f"{path}: array schema must declare typed items"
        _assert_schema_closed(schema["items"], f"{path}.items")
        return

    assert schema_type in CLOSED_PRIMITIVE_TYPES, (
        f"{path}: unsupported or unclosed schema type {schema_type!r}"
    )


def _validate_against_schema(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    if "anyOf" in schema:
        errors: list[str] = []
        for branch in schema["anyOf"]:
            try:
                _validate_against_schema(value, branch, path)
                return
            except AssertionError as exc:
                errors.append(str(exc))
        raise AssertionError(f"{path}: value {value!r} matched no anyOf branch: {errors}")

    if "const" in schema:
        expected = schema["const"]
        assert type(value) is type(expected) and value == expected, (
            f"{path}: expected const {expected!r}, got {value!r}"
        )

    schema_type = schema.get("type")
    if schema_type == "null":
        assert value is None, f"{path}: expected null, got {value!r}"
        return

    if schema_type == "boolean":
        assert isinstance(value, bool), f"{path}: expected boolean, got {type(value).__name__}"
        return

    if schema_type == "integer":
        assert isinstance(value, int) and not isinstance(value, bool), (
            f"{path}: expected integer, got {type(value).__name__}"
        )
        if "minimum" in schema:
            assert value >= schema["minimum"], f"{path}: {value} < minimum {schema['minimum']}"
        if "maximum" in schema:
            assert value <= schema["maximum"], f"{path}: {value} > maximum {schema['maximum']}"
        return

    if schema_type == "number":
        assert isinstance(value, (int, float)) and not isinstance(value, bool), (
            f"{path}: expected number, got {type(value).__name__}"
        )
        if "minimum" in schema:
            assert value >= schema["minimum"], f"{path}: {value} < minimum {schema['minimum']}"
        if "maximum" in schema:
            assert value <= schema["maximum"], f"{path}: {value} > maximum {schema['maximum']}"
        return

    if schema_type == "string":
        assert isinstance(value, str), f"{path}: expected string, got {type(value).__name__}"
        if "minLength" in schema:
            assert len(value) >= schema["minLength"], (
                f"{path}: string length {len(value)} < minLength {schema['minLength']}"
            )
        return

    if schema_type == "array":
        assert isinstance(value, list), f"{path}: expected array, got {type(value).__name__}"
        item_schema = schema["items"]
        for idx, item in enumerate(value):
            _validate_against_schema(item, item_schema, f"{path}[{idx}]")
        return

    if schema_type == "object":
        assert isinstance(value, dict), f"{path}: expected object, got {type(value).__name__}"
        props = schema["properties"]
        for req in schema.get("required", ()):
            assert req in value, f"{path}: missing required key {req!r}"
        if schema.get("additionalProperties") is False:
            extra = set(value.keys()) - set(props.keys())
            assert not extra, f"{path}: unexpected extra keys {sorted(extra)}"
        for key, item in value.items():
            if key in props:
                _validate_against_schema(item, props[key], f"{path}.{key}")
        return

    raise AssertionError(f"{path}: unsupported schema type {schema_type!r}")


def _output_schemas_by_id() -> dict[str, dict[str, Any]]:
    manifest = _load_manifest()
    return {op["id"]: op["outputSchema"] for op in manifest["operations"]}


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
        output_schema = op["outputSchema"]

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

        _assert_schema_closed(output_schema, f"{op_id}.outputSchema")


def test_runtime_refs_resolve_and_invoke_all_six_operations() -> None:
    manifest = _load_manifest()
    by_id: dict[str, Callable[..., Any]] = {}
    schemas: dict[str, dict[str, Any]] = {}
    for op in manifest["operations"]:
        by_id[op["id"]] = _resolve_runtime_ref(op["runtimeRef"])
        schemas[op["id"]] = op["outputSchema"]

    info = by_id["read_fixmem_api_info"]()
    _validate_against_schema(info, schemas["read_fixmem_api_info"])
    assert info["schema"] == "fixmem.api/v1"
    assert isinstance(info["exports"], list) and info["exports"]

    snap = by_id["capture_fixmem_memory_snapshot"]()
    _validate_against_schema(snap, schemas["capture_fixmem_memory_snapshot"])
    assert {
        "ram_total_bytes",
        "ram_available_bytes",
        "swap_total_bytes",
    }.issubset(snap.keys())

    policy = by_id["evaluate_fixmem_swap_policy"](snap)
    _validate_against_schema(policy, schemas["evaluate_fixmem_swap_policy"])
    assert policy["apply_authorized"] is False
    assert isinstance(policy["target"], int)

    parsed_size = by_id["parse_fixmem_size"]("256MB")
    _validate_against_schema(parsed_size, schemas["parse_fixmem_size"])
    assert parsed_size == 256000000

    parsed_vmswap = by_id["parse_fixmem_proc_vmswap_bytes"]("Name:\tpy\nVmSwap:\t128 kB\n")
    _validate_against_schema(parsed_vmswap, schemas["parse_fixmem_proc_vmswap_bytes"])
    assert parsed_vmswap == 131072

    matched_true = by_id["match_fixmem_pattern"]("*.pyc", "foo.pyc")
    matched_false = by_id["match_fixmem_pattern"]("*.pyc", "foo.py")
    _validate_against_schema(matched_true, schemas["match_fixmem_pattern"])
    _validate_against_schema(matched_false, schemas["match_fixmem_pattern"])
    assert matched_true is True
    assert matched_false is False


def test_output_schema_validator_rejects_invalid_payloads() -> None:
    schemas = _output_schemas_by_id()

    # Undeclared extra key
    with pytest.raises(AssertionError, match="unexpected extra keys"):
        _validate_against_schema(
            {
                "schema": "fixmem.api/v1",
                "apiVersion": "1",
                "packageVersion": "0.3.0",
                "exports": ["api_info"],
                "unexpected": True,
            },
            schemas["read_fixmem_api_info"],
        )

    # Missing required field
    with pytest.raises(AssertionError, match="missing required key"):
        _validate_against_schema(
            {
                "schema": "fixmem.api/v1",
                "apiVersion": "1",
                "exports": ["api_info"],
            },
            schemas["read_fixmem_api_info"],
        )

    # Out-of-range numeric value
    with pytest.raises(AssertionError, match="> maximum"):
        _validate_against_schema(
            {
                "ram_total_bytes": 100,
                "ram_available_bytes": 50,
                "ram_used_bytes": 50,
                "ram_percent": 150.0,
                "swap_total_bytes": 0,
                "swap_used_bytes": 0,
                "swap_percent": 0.0,
                "memory_pressure_full_avg10": None,
                "swappiness": 60,
            },
            schemas["capture_fixmem_memory_snapshot"],
        )

    # Non-authority invariant: apply_authorized must be false
    with pytest.raises(AssertionError, match="expected const False"):
        _validate_against_schema(
            {
                "available_percent": 50.0,
                "current": 10,
                "target": 1,
                "apply_authorized": True,
                "note": "must stay advisory",
            },
            schemas["evaluate_fixmem_swap_policy"],
        )

    # Wrong primitive types (bool is not integer, negative size rejected)
    with pytest.raises(AssertionError, match="expected integer"):
        _validate_against_schema(True, schemas["parse_fixmem_size"])

    with pytest.raises(AssertionError, match="< minimum"):
        _validate_against_schema(-1, schemas["parse_fixmem_proc_vmswap_bytes"])

    with pytest.raises(AssertionError, match="expected boolean"):
        _validate_against_schema("true", schemas["match_fixmem_pattern"])
