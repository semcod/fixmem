"""A short-lived, ordered record of the names and identities checked before removal."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from collections.abc import Iterator


def stamp(info: os.stat_result, updates: LinkUpdates | None = None) -> bytes:
    # Path components never contain NUL. Decimal integers also handle unsigned
    # device and inode numbers that exceed the signed SQLite INTEGER range.
    links, ctime = updates.original(info) if updates else (info.st_nlink, info.st_ctime_ns)
    return b":".join(str(value).encode("ascii") for value in (
        info.st_dev, info.st_ino, info.st_mode, links, info.st_size,
        info.st_mtime_ns, ctime,
    ))


class LinkUpdates:
    """Map only exact post-unlink identities back to the link count and ctime in a plan."""

    def __init__(self) -> None:
        self.db: sqlite3.Connection | None = None

    def original(self, info: os.stat_result) -> tuple[int, int]:
        if self.db is not None and not stat.S_ISDIR(info.st_mode):
            row = self.db.execute("SELECT links,ctime FROM updates WHERE observed=?", (stamp(info),)).fetchone()
            if row is not None:
                return row[0], int(row[1])
        return info.st_nlink, info.st_ctime_ns

    def unlink(self, path, info: os.stat_result, *, dir_fd=None) -> None:
        if info.st_nlink <= 1:
            os.unlink(path, dir_fd=dir_fd)
            return
        if not hasattr(os, "O_NOFOLLOW") or (stat.S_ISLNK(info.st_mode) and not hasattr(os, "O_PATH")):
            raise OSError("cannot verify changes to multiply linked files")
        if self.db is None:
            self.db = sqlite3.connect("")
            self.db.execute("PRAGMA cache_size=-256")
            self.db.execute("CREATE TABLE updates (observed BLOB PRIMARY KEY, links INTEGER, ctime TEXT)")
        links, ctime = self.original(info)
        flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(path, flags, dir_fd=dir_fd)
        try:
            if stamp(info) != stamp(os.fstat(fd)):
                raise OSError("hard link changed before removal")
            os.unlink(path, dir_fd=dir_fd)
            after = os.fstat(fd)
            if (info.st_nlink != after.st_nlink + 1 or info.st_mode != after.st_mode
                    or info.st_size != after.st_size or info.st_mtime_ns != after.st_mtime_ns):
                raise OSError("hard link changed during removal")
            self.db.execute("DELETE FROM updates WHERE observed=?", (stamp(info),))
            self.db.execute("INSERT INTO updates VALUES (?,?,?)", (stamp(after), links, str(ctime)))
        finally:
            os.close(fd)

    def close(self) -> None:
        if self.db is not None:
            self.db.close()


class CheckedTree:
    """Keep the per-node details off the heap and expose only a digest in the plan."""

    def __init__(self, updates: LinkUpdates | None = None) -> None:
        self.links = updates or LinkUpdates()
        self.owns_links = updates is None
        self.db: sqlite3.Connection | None = None

    def add(self, parent: str, name: str, info: os.stat_result) -> None:
        if self.db is None:
            self.db = sqlite3.connect("")
            self.db.execute("PRAGMA cache_size=-512")
            self.db.execute("PRAGMA journal_mode=OFF")
            self.db.execute("CREATE TABLE checked (parent BLOB, name BLOB, stamp BLOB, "
                            "PRIMARY KEY(parent, name)) WITHOUT ROWID")
        self.db.execute("INSERT INTO checked VALUES (?,?,?)",
                        (os.fsencode(parent), os.fsencode(name), stamp(info, self.links)))

    def digest(self) -> str:
        value = hashlib.sha256()
        if self.db is not None:
            for row in self.db.execute("SELECT parent,name,stamp FROM checked ORDER BY parent,name"):
                value.update(b"\0".join(row) + b"\0")
        return value.hexdigest()

    def children(self, parent: str) -> Iterator[tuple[str, bytes]]:
        if self.db is not None:
            for name, metadata in self.db.execute(
                    "SELECT name,stamp FROM checked WHERE parent=? ORDER BY name", (os.fsencode(parent),)):
                yield os.fsdecode(name), metadata

    def close(self) -> None:
        if self.owns_links:
            self.links.close()
        if self.db is not None:
            self.db.close()
