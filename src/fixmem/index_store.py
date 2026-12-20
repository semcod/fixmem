"""Versioned SQLite storage for the inventory.

A row is visible from its birth generation up to (excluding) retirement.
Readers use the published generation. A single writer edits the next one.
Only the publication pointer needs to change at the end of a scan.
"""

from __future__ import annotations

import sqlite3

from .index_state import APPLICATION_ID
from .inventory import SCHEMA_VERSION

# Keep the original column order and names in the public read-only view.
_COLUMNS = ("path", "kind", "size", "mtime_ns", "dev", "ino", "updated_at",
            "parent", "blocks", "ctime_ns", "nlink", "mount_id")


def _schema(db: sqlite3.Connection) -> None:
    db.execute(
        "CREATE TABLE roots (id INTEGER PRIMARY KEY, root TEXT NOT NULL UNIQUE, "
        "published INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, "
        "working INTEGER NOT NULL DEFAULT 0, removed INTEGER NOT NULL DEFAULT 0)"
    )
    db.execute(
        "CREATE TABLE versions (id INTEGER PRIMARY KEY, root_id INTEGER NOT NULL, "
        "path TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL, "
        "mtime_ns INTEGER NOT NULL, dev INTEGER NOT NULL, ino INTEGER NOT NULL, "
        "updated_at REAL NOT NULL, parent TEXT NOT NULL, blocks INTEGER, ctime_ns INTEGER, "
        "nlink INTEGER, mount_id INTEGER, born INTEGER NOT NULL, retired INTEGER, "
        "UNIQUE(root_id,path,born))"
    )
    # Cover the generation predicate of the entries view during ordered
    # listings. Existing schema 7 indexes remain valid without a rebuild.
    db.execute("CREATE INDEX children ON versions(root_id,parent,kind,path,born,retired)")
    db.execute("CREATE INDEX births ON versions(root_id,born)")
    db.execute("CREATE INDEX retired_rows ON versions(root_id,retired) WHERE retired IS NOT NULL")
    # Disqualify the range on born for read planning. Otherwise SQLite
    # prefers the rollback index and scans the whole root per directory.
    db.execute(
        "CREATE VIEW entries AS SELECT r.root,v.path,v.kind,v.size,v.mtime_ns,v.dev,v.ino,"
        "v.updated_at,r.published AS generation,v.parent,v.blocks,v.ctime_ns,v.nlink,v.mount_id "
        "FROM roots r JOIN versions v ON v.root_id=r.id AND +v.born<=r.published "
        "AND (v.retired IS NULL OR v.retired>r.published)"
    )
    db.execute(
        "CREATE TABLE pending (id INTEGER PRIMARY KEY, root TEXT NOT NULL, "
        "path TEXT NOT NULL, stamp TEXT, error TEXT)"
    )
    db.execute("CREATE INDEX pending_root ON pending(root,id)")
    # Only unchanged entries in the single interrupted directory need a
    # durable cursor. New and modified rows already carry the generation.
    db.execute(
        "CREATE TABLE staged (root_id INTEGER NOT NULL, entry_id INTEGER NOT NULL, "
        "PRIMARY KEY(root_id,entry_id)) WITHOUT ROWID"
    )


def _upgrade(db: sqlite3.Connection) -> None:
    """Atomically import legacy published records, never a partial staging table."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if tables - {"meta", "pending", "entries", "staged", "scan_state"}:
        raise ValueError("unrecognized SQLite database, refusing index migration")
    legacy = "entries" in tables
    if legacy:
        columns = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
        if not {"root", *_COLUMNS[:7]} <= columns:
            raise ValueError("invalid legacy inventory schema")
        db.execute("ALTER TABLE entries RENAME TO previous_entries")
        db.execute("DROP INDEX IF EXISTS children")
    db.execute("DROP TABLE IF EXISTS scan_state")
    db.execute("DROP TABLE IF EXISTS pending")
    db.execute("DROP TABLE IF EXISTS staged")
    _schema(db)
    if legacy:
        db.execute(
            "INSERT INTO roots(root,published,total) SELECT root,"
            "COALESCE((SELECT CAST(value AS INTEGER) FROM meta WHERE key='complete:'||root),0),"
            "COUNT(*) FROM previous_entries GROUP BY root"
        )
        names = ",".join(_COLUMNS)
        fields = {name: "p." + name if name in columns else "NULL" for name in _COLUMNS}
        fields["parent"] = "legacy_parent(p.path)"
        db.create_function("legacy_parent", 1, lambda path: path.rpartition("/")[0])
        try:
            db.execute(
                f"INSERT INTO versions(root_id,born,{names}) SELECT r.id,r.published,{','.join(fields.values())} "
                "FROM previous_entries p JOIN roots r ON r.root=p.root"
            )
        finally:
            db.create_function("legacy_parent", 1, None)
        db.execute("DROP TABLE previous_entries")
        db.execute("DELETE FROM meta WHERE key LIKE 'audit-pending:%'")
    db.execute("INSERT OR REPLACE INTO meta VALUES('schema_version',?)", (SCHEMA_VERSION,))


def check_schema(db: sqlite3.Connection, *, allow_empty: bool) -> None:
    """Establish ownership before changing journal mode or starting a migration."""
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA application_id").fetchone()[0] not in (0, APPLICATION_ID):
        raise ValueError("unrecognized SQLite application, refusing inventory update")
    objects = set(db.execute("SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'"))
    if not objects and allow_empty:
        return
    tables = {name for kind, name in objects if kind == "table"}
    views = {name for kind, name in objects if kind == "view"}
    if any(kind == "trigger" for kind, _ in objects):
        raise ValueError("unrecognized trigger in SQLite inventory")
    if tables == {"entries", "pending"} and not views:
        # The earliest directory-queue layout predates the meta table.
        entries = list(db.execute("PRAGMA table_info(entries)"))
        if ([row[1] for row in entries] == ["root", *_COLUMNS[:7], "generation"]
                and [row[1] for row in entries if row[5]] == ["root", "path"]
                and [row[1] for row in db.execute("PRAGMA table_info(pending)")] == ["id", "root", "path"]):
            return
    if ("meta" not in tables
            or [row[1] for row in db.execute("PRAGMA table_info(meta)")] != ["key", "value"]):
        raise ValueError("unrecognized SQLite database, refusing inventory update")
    version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version:
        raise ValueError("unrecognized SQLite database without inventory version")
    if version[0] == SCHEMA_VERSION:
        if tables != {"meta", "roots", "versions", "pending", "staged"} or views != {"entries"}:
            raise ValueError("unrecognized inventory schema")
        for table, columns in (
            ("roots", {"id", "root", "published", "total", "working", "removed"}),
            ("versions", {"id", "root_id", "born", "retired", *_COLUMNS}),
            ("pending", {"id", "root", "path", "stamp", "error"}),
            ("staged", {"root_id", "entry_id"}),
        ):
            if {row[1] for row in db.execute(f"PRAGMA table_info({table})")} != columns:
                raise ValueError("invalid inventory table layout")
    elif version[0] in {"1", "2", "3", "4", "5", "6"}:
        fields = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
        if (views or "entries" not in tables or tables - {"meta", "pending", "entries", "staged", "scan_state"}
                or not {"root", *_COLUMNS[:7]} <= fields <= {"root", "generation", *_COLUMNS}):
            raise ValueError("unrecognized legacy inventory schema")
        for table, allowed in (("pending", {"id", "root", "path", "stamp", "error"}),
                               ("scan_state", {"root", "generation", "stack", "started_at"}),
                               ("staged", fields)):
            if table in tables and not {row[1] for row in db.execute(f"PRAGMA table_info({table})")} <= allowed:
                raise ValueError("unrecognized legacy checkpoint layout")
    else:
        raise ValueError("unsupported inventory schema")


def initialize(db: sqlite3.Connection, *, allow_empty: bool = True) -> None:
    check_schema(db, allow_empty=allow_empty)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("BEGIN IMMEDIATE")
    if db.execute("PRAGMA application_id").fetchone()[0] == 0:
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != SCHEMA_VERSION:
        if version and version[0] not in {"1", "2", "3", "4", "5", "6"}:
            raise ValueError("unsupported inventory schema")
        _upgrade(db)
    db.execute("CREATE INDEX IF NOT EXISTS shared_files ON versions(root_id) "
               "WHERE kind='file' AND nlink>1 AND retired IS NULL")
    db.execute("INSERT OR IGNORE INTO meta VALUES ('database-id', lower(hex(randomblob(16))))")
    db.execute("PRAGMA temp.cache_size=-1024")
    db.execute("CREATE TEMP TABLE seen (id INTEGER PRIMARY KEY)")
    db.commit()


def restart(db: sqlite3.Connection, root: str) -> None:
    """Abandon uncommitted changes for this root only, including retirements."""
    db.execute("INSERT OR IGNORE INTO roots(root) VALUES(?)", (root,))
    root_id, published = db.execute("SELECT id,published FROM roots WHERE root=?", (root,)).fetchone()
    db.execute("DELETE FROM versions WHERE root_id=? AND born>?", (root_id, published))
    db.execute("UPDATE versions SET retired=NULL WHERE root_id=? AND retired>?", (root_id, published))
    db.execute("UPDATE roots SET working=total,removed=0 WHERE id=?", (root_id,))
    db.execute("DELETE FROM staged WHERE root_id=?", (root_id,))
    db.execute("DELETE FROM pending WHERE root=?", (root,))


def publish(db: sqlite3.Connection, root: str, generation: int) -> None:
    db.execute("UPDATE roots SET published=?,total=working WHERE root=?", (generation, root))
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (f"complete:{root}", str(generation)))


def collect(db: sqlite3.Connection, root: str, generation: int) -> int:
    """Reclaim obsolete rows after publication, in separate bounded transactions."""
    root_id = db.execute("SELECT id FROM roots WHERE root=?", (root,)).fetchone()[0]
    deleted = db.execute(
        "DELETE FROM versions WHERE id IN (SELECT id FROM versions "
        "WHERE root_id=? AND retired<=? LIMIT 2048)", (root_id, generation)
    ).rowcount
    db.commit()
    return deleted


class Directory:
    """Track one listing with a disk-backed set of unchanged row IDs."""

    def __init__(self, db: sqlite3.Connection, root: str, parent: str, generation: int,
                 reset: bool, resuming: bool, timestamp: float):
        self.db = db
        self.root_id, total = db.execute("SELECT id,total FROM roots WHERE root=?", (root,)).fetchone()
        self.parent = parent
        self.generation = generation
        self.reset = reset
        self.resuming = resuming
        self.timestamp = timestamp
        self.has_previous = total > 0
        self.added = self.changed = self.reused = self.removed = self.new_paths = 0

    def lookup(self, path: str) -> tuple | None:
        if not self.has_previous and not self.resuming:
            return None
        return self.db.execute(
            "SELECT id,born,kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id,parent "
            "FROM versions WHERE root_id=? AND path=? AND retired IS NULL",
            (self.root_id, path)
        ).fetchone()

    def visited(self, old: tuple | None) -> bool:
        return bool(old and self.resuming and (
            old[1] == self.generation or self.db.execute(
                "SELECT 1 FROM staged WHERE root_id=? AND entry_id=?", (self.root_id, old[0])
            ).fetchone()
        ))

    def _retire_tree(self, path: str) -> None:
        # A directory can disappear or turn into a file. The range is literal,
        # including when the filename contains glob metacharacters.
        self.removed += self.db.execute(
            "UPDATE versions SET retired=? WHERE root_id=? AND path>=? AND path<? AND retired IS NULL",
            (self.generation, self.root_id, path + "/", path + "0")
        ).rowcount

    def record(self, path: str, old: tuple | None, signature: tuple) -> None:
        if old is not None and not self.reset and old[2:-1] == signature and old[-1] == self.parent:
            self.reused += 1
            self.db.execute("INSERT INTO seen(id) VALUES(?)", (old[0],))
            return
        if old is not None:
            self.db.execute("UPDATE versions SET retired=? WHERE id=?", (self.generation, old[0]))
            if old[2] == "directory" and signature[0] != "directory":
                self._retire_tree(path)
        else:
            self.new_paths += 1
        if old is None or self.reset:
            self.added += 1
        else:
            self.changed += 1
        self.db.execute(
            "INSERT INTO versions "
            "(root_id,path,kind,size,mtime_ns,dev,ino,blocks,ctime_ns,nlink,mount_id,updated_at,born,parent) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.root_id, path, *signature, self.timestamp, self.generation, self.parent)
        )

    def _retire_missing(self) -> None:
        predicate = (
            "root_id=? AND parent=? AND retired IS NULL AND +born<? "
            "AND id NOT IN (SELECT id FROM seen) "
            "AND id NOT IN (SELECT entry_id FROM staged WHERE root_id=?)"
        )
        params = (self.root_id, self.parent, self.generation, self.root_id)
        # Descendants are never siblings. Retiring them does not modify the
        # directory listing being iterated.
        for (path,) in self.db.execute(
            "SELECT path FROM versions WHERE kind='directory' AND " + predicate, params
        ):
            self._retire_tree(path)
        self.removed += self.db.execute(
            "UPDATE versions SET retired=? WHERE " + predicate, (self.generation, *params)
        ).rowcount

    def finish(self, interrupted: bool) -> None:
        if interrupted and self.reused:
            self.db.execute("INSERT INTO staged SELECT ?,id FROM seen", (self.root_id,))
        elif not interrupted and self.has_previous:
            self._retire_missing()
            if self.resuming:
                self.db.execute("DELETE FROM staged WHERE root_id=?", (self.root_id,))
        self.finish_point()

    def remove(self, row_id: int) -> None:
        self.db.execute("UPDATE versions SET retired=? WHERE id=?", (self.generation, row_id))
        self.removed += 1

    def finish_point(self) -> None:
        if self.reused:
            self.db.execute("DELETE FROM seen")
        if self.new_paths or self.removed:
            self.db.execute(
                "UPDATE roots SET working=working+?,removed=removed+? WHERE id=?",
                (self.new_paths - self.removed, self.removed, self.root_id)
            )


def changes(db: sqlite3.Connection, root: str, generation: int, budget) -> dict:
    """Diff just the versions changed in this transaction before collection."""
    root_id = db.execute("SELECT id FROM roots WHERE root=?", (root,)).fetchone()[0]
    params = (root_id, generation)
    result = {"created": {}, "modified": [], "deleted": [], "stoppedReason": None}
    # Drive each side from its generation. Without a birth constraint on
    # the matching path SQLite can scan the covering children index for
    # the entire root once per changed row. The previous version predates
    # this generation and its replacement, if any, starts in this one.
    for path, kind, before in db.execute(
        "SELECT n.path,n.kind,o.kind FROM versions n INDEXED BY births LEFT JOIN versions o "
        "ON o.root_id=n.root_id AND o.path=n.path AND o.born<n.born AND +o.retired=n.born "
        "WHERE n.root_id=? AND n.born=? AND n.retired IS NULL", params
    ):
        if reason := budget.stop(boundary=False, report=True):
            return {"stoppedReason": reason}
        if before is None:
            result["created"][path] = kind
        elif kind != "directory" or before != "directory":
            result["modified"].append(path)
    for (path,) in db.execute(
        "SELECT o.path FROM versions o INDEXED BY retired_rows "
        "WHERE o.root_id=? AND o.retired=? AND o.born<o.retired AND NOT EXISTS "
        "(SELECT 1 FROM versions n WHERE n.root_id=o.root_id AND n.path=o.path "
        "AND n.born=o.retired AND n.retired IS NULL)",
        params
    ):
        if reason := budget.stop(boundary=False, report=True):
            return {"stoppedReason": reason}
        result["deleted"].append(path)
    return result
