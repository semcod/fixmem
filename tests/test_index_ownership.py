import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import index, index_store
from fixmem.inventory import directory_stamp, open_snapshot


class IndexOwnershipTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        (self.root / "source").touch()
        self.db = self.top / "inventory.sqlite3"

    def test_foreign_schemas_are_rejected_before_journal_or_directory_writes(self):
        for number, sql in enumerate((
                "CREATE TABLE unrelated(example);",
                "CREATE TABLE pending(payload); INSERT INTO pending VALUES ('keep');",
                "CREATE TABLE meta(key, value); INSERT INTO meta VALUES('schema_version','2');"
                "CREATE TABLE pending(payload);",
                "CREATE TABLE meta(key, value); INSERT INTO meta VALUES('schema_version','7');",
                "CREATE TABLE meta(key, value); INSERT INTO meta VALUES('schema_version','999');",
                "PRAGMA application_id=4302; CREATE TABLE entries(payload);",
                "CREATE TABLE unrelated(payload); DROP TABLE unrelated;")):
            with self.subTest(sql=sql):
                database = self.top / str(number) / "data.sqlite"
                database.parent.mkdir()
                with closing(sqlite3.connect(database)) as conn:
                    conn.executescript(sql)
                original = database.read_bytes()
                with self.assertRaises(ValueError):
                    index.build_index(self.root, db_path=database, reset=True)
                self.assertEqual(list(database.parent.iterdir()), [database])
                self.assertEqual(original, database.read_bytes())

    def test_trigger_on_existing_inventory_is_rejected(self):
        index.build_index(self.root, db_path=self.db)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("CREATE TRIGGER unexpected AFTER INSERT ON meta BEGIN SELECT 1; END")
        before = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "unrecognized"):
            index.build_index(self.root, db_path=self.db)
        self.assertEqual(before, self.db.read_bytes())

    def test_existing_locks_and_orphaned_sidecars_fail_before_open(self):
        original = os.open
        for suffix in (".lock", "-wal", "-journal", "-shm"):
            with self.subTest(suffix=suffix):
                special = Path(str(self.db) + suffix)
                os.mkfifo(special)

                def safe_open(path, *args, **kwargs):
                    if Path(path).name == special.name:
                        raise AssertionError("FIFO was opened")
                    return original(path, *args, **kwargs)

                with patch.object(os, "open", safe_open), self.assertRaises(ValueError):
                    index.build_index(self.root, db_path=self.db)
                special.unlink()
                special.write_text("unrelated")
                with self.assertRaises(ValueError):
                    index.build_index(self.root, db_path=self.db)
                self.assertFalse(self.db.exists())
                self.assertEqual(special.read_text(), "unrelated")
                special.unlink()

    def test_index_may_not_scan_itself_or_use_reserved_state_files(self):
        for relative in ("cache.db", "custom/data.db", ".fixmem/.gitignore", ".fixmem/cleanup.lock", ".cache"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                index.build_index(self.root, db_path=self.root / relative)
        self.assertEqual(list(self.root.iterdir()), [self.root / "source"])
        target = self.root / ".fixmem" / "subdirectory" / "custom.db"
        first = index.build_index(self.root, db_path=target)
        self.assertEqual(first["rootEntries"], 1)
        self.assertEqual(index.build_index(self.root, db_path=target)["changed"], 0)
        self.assertEqual(target.stat().st_mode & 0o077, 0)
        with closing(sqlite3.connect(target)) as conn:
            self.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], index_store.APPLICATION_ID)

    def test_reset_pause_keeps_original_root_stamp_with_original_rows(self):
        baseline = index.build_index(self.root)
        original = directory_stamp(self.root)
        (self.root / "new").touch()
        stopped = index.build_index(self.root, reset=True, max_files=0)
        self.assertFalse(stopped["complete"])
        with self.assertRaisesRegex(ValueError, "superseded"), open_snapshot(baseline, [self.root]):
            self.fail("stale root was admitted")
        with closing(sqlite3.connect(baseline["database"])) as conn:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key=?",
                                          (f"root-stamp:{self.root}",)).fetchone(), (original,))
            self.assertEqual(conn.execute("SELECT path FROM entries").fetchall(), [("source",)])
        current = index.build_index(self.root, resume=True)
        self.assertTrue(current["complete"])
        with open_snapshot(current, [self.root]) as inventory:
            self.assertEqual(list(inventory.children(self.root, "file")), ["new", "source"])

    def test_root_listing_changed_before_publication_keeps_previous_generation(self):
        (self.root / "sub").mkdir()
        initial = index.build_index(self.root)
        original = index._scan_directory

        def changed(conn, root, relative, *args):
            result = original(conn, root, relative, *args)
            if relative:
                (root / "late").touch()
            return result

        with patch.object(index, "_scan_directory", changed):
            interrupted = index.build_index(self.root)
        self.assertFalse(interrupted["complete"])
        self.assertIn("root listing changed", interrupted["errors"][0])
        with closing(sqlite3.connect(initial["database"])) as conn:
            self.assertEqual(conn.execute("SELECT published,total FROM roots").fetchone(), (initial["generation"], 2))
        updated = index.build_index(self.root, resume=True)
        self.assertTrue(updated["restartedAfterChange"])
        self.assertEqual(updated["rootEntries"], 3)

    def test_unsafe_checkpoint_may_not_name_another_root(self):
        initial = index.build_index(self.root)
        index.build_index(self.root, max_files=0)
        with closing(sqlite3.connect(initial["database"])) as conn:
            conn.execute("UPDATE pending SET path=?", (str(self.top),))
            conn.commit()
        with self.assertRaisesRegex(ValueError, "unsafe checkpoint"), \
                patch.object(index, "_directory_entries", side_effect=AssertionError):
            index.build_index(self.root, resume=True)
        fresh = index.build_index(self.root)
        self.assertTrue(fresh["complete"])
        self.assertEqual(fresh["rootEntries"], 1)

    def test_replacing_a_directory_after_open_never_indexes_the_link_target(self):
        child = self.root / "child"
        child.mkdir()
        (child / "data").touch()
        external = self.top / "outside"
        external.mkdir()
        (external / "private").touch()
        baseline = index.build_index(self.root)
        original = os.scandir
        switched = False

        def switch(fd):
            nonlocal switched
            if isinstance(fd, int) and not switched and os.path.samestat(child.lstat(), os.fstat(fd)):
                switched = True
                child.rename(self.top / "saved")
                child.symlink_to(external, target_is_directory=True)
            return original(fd)

        with patch.object(os, "scandir", switch):
            interrupted = index.build_index(self.root)
        self.assertTrue(switched)
        self.assertFalse(interrupted["complete"])
        with closing(sqlite3.connect(baseline["database"])) as conn:
            names = [name for name, in conn.execute("SELECT path FROM versions")]
        self.assertIn("child/data", names)
        self.assertNotIn("child/private", names)
