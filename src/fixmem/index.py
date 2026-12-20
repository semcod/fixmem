"""Persistent incremental SQLite inventory index with checkpoint/resume."""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import time
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import index_store, observe
from .budget import ScanBudget
from .fileio import checked_path, pinned_directory
from .inventory import directory_signature, directory_stamp
from .mounts import identity as _mount_id, snapshot as _mount_ids

if TYPE_CHECKING:
    from .watch import InventoryWatch

DEFAULT_MAX_FILES = observe.DEFAULT_MAX_FILES
INDEX_RELATIVE_PATH = Path(".fixmem") / "index.sqlite3"


@contextmanager
def _writer(path: Path):
    """Keep a single writer across SQLite checkpoint commits and report updates."""
    if ".." in path.parts:
        raise ValueError("parent traversal in index path")
    with pinned_directory(path.parent, create=True) as parent:
        # Keep parent resolution fixed across lock and SQLite setup on Linux.
        anchor = Path(f"/proc/self/fd/{parent}")
        base = anchor if anchor.is_dir() else path.parent
        with _locked_database(base / path.name, manage_ignore=path.parent.name == ".fixmem") as connection:
            yield connection


def _regular_state(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"unsafe index file: {path}")
    return info


def _preflight(path: Path, *, manage_ignore: bool) -> os.stat_result | None:
    info = _regular_state(path)
    if manage_ignore:
        _regular_state(path.parent / ".gitignore")
    sidecars = [_regular_state(Path(str(path) + suffix)) for suffix in ("-wal", "-shm", "-journal")]
    if not info or not info.st_size:
        if any(sidecars):
            raise ValueError("orphaned index sidecars")
    elif not any(sidecars):
        # An immutable probe changes neither the header nor a foreign database's
        # directory. A live WAL must instead be checked through the normal reader.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            index_store.check_schema(db, allow_empty=False)
    return info


@contextmanager
def _locked_database(path: Path, *, manage_ignore: bool):
    try:
        import fcntl
    except ImportError as error:
        raise ValueError("indexing requires advisory file locks") from error
    lock = path.with_name(path.name + ".lock")
    before = _regular_state(lock)
    if before and before.st_size:
        raise ValueError(f"unsafe index lock: {lock}")
    if before is None:
        _preflight(path, manage_ignore=manage_ignore)
    try:
        create = os.O_CREAT | os.O_EXCL if before is None else 0
        fd = os.open(lock, create | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError as error:
        raise ValueError(f"unsafe or busy index lock: {lock}") from error
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size
                or (before is not None and not os.path.samestat(info, before))):
            raise ValueError(f"unsafe index lock: {lock}")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("index writer already active") from error
        if not os.path.samestat(info, lock.lstat()):
            raise ValueError("index lock changed during open")
        with closing(_connect(path, manage_ignore=manage_ignore)) as connection:
            yield connection
    finally:
        os.close(fd)


def _connect(path: Path, *, manage_ignore: bool) -> sqlite3.Connection:
    before = _preflight(path, manage_ignore=manage_ignore)
    if before is None:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            before = os.fstat(fd)
        finally:
            os.close(fd)
    connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=30)
    try:
        current = _regular_state(path)
        if current is None or not os.path.samestat(current, before):
            raise ValueError("index changed while opening")
        index_store.initialize(connection, allow_empty=not before.st_size)
        if manage_ignore:
            ignore = path.parent / ".gitignore"
            if _regular_state(ignore) is None:
                with ignore.open("x", encoding="utf-8") as stream:
                    stream.write("*\n")
        return connection
    except BaseException:
        connection.close()
        raise


def _next_generation(connection: sqlite3.Connection, root: str) -> int:
    key = f"generation:{root}"
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    generation = int(row[0]) + 1 if row else 1
    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(generation))
    )
    return generation


def _kind(info: os.stat_result) -> str:
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    if stat.S_ISREG(info.st_mode):
        return "file"
    return "other"


def _signature(info: os.stat_result, mount_id: int | None) -> tuple:
    return (_kind(info), info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino,
            info.st_blocks, info.st_ctime_ns, info.st_nlink, mount_id)


def signature(info: os.stat_result, path: Path, mounts: dict[str, int]) -> tuple:
    return _signature(info, _mount_id(path, mounts))


def _checkpoint_path(root: Path, relative: str) -> Path:
    if (not isinstance(relative, str) or "\x00" in relative or Path(relative).is_absolute()
            or relative == "." or ".." in Path(relative).parts
            or observe.OBSERVE_SKIP.intersection(Path(relative).parts)
            or (relative and Path(relative).as_posix() != relative)):
        raise ValueError("unsafe checkpoint directory")
    return root / relative


def _queued_path(db: sqlite3.Connection, root: Path, relative: str) -> Path:
    path = _checkpoint_path(root, relative)
    if relative and not db.execute(
        "SELECT 1 FROM versions v JOIN roots r ON v.root_id=r.id "
        "WHERE r.root=? AND v.path=? AND v.kind='directory' AND v.retired IS NULL",
        (str(root), relative),
    ).fetchone():
        raise ValueError("unsafe checkpoint directory outside the working inventory")
    return path


def _read_error(error: Exception, directory: str) -> str:
    """Keep the checkpoint writable even for filenames SQLite TEXT cannot hold."""
    if isinstance(error, UnicodeEncodeError):
        message = f"non-UTF-8 inventory path: {ascii(error.object)}"
    elif isinstance(error, OverflowError):
        message = f"inventory metadata out of range in {directory or '.'}: {error}"
    else:
        message = str(error)
    return message.encode("utf-8", "backslashreplace").decode("utf-8")[:2048]


@contextmanager
def _directory_entries(path: Path):
    with pinned_directory(path) as fd:
        opened = directory_signature(os.fstat(fd))
        with os.scandir(fd) as entries:
            yield opened, entries


def _scan_directory(connection: sqlite3.Connection, root: Path, relative: str,
                    generation: int, reset: bool, mounts: dict[str, int],
                    budget: ScanBudget, stamp: str | None) -> tuple[int, int, int, str | None, str]:
    """Stream a directory. The caller rolls back this unit on any read error."""
    current = _checkpoint_path(root, relative)
    stopped = None
    listing = index_store.Directory(connection, str(root), relative, generation, reset,
                                    stamp is not None, time.time())
    mount_id = _mount_id(current, mounts)
    prefix = str(current).rstrip("/") + "/"
    with _directory_entries(current) as (initial, iterator):
        if stamp is not None and stamp != initial:
            raise OSError(f"directory changed before resume: {current}")
        for entry in iterator:
            if entry.name in observe.OBSERVE_SKIP and entry.is_dir(follow_symlinks=False):
                continue
            path = entry.name if not relative else f"{relative}/{entry.name}"
            key = (str(root), path)
            stopped = budget.stop(boundary=False)
            if stopped and stopped != "max-files":
                break
            # scandir order is not stable. Never skip by ordinal on resume.
            old = listing.lookup(path)
            if listing.visited(old):
                stopped = None
                continue
            if stopped:
                break
            info = entry.stat(follow_symlinks=False)
            if budget.remaining is not None:
                budget.remaining -= 1
            details = _signature(info, mounts.get(prefix + entry.name, mount_id))
            if details[0] == "directory":
                connection.execute("INSERT INTO pending(root,path) VALUES (?,?)", key)
            listing.record(path, old, details)
    if directory_stamp(current) != initial:
        raise OSError(f"directory changed during scan: {current}")
    listing.finish(stopped is not None)
    return listing.added, listing.changed, listing.reused, stopped, initial


def build_index(root: Path, *, db_path: Path | None = None, max_files: int | None = DEFAULT_MAX_FILES,
                reset: bool = False, resume: bool = False,
                max_seconds: float | None = None,
                max_memory_mb: float | None = None, max_cpu_seconds: float | None = None,
                max_io_bytes: int | None = None) -> dict[str, Any]:
    budget = ScanBudget(max_files, max_seconds, max_memory_mb, max_cpu_seconds, max_io_bytes)
    return scan_with_budget(root, budget, db_path=db_path, reset=reset, resume=resume)


def scan_with_budget(root: Path, budget: ScanBudget, *, db_path: Path | None = None,
                     reset: bool = False, resume: bool = False,
                     resume_report: bool = False, watch: InventoryWatch | None = None,
                     capture_changes: bool = False) -> dict[str, Any]:
    root = Path(root).absolute()
    if checked_path(root) != root:
        raise ValueError("linked or noncanonical index root")
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    if reset and resume:
        raise ValueError("--reset and --resume cannot be combined")
    database = Path(db_path).expanduser().absolute() if db_path else root / INDEX_RELATIVE_PATH
    try:
        str(root).encode("utf-8")
        str(database).encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("index root and database paths must be UTF-8") from error
    if database.is_relative_to(root) and not database.is_relative_to(root / ".fixmem"):
        raise ValueError("use an index database under .fixmem or outside the indexed tree")
    if database.name in {".cache", ".gitignore", ".fixmem", "cleanup.lock"}:
        raise ValueError("reserved index database path")
    started = time.time()
    mounts = _mount_ids()
    temporary = watch.temporary if watch else None
    with (nullcontext(temporary) if temporary else _writer(database)) as connection:
        database_id = connection.execute("SELECT value FROM meta WHERE key='database-id'").fetchone()[0]
        # Bound dirty pages still waiting for the WAL when a scan stops.
        if budget.io_limit is not None:
            cache_kib = min(2048, max(32, budget.io_limit // (16 * 1024)))
            connection.execute(f"PRAGMA cache_size=-{cache_kib}")
            budget.reserve_wal = True
        # Serialize writers. Only a committed directory may leave the queue.
        connection.execute("BEGIN IMMEDIATE")
        key = (str(root),)
        # FIFO keeps an interrupted parent ahead of its newly queued children.
        pending_sql = "SELECT id,path,stamp FROM pending WHERE root=? ORDER BY id LIMIT 1"
        first = connection.execute(pending_sql, key).fetchone() if resume else None
        ready_key = f"ready:{root}"
        ready = bool(resume and first is None and connection.execute(
            "SELECT 1 FROM meta r JOIN meta g ON r.value=g.value WHERE r.key=? AND g.key=?",
            (ready_key, f"generation:{root}"),
        ).fetchone())
        resumed = first is not None or ready
        restarted = False
        reset_key = f"reset:{root}"
        stamp_key = f"root-stamp:{root}"
        pending_stamp = f"working-stamp:{root}"
        root_stamp = directory_stamp(root)
        report_only = False
        if resume and resume_report and not resumed:
            marker = connection.execute(
                "SELECT value FROM meta WHERE key=?", (f"audit-pending:{root}",)
            ).fetchone()
            if marker:
                current = connection.execute(
                    "SELECT count(*) FROM meta WHERE key IN (?,?) AND value=?",
                    (f"generation:{root}", f"complete:{root}", marker[0])
                ).fetchone()[0]
                report_only = resumed = current == 2
        if resumed:
            generation = int(connection.execute(
                "SELECT value FROM meta WHERE key=?", (f"generation:{root}",)
            ).fetchone()[0])
            reset = connection.execute(
                "SELECT value FROM meta WHERE key=?", (reset_key,)
            ).fetchone()[0] == "1"
            previous_stamp = connection.execute(
                "SELECT value FROM meta WHERE key=?", (stamp_key if report_only else pending_stamp,)
            ).fetchone()
            restarted = previous_stamp != (root_stamp,)
            if not restarted and first is not None:
                pending_path = _queued_path(connection, root, first[1])
                try:
                    current_stamp = directory_stamp(pending_path)
                    restarted = first[2] is not None and first[2] != current_stamp
                except (FileNotFoundError, NotADirectoryError):
                    restarted = True
                except OSError:
                    # An unreadable pending path must keep its error on a budget stop.
                    pass
            resumed = not restarted
        added = changed = reused = removed = scanned = 0
        if not resumed:
            report_only = ready = False
            connection.execute("DELETE FROM meta WHERE key IN (?,?)", (ready_key, f"audit-pending:{root}"))
            generation = _next_generation(connection, str(root))
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (pending_stamp, root_stamp))
            connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (reset_key, str(int(reset))))
            index_store.restart(connection, str(root))
            if watch and watch.prepare(connection, generation, mounts, budget):
                added, changed, reused, scanned = watch.counts
            else:
                connection.execute("INSERT INTO pending(root,path) VALUES (?, '')", key)
        stopped_reason = None
        directories = 0
        while row := connection.execute(pending_sql, key).fetchone():
            stopped_reason = budget.stop()
            if stopped_reason:
                break
            _queued_path(connection, root, row[1])
            if watch and watch.stream:
                watch.stream.watch(row[1])
            connection.execute("SAVEPOINT directory")
            try:
                new, modified, same, stopped_reason, stamp = _scan_directory(
                    connection, root, row[1], generation, reset, mounts, budget, row[2]
                )
            except (OSError, UnicodeError, OverflowError) as error:
                connection.execute("ROLLBACK TO directory")
                connection.execute("RELEASE directory")
                connection.execute("UPDATE pending SET error=? WHERE id=?", (_read_error(error, row[1]), row[0]))
                stopped_reason = "unreadable"
                break
            added += new
            changed += modified
            reused += same
            scanned += new + modified + same
            if stopped_reason:
                connection.execute("UPDATE pending SET stamp=? WHERE id=?", (stamp, row[0]))
                connection.execute("RELEASE directory")
                break
            connection.execute("DELETE FROM pending WHERE id=?", (row[0],))
            connection.execute("RELEASE directory")
            directories += 1
            # Keep durable progress even if the process exits between budget stops.
            if (directories == 1 or directories % 128 == 0) and connection.execute(
                    pending_sql, key).fetchone():
                connection.commit()
                connection.execute("BEGIN IMMEDIATE")
                latest = connection.execute(
                    "SELECT value FROM meta WHERE key=?", (f"generation:{root}",)
                ).fetchone()
                if int(latest[0]) != generation:
                    raise ValueError("index scan superseded by a newer generation")
        pending = connection.execute("SELECT COUNT(*) FROM pending WHERE root=?", key).fetchone()[0]
        if not pending and not report_only:
            try:
                if root_stamp != directory_stamp(root):
                    raise OSError("root listing changed during scan")
            except OSError as error:
                connection.execute("INSERT INTO pending(root,path,stamp,error) VALUES (?,'',?,?)",
                                   (str(root), root_stamp, _read_error(error, "")))
                pending, stopped_reason = 1, "unreadable"
        errors = [item[0] for item in connection.execute(
            "SELECT error FROM pending WHERE root=? AND error IS NOT NULL", key
        )]
        truncated = stopped_reason is not None and stopped_reason != "unreadable"
        complete = not pending and not errors and not truncated
        if complete and not report_only:
            if not ready:
                connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (ready_key, str(generation)))
                connection.commit()
                connection.execute("BEGIN IMMEDIATE")
            stopped_reason = budget.stop(report=True)
            if stopped_reason:
                complete, truncated = False, True
            else:
                index_store.publish(connection, str(root), generation)
                connection.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (stamp_key, root_stamp))
                connection.execute("DELETE FROM meta WHERE key IN (?,?)", (ready_key, pending_stamp))
        total, working, retired = connection.execute(
            "SELECT total,working,removed FROM roots WHERE root=?", key
        ).fetchone()
        if not complete and not total:
            total = working
        if complete and not reset and not report_only:
            removed = retired
        connection.commit()
        changes = None
        if capture_changes and complete:
            changes = index_store.changes(connection, str(root), generation, budget)
        # A retired row remains invisible even when collection is deferred.
        # Never charge an unbounded cleanup transaction to publication.
        if complete and not report_only:
            while index_store.collect(connection, str(root), generation) == 2048:
                if budget.stop(report=True):
                    break
    budget.reserve_wal = False
    return {
        "schema": "fixmem.index/v1",
        **({"changes": changes} if capture_changes else {}),
        "root": str(root),
        "database": None if temporary else str(database),
        "databaseId": database_id,
        "generation": generation,
        "resumed": resumed,
        "resumedReport": report_only,
        "restartedAfterChange": restarted,
        "complete": complete,
        "truncated": truncated,
        "stoppedReason": stopped_reason,
        "resources": budget.usage(),
        "pendingDirectories": pending,
        "errors": errors,
        "scanned": scanned,
        "added": added,
        "changed": changed,
        "reused": reused,
        "removed": int(removed),
        "rootEntries": int(total),
        "durationSeconds": round(time.time() - started, 3),
        "indexedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "projectDataReadOnly": True,
    }


def report_checkpoint(scan: dict[str, Any], *, pending: bool) -> None:
    """Never update a newer writer's checkpoint after a read-only audit."""
    with _writer(Path(scan["database"])) as connection:
        connection.execute("BEGIN IMMEDIATE")
        root = scan["root"]
        if connection.execute("SELECT value FROM meta WHERE key='database-id'").fetchone() != (scan["databaseId"],):
            raise ValueError("inventory database changed before checkpoint")
        generation = str(scan["generation"])
        marker = f"audit-pending:{root}"
        if pending:
            connection.execute(
                "INSERT OR REPLACE INTO meta(key,value) SELECT ?,value FROM meta WHERE key=? AND value=?",
                (marker, f"generation:{root}", generation),
            )
        else:
            connection.execute("DELETE FROM meta WHERE key=? AND value=?", (marker, generation))
        connection.commit()


def benchmark(root: Path, *, max_files: int = DEFAULT_MAX_FILES,
              max_seconds: float | None = None) -> dict[str, Any]:
    """Measure cold and warm incremental index scans and clean up the benchmark DB."""
    root = Path(root).absolute()
    state = root / ".fixmem"
    if root.resolve() != root or not root.is_dir() or state.is_symlink():
        raise ValueError(f"unsafe benchmark root: {root}")
    state.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bench-", dir=state) as folder:
        database = Path(folder) / "index.sqlite3"
        started = time.perf_counter()
        cold = build_index(root, db_path=database, max_files=max_files, max_seconds=max_seconds)
        cold_seconds = time.perf_counter() - started
        started = time.perf_counter()
        warm = build_index(root, db_path=database, max_files=max_files, max_seconds=max_seconds)
        warm_seconds = time.perf_counter() - started
        database_bytes = sum(
            Path(str(database) + suffix).stat().st_size
            for suffix in ("", "-wal", "-shm")
            if Path(str(database) + suffix).exists()
        )
    try:
        import resource
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    except (ImportError, OSError):
        peak_rss = observe.rss_bytes()
    entries = cold["rootEntries"]
    return {
        "schema": "fixmem.benchmark/v1",
        "root": str(root),
        "entries": entries,
        "coldSeconds": round(cold_seconds, 6),
        "warmSeconds": round(warm_seconds, 6),
        "coldEntriesPerSecond": round(entries / cold_seconds, 1) if cold_seconds > 0 else 0.0,
        "warmEntriesPerSecond": round(entries / warm_seconds, 1) if warm_seconds > 0 else 0.0,
        "warmReused": warm["reused"],
        "complete": cold["complete"] and warm["complete"],
        "coldStoppedReason": cold["stoppedReason"],
        "warmStoppedReason": warm["stoppedReason"],
        "databaseBytes": database_bytes,
        "peakRssBytes": peak_rss,
        "benchmarkDatabaseRemoved": True,
        "projectDataReadOnly": True,
    }
