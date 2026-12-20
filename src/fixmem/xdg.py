"""Read-only XDG Base Directory discovery and classification."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any, Mapping

from .fileio import linked

POLICIES: dict[str, dict[str, Any]] = {
    "cache": {
        "classification": "generated", "disposition": "generated", "cleanup": "manual",
        "regenerable": True,
        "reason": "XDG cache entries are regenerable but may be required by an application; review before cleanup",
    },
    "state": {
        "classification": "evidence", "disposition": "evidence", "cleanup": "never",
        "regenerable": False,
        "reason": "XDG state stores logs, history and runtime state; durable evidence",
    },
    "data": {
        "classification": "durable", "disposition": "durable", "cleanup": "never",
        "regenerable": False,
        "reason": "XDG data stores application/user data; durable",
    },
    "config": {
        "classification": "durable", "disposition": "durable", "cleanup": "never",
        "regenerable": False,
        "reason": "XDG config stores user configuration; durable",
    },
}


def roots(env: Mapping[str, str] | None = None) -> dict[str, Path]:
    """Resolve XDG roots with the defaults from the XDG Base Directory spec."""
    values = os.environ if env is None else env
    try:
        home = Path(values.get("HOME") or Path.home()).expanduser()
        if not home.is_absolute():
            raise ValueError("relative home directory")
        home = home.resolve()

        def root(variable: str, default: Path) -> Path:
            raw = values.get(variable)
            return (Path(raw) if raw and Path(raw).is_absolute() else default).resolve()

        return {
            "cache": root("XDG_CACHE_HOME", home / ".cache"),
            "state": root("XDG_STATE_HOME", home / ".local" / "state"),
            "data": root("XDG_DATA_HOME", home / ".local" / "share"),
            "config": root("XDG_CONFIG_HOME", home / ".config"),
        }
    except (RuntimeError, OSError, ValueError) as error:
        raise ValueError("cannot determine XDG roots") from error


def _protected(reason: str) -> dict[str, Any]:
    return {"xdgKind": "protected", "reason": reason, "cleanup": "never", "regenerable": False,
            "classification": "protected", "disposition": "protected", "automatic_delete": False}


def classify_path(path: Path, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    try:
        target = Path(path).resolve()
        locations = roots(env)
    except (RuntimeError, OSError, ValueError):
        return _protected("xdg-unverified")
    selected: tuple[str, Path, Path] | None = None
    for kind, root in locations.items():
        if kind != "cache" and root != target and root.is_relative_to(target):
            return _protected("contains-xdg-durable")
        try:
            relative = target.relative_to(root)
        except ValueError:
            continue
        # A cache override cannot weaken the retention of a durable ancestor.
        if (selected is None or selected[0] == "cache"
                or (kind != "cache" and len(root.parts) >= len(selected[1].parts))):
            selected = (kind, root, relative)
    if selected is None:
        return None
    kind, root, relative = selected
    payload = {
        "xdgKind": kind,
        "xdgRoot": str(root),
        "xdgRelative": relative.as_posix() if relative.parts else ".",
        **POLICIES[kind],
    }
    if kind == "cache":
        payload["reviewRequired"] = True
    return payload


def is_durable_path(path: Path, env: Mapping[str, str] | None = None) -> bool:
    return retention_reason(path, env) is not None


def retention_reason(path: Path, env: Mapping[str, str] | None = None) -> str | None:
    info = classify_path(path, env)
    if not info or info["xdgKind"] == "cache":
        return None
    return info["reason"] if info["xdgKind"] == "protected" else "xdg-durable"


def cache_entries(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    locations = roots(env)
    root = locations["cache"]
    retained = [value for name, value in locations.items() if name != "cache"]
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return entries
    for child in children:
        try:
            info = child.lstat()
            if linked(info) or any(child.is_relative_to(r) or r.is_relative_to(child) for r in retained):
                continue
            is_dir = stat.S_ISDIR(info.st_mode)
            is_file = stat.S_ISREG(info.st_mode)
        except OSError:
            continue
        if not (is_dir or is_file):
            continue
        entries.append({
            "path": child.relative_to(root).as_posix(),
            "absolutePath": str(child),
            "kind": "directory" if is_dir else "file",
            "classification": "generated",
            "disposition": "generated",
            "cleanup": "manual",
            "regenerable": True,
            "reviewRequired": True,
            "source": "xdg-cache",
            "reason": "XDG cache entry; verify the owning application can recreate it before cleanup",
        })
    return entries


def report(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    root_map = roots(env)
    roots_payload = []
    for kind, path in root_map.items():
        policy = POLICIES[kind]
        roots_payload.append({
            "kind": kind,
            "path": str(path),
            "exists": path.exists(),
            "isDirectory": path.is_dir(),
            **policy,
        })
    entries = cache_entries(env)
    return {
        "schema": "fixmem.xdg/v1",
        "roots": roots_payload,
        "cacheEntries": entries,
        "summary": {
            "roots": len(roots_payload),
            "cacheEntries": len(entries),
        },
        "read_only": True,
    }
