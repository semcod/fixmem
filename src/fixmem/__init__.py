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
