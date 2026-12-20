"""Acceptance checks for durable scans under real SQLite and process failures."""

import os
import selectors
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from fixmem import events, index


@unittest.skipUnless(os.name == "posix", "the index requires descriptor-relative access")
class IndexFaults(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        self.child = self.root / "nested"
        self.child.mkdir()
        (self.child / "data").write_text("baseline")
        self.db = self.top / "inventory.sqlite3"

    def scan(self, **options):
        return index.build_index(self.root, db_path=self.db, **options)

    def published(self):
        with closing(sqlite3.connect(self.db)) as connection:
            generation, total = connection.execute("SELECT published,total FROM roots").fetchone()
            rows = connection.execute("SELECT path,size FROM entries ORDER BY path").fetchall()
            return generation, total, rows

    @unittest.skipIf(getattr(os, "geteuid", lambda: 0)() == 0, "root bypasses directory permissions")
    def test_denial_plus_requested_pause_cannot_forget_a_durable_error(self):
        self.scan()
        original = self.published()
        self.child.chmod(0)
        try:
            denied = self.scan(reset=True)
            self.assertEqual(denied["stoppedReason"], "unreadable")
            self.assertTrue(denied["errors"])
            paused = self.scan(resume=True, max_files=0)
            self.assertEqual(paused["stoppedReason"], "max-files")
            self.assertEqual(paused["errors"], denied["errors"])
            self.assertEqual(self.published(), original)
        finally:
            self.child.chmod(0o700)
        complete = self.scan(resume=True)
        self.assertTrue(complete["complete"])
        self.assertEqual(complete["generation"], denied["generation"])
        self.assertFalse(complete["errors"])
        self.assertEqual(self.published()[1:], original[1:])

    def test_sqlite_full_mid_reset_preserves_active_rows_and_can_resume(self):
        self.scan()
        original = self.published()
        for number in range(250):
            (self.child / (str(number) + "x" * 100)).touch()
        connect = index._connect

        def limited(*args, **kwargs):
            db = connect(*args, **kwargs)
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={pages + 2}")
            return db

        with patch.object(index, "_connect", side_effect=limited):
            with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
                self.scan(reset=True)
        self.assertEqual(self.published(), original)
        done = self.scan(resume=True)
        self.assertTrue(done["complete"])
        self.assertEqual(done["rootEntries"], 252)
        self.assertEqual(self.published()[1], 252)

    def test_first_generation_resumes_after_writer_death_before_first_checkpoint_to_main(self):
        self._crash_and_resume(None)

    def test_second_writer_is_refused_and_process_death_releases_the_lock(self):
        self.scan()
        self._crash_and_resume(self.published())

    def _crash_and_resume(self, old):
        (self.child / "second").touch()
        script = """
import sys
from pathlib import Path
from fixmem import index
scan = index._scan_directory
def hold(connection, root, relative, generation, *args):
    if relative == 'nested':
        print(generation, flush=True)
        sys.stdin.readline()
    return scan(connection, root, relative, generation, *args)
index._scan_directory = hold
index.build_index(Path(sys.argv[1]), db_path=Path(sys.argv[2]), reset=True)
"""
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(self.root), str(self.db)],
            env={**os.environ, "PYTHONPATH": str(SRC)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True,
        )
        with process, selectors.DefaultSelector() as selector:
            try:
                selector.register(process.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(10), "writer did not reach its committed checkpoint")
                generation = int(process.stdout.readline())
                with self.assertRaisesRegex(ValueError, "writer already active"):
                    self.scan(reset=True)
                if old is not None:
                    self.assertEqual(self.published(), old)
            finally:
                process.kill()
                process.wait(timeout=10)
        self.assertGreater(Path(str(self.db) + "-wal").stat().st_size, 32)
        resumed = self.scan(resume=True)
        self.assertTrue(resumed["resumed"] and resumed["complete"])
        self.assertEqual(resumed["generation"], generation)
        self.assertEqual(self.published()[1], 3)

    def test_untrusted_pending_paths_are_checked_before_stat_or_watch(self):
        external = self.top / "outside"
        (external / "inside").mkdir(parents=True)
        (external / "inside/control").write_text("untouched")
        (self.root / "alias").symlink_to(external, target_is_directory=True)
        (self.root / ".git").mkdir()
        self.scan()
        baseline = self.published()
        original = index.directory_stamp

        def stamped(path):
            if path != self.root:
                self.fail(f"examined untrusted path {path} before checking checkpoint ancestry")
            return original(path)

        for path in ("alias/inside", ".git", ".", ".fixmem", "../outside"):
            with self.subTest(path=path):
                self.scan(max_files=0)
                with closing(sqlite3.connect(self.db)) as db:
                    db.execute("UPDATE pending SET path=?", (path,))
                    db.commit()
                with patch.object(index, "directory_stamp", side_effect=stamped), \
                        self.assertRaisesRegex(ValueError, "unsafe checkpoint|linked"):
                    self.scan(resume=True)
                self.assertEqual(self.published(), baseline)
        self.assertEqual((external / "inside/control").read_text(), "untouched")

    @unittest.skipUnless(sys.platform == "linux", "Linux inotify")
    def test_watch_never_follows_a_linked_parent_or_an_absolute_override(self):
        other = self.top / "other"
        (other / "folder").mkdir(parents=True)
        (self.root / "link").symlink_to(other)
        for name in ("link/folder", str(other / "folder"), "../other/folder"):
            stream = events.Events(self.root, set())
            self.addCleanup(stream.close)
            if stream.fd < 0:
                self.skipTest("inotify unavailable")
            with self.subTest(name=name), patch.object(stream, "_add", side_effect=AssertionError):
                stream.watch(name)
                self.assertEqual(stream.reason, "watch-failed")
                self.assertEqual(stream.fd, -1)
