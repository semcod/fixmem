import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import index, index_store, open_inventory


class VersionedInventoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.db = self.root / index.INDEX_RELATIVE_PATH

    def query(self, sql, args=()):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql, args).fetchall()

    def test_unchanged_rows_keep_their_ids_and_bytes(self):
        for i in range(60):
            (self.root / str(i)).write_text(str(i))
        first = index.build_index(self.root)
        sql = "SELECT * FROM versions ORDER BY id"
        rows = self.query(sql)
        second = index.build_index(self.root)
        self.assertEqual(self.query(sql), rows)
        self.assertGreater(second["generation"], first["generation"])
        self.assertEqual(self.query("SELECT DISTINCT generation FROM entries"), [(second["generation"],)])
        (self.root / "5").write_text("longer")
        third = index.build_index(self.root)
        self.assertEqual(third["reused"], 59)
        self.assertEqual(third["changed"], 1)
        self.assertEqual(len(set(rows) & set(self.query(sql))), 59)
        self.assertEqual(self.query("SELECT COUNT(*) FROM versions"), [(60,)])

    def test_previous_reader_remains_pinned_during_successful_publication(self):
        (self.root / "before").write_text("a")
        first = index.build_index(self.root)
        with open_inventory(first) as reader:
            (self.root / "before").rename(self.root / "after")
            second = index.build_index(self.root)
            self.assertEqual(reader.connection.execute("SELECT path FROM entries").fetchall(), [("before",)])
            self.assertEqual(self.query("SELECT path FROM entries"), [("after",)])
        self.assertEqual(second["removed"], 1)
        with self.assertRaises(ValueError), open_inventory(first):
            self.fail("old reports must not reopen an outdated inventory")

    def test_partial_reset_abandoned_in_favor_of_normal_scan(self):
        (self.root / "data").mkdir()
        (self.root / "data/payload").write_text("first")
        (self.root / "keep").touch()
        index.build_index(self.root)
        original = self.query("SELECT * FROM entries ORDER BY path")
        stopped = index.build_index(self.root, reset=True, max_files=2)
        self.assertFalse(stopped["complete"])
        self.assertEqual(original, self.query("SELECT * FROM entries ORDER BY path"))
        (self.root / "data/payload").write_text("new")
        current = index.build_index(self.root)
        self.assertEqual((current["changed"], current["reused"], current["rootEntries"]), (1, 2, 3))
        self.assertEqual(self.query("SELECT COUNT(*) FROM versions"), [(3,)])

    def test_read_error_then_changed_and_removed_subtrees(self):
        for name in ("bad[1]", "bad1", "turns-into-file"):
            (self.root / name / "nested").mkdir(parents=True)
            (self.root / name / "nested/child").touch()
        index.build_index(self.root)
        old = self.query("SELECT * FROM entries ORDER BY path")
        for name in ("bad[1]", "turns-into-file"):
            (self.root / name / "nested/child").unlink()
            (self.root / name / "nested").rmdir()
            (self.root / name).rmdir()
        (self.root / "turns-into-file").write_text("now a file")
        stopped = index.build_index(self.root, max_files=2)
        self.assertFalse(stopped["complete"])
        self.assertEqual(old, self.query("SELECT * FROM entries ORDER BY path"))
        with patch.object(index, "_scan_directory", side_effect=PermissionError("denied")):
            failed = index.build_index(self.root, resume=True)
        self.assertEqual(failed["errors"], ["denied"])
        self.assertEqual(old, self.query("SELECT * FROM entries ORDER BY path"))
        current = index.build_index(self.root, resume=True)
        self.assertEqual(current["rootEntries"], 4)
        self.assertEqual(current["removed"], 5)
        self.assertEqual(self.query("SELECT path FROM entries ORDER BY path"), [
            ("bad1",), ("bad1/nested",), ("bad1/nested/child",), ("turns-into-file",)
        ])

    def test_gc_interruption_cannot_invalidate_publication(self):
        (self.root / "data").write_text("old")
        index.build_index(self.root)
        (self.root / "data").write_text("new version")
        with patch.object(index_store, "collect", return_value=0):
            report = index.build_index(self.root)
        self.assertEqual(self.query("SELECT COUNT(*) FROM versions"), [(2,)])
        with open_inventory(report) as reader:
            self.assertEqual(reader.measure(self.root / "data")["logical_bytes"], 11)
        again = index.build_index(self.root)
        self.assertEqual((again["reused"], again["rootEntries"]), (1, 1))
        self.assertEqual(self.query("SELECT COUNT(*) FROM versions"), [(1,)])

    def test_two_roots_share_database_with_independent_checkpoints(self):
        a, b = self.root / "a", self.root / "b"
        for folder in (a, b):
            folder.mkdir()
            for name in ("foo", "bar", "baz"):
                (folder / name).write_text(folder.name)
            index.build_index(folder, db_path=self.db)
        partial = index.build_index(a, db_path=self.db, max_files=1)
        (b / "bar").unlink()
        other = index.build_index(b, db_path=self.db)
        final = index.build_index(a, db_path=self.db, resume=True)
        self.assertEqual((other["rootEntries"], other["removed"]), (2, 1))
        self.assertTrue(final["resumed"])
        self.assertEqual(final["generation"], partial["generation"])
        self.assertEqual((final["reused"], final["rootEntries"]), (2, 3))

    def test_migrate_v2_stack_without_executing_a_stale_resume(self):
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO meta VALUES('schema_version','2');
                CREATE TABLE entries(root, path, kind, size, mtime_ns, dev, ino,
                                     updated_at, generation, PRIMARY KEY(root,path));
                CREATE TABLE scan_state(root TEXT PRIMARY KEY, generation, stack, started_at);
            """)
            db.execute("INSERT INTO scan_state VALUES(?,9,'[\"../outside\"]',0)", (str(self.root),))
            db.execute("INSERT INTO entries VALUES(?,'gone','directory',1,0,1,1,0,8)", (str(self.root),))
            db.execute("INSERT INTO entries VALUES(?,'gone/child','file',1,0,1,2,0,8)", (str(self.root),))
            db.commit()
        stopped = index.build_index(self.root, resume=True, max_files=0)
        self.assertFalse(stopped["resumed"])
        self.assertEqual(self.query("SELECT parent FROM entries ORDER BY path"), [("",), ("gone",)])
        final = index.build_index(self.root, resume=True)
        self.assertEqual((final["rootEntries"], final["removed"]), (0, 2))

    def test_foreign_db_not_overwritten(self):
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE unrelated(example)")
        with self.assertRaisesRegex(ValueError, "unrecognized"):
            index.build_index(self.root, reset=True)
        self.assertEqual(self.query("SELECT name FROM sqlite_master WHERE type='table'"), [("unrelated",)])

    def test_interruption_at_publication_retries_without_rescanning(self):
        target = self.root / "payload"
        target.write_text("before")
        first = index.build_index(self.root)
        target.write_text("after")
        publish = index_store.publish

        def interrupt(db, root, generation):
            publish(db, root, generation)
            raise KeyboardInterrupt

        with patch.object(index_store, "publish", interrupt), self.assertRaises(KeyboardInterrupt):
            index.build_index(self.root)
        self.assertEqual(self.query("SELECT generation,size FROM entries"), [(first["generation"], 6)])
        with patch.object(index, "_scan_directory", side_effect=AssertionError("unexpected rescan")):
            resumed = index.build_index(self.root, resume=True)
        self.assertTrue(resumed["resumed"] and resumed["complete"])
        self.assertEqual(self.query("SELECT generation,size FROM entries"), [(resumed["generation"], 5)])
