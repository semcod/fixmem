"""Bounded lookups over Git's NUL-separated, byte-sorted tracked names."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import weakref
from bisect import bisect_left
from operator import itemgetter
from typing import BinaryIO

from .budget import BudgetExceeded, ScanBudget

PAGE_BYTES = 64 << 10

# Set limits after exec into isolated Python. preexec_fn can deadlock
# applications using the library from more than one thread.
_LIMIT_HELPER = """
import os, resource, sys
cap = int(sys.argv[1])
arguments = tuple(map(os.fsencode, sys.argv[2:]))
for current in resource.getrlimit(resource.RLIMIT_AS):
    if current >= 0:
        cap = min(cap, current)
try:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    os.execv(arguments[0], arguments)
except BaseException:
    os._exit(125)
"""


def limited_command(command: list[str], headroom: int) -> list[str]:
    if not sys.platform.startswith("linux") or not sys.executable:
        raise BudgetExceeded("memory-unavailable")
    # PATH lookup in execvp can import modules after the helper's address
    # space has already been capped. Exit 1 would mean "no match" to Git.
    program = shutil.which(command[0])
    if not program:
        raise BudgetExceeded("git-limited-query-failed")
    return [sys.executable, "-I", "-S", "-c", _LIMIT_HELPER, str(headroom),
            os.path.abspath(program), *command[1:]]


class Listings:
    """One anonymous file and one decoded page shared by a workspace."""

    def __init__(self) -> None:
        self.file: BinaryIO = tempfile.TemporaryFile()
        self._close = weakref.finalize(self, self.file.close)
        self._cached: tuple[int, list[bytes]] | None = None

    def close(self) -> None:
        self._close()

    def index(self, start: int, budget: ScanBudget | None = None) -> Listing:
        end = self.file.seek(0, os.SEEK_END)
        pages = []
        while start < end:
            if budget:
                budget.check_report()
            self.file.seek(start)
            block = self.file.read(min(PAGE_BYTES, end - start))
            length = block.rfind(b"\0") + 1
            if not length:
                raise ValueError("truncated or overlong git ls-files record")
            names = block[:length - 1].split(b"\0")
            if not names[0] or names != sorted(names) or (pages and pages[-1][0] > names[0]):
                raise ValueError("malformed git ls-files order")
            pages.append((names[-1], start, length))
            start += length
        return Listing(self, pages)

    def page(self, offset: int, size: int) -> list[bytes]:
        if not self._cached or self._cached[0] != offset:
            self.file.seek(offset)
            data = self.file.read(size)
            if len(data) != size or not data.endswith(b"\0"):
                raise OSError("incomplete git lookup")
            self._cached = offset, data[:-1].split(b"\0")
        return self._cached[1]


class Listing:
    def __init__(self, source: Listings, pages: list[tuple[bytes, int, int]]) -> None:
        self.source = source
        self.pages = pages

    def _lower_bound(self, key: bytes) -> bytes:
        page = bisect_left(self.pages, key, key=itemgetter(0))
        if page == len(self.pages):
            return b""
        _, offset, size = self.pages[page]
        names = self.source.page(offset, size)
        return names[bisect_left(names, key)]

    def covers(self, path: str) -> bool:
        name = os.fsencode(path)
        if self._lower_bound(name) == name:
            return True
        prefix = name.rstrip(b"/") + b"/"
        return self._lower_bound(prefix).startswith(prefix)
