"""Conservative project-local Docker Compose mount inspection."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .fileio import regular_header

LIMIT = 512 * 1024
FILES = tuple(f"{base}{suffix}.{ext}" for base in ("compose", "docker-compose")
              for suffix in ("", ".override") for ext in ("yaml", "yml"))


@dataclass
class Mounts:
    binds: set[Path] = field(default_factory=set)
    unresolved: list[str] = field(default_factory=list)
    temporary: int = 0
    volumes: int = 0

    def reason(self, path: Path) -> str | None:
        if self.unresolved:
            return "compose-unverified"
        if any(path.is_relative_to(bind) or bind.is_relative_to(path) for bind in self.binds):
            return "compose-bind"
        return None

    def report(self, root: Path) -> dict:
        return {"projectBinds": sorted(str(path.relative_to(root)) for path in self.binds
                                       if path.is_relative_to(root)),
                "temporaryMounts": self.temporary, "volumeMounts": self.volumes,
                "unverifiedFiles": self.unresolved}


def _bind(root: Path, source: str, mounts: Mounts) -> None:
    if not isinstance(source, str) or not source or "$" in source or source.startswith("~"):
        raise ValueError("unresolved bind source")
    mounts.binds.add((root / source).resolve())


def _inspect(root: Path, data: dict, mounts: Mounts) -> None:
    if not isinstance(data, dict) or "include" in data:
        raise ValueError("unsupported Compose document")
    for volume in (data.get("volumes") or {}).values():
        if isinstance(volume, dict) and volume.get("driver_opts"):
            opts = volume["driver_opts"]
            if "bind" in str(opts.get("o", "")):
                _bind(root, opts.get("device"), mounts)
    for service in data.get("services", {}).values():
        if not isinstance(service, dict) or "extends" in service:
            raise ValueError("unresolved service")
        tmpfs = service.get("tmpfs", [])
        mounts.temporary += len(tmpfs) if isinstance(tmpfs, list) else 1
        entries = service.get("volumes", [])
        if not isinstance(entries, list):
            raise ValueError("invalid mounts")
        for item in entries:
            if isinstance(item, str):
                source, separator, _ = item.partition(":")
                if "$" in source or source.startswith("~"):
                    raise ValueError("unresolved volume")
                if separator and source.startswith(("/", ".")):
                    _bind(root, source, mounts)
                else:
                    mounts.volumes += 1
            elif isinstance(item, dict) and item.get("type") == "bind":
                _bind(root, item.get("source"), mounts)
            elif isinstance(item, dict) and item.get("type") == "tmpfs":
                mounts.temporary += 1
            elif isinstance(item, dict) and item.get("type") == "volume":
                mounts.volumes += 1
            else:
                raise ValueError("unsupported mount")


def inspect(root: Path) -> Mounts:
    mounts = Mounts()
    for name in FILES:
        path = root / name
        if not os.path.lexists(path):
            continue
        import yaml

        try:
            content = regular_header(path, LIMIT + 1)
            if not content or len(content) > LIMIT:
                raise ValueError("missing or oversized document")
            # Refuse aliases before construction to bound YAML expansion.
            if any(isinstance(event, yaml.events.AliasEvent) for event in yaml.parse(content, Loader=yaml.SafeLoader)):
                raise ValueError("unresolved alias")
            _inspect(root, yaml.safe_load(content), mounts)
        except (yaml.YAMLError, ValueError, OSError, RuntimeError, TypeError, AttributeError):
            mounts.unresolved.append(name)
    return mounts
