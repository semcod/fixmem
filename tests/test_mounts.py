import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, compose, diagnostics, index, storage


class MountTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def declare(self, *names):
        cachefile.write_cache(self.root, [
            {"pattern": name, "kind": "directory", "disposition": "generated",
             "cleanup": "after-success", "reason": "test"} for name in names
        ])

    def test_bind_mount_protection(self):
        (self.root / "compose.yaml").write_text("""
services:
  app:
    volumes:
      - ./.pytest_cache/state:/data:ro
      - type: bind
        source: ./persistent
        target: /app
      - type: tmpfs
        target: /tmp
      - db:/db
volumes:
  db: {}
""")
        (self.root / ".pytest_cache/state").mkdir(parents=True)
        (self.root / "persistent/__pycache__").mkdir(parents=True)
        self.declare()
        report = audit.audit_project(self.root)
        self.assertEqual(report["compose"]["temporaryMounts"], 1)
        self.assertEqual(report["compose"]["volumeMounts"], 1)
        self.assertEqual(len(report["undeclared"]), 2)
        self.assertTrue(all(c["protection"] == "compose-bind" for c in report["undeclared"]))
        self.assertEqual(audit.write_cache_suggestions(self.root, include_review=True)["added"], 0)
        for name in (".pytest_cache", "persistent/__pycache__"):
            cachefile.add_entry(self.root, {"pattern": name, "kind": "directory",
                "disposition": "generated", "cleanup": "after-success", "reason": "test"})
            self.assertEqual(diagnostics.classify_path(self.root / name)["classification"], "protected")
            self.assertFalse(diagnostics.explain_path(self.root / name)["removableByClean"])
        plan = storage.cleanup_plan(self.root, process_snapshot=(set(), 0))
        self.assertFalse(plan["candidates"])
        self.assertEqual([row["reason"] for row in plan["skipped"]], ["compose-bind"] * 2)

    def test_unknown_sources_block_planning(self):
        (self.root / "__pycache__").mkdir()
        self.declare("__pycache__")
        for text in ("services: [", "services: {app: {volumes: ['${ROOT}:/data']}}",
                     "services: {app: {volumes: &v []}, db: {volumes: *v}}"):
            (self.root / "docker-compose.yml").write_text(text)
            plan = storage.cleanup_plan(self.root, process_snapshot=(set(), 0))
            self.assertEqual(plan["skipped"][0]["reason"], "compose-unverified")

    def test_named_and_tmpfs_mounts_do_not_protect_unrelated_paths(self):
        (self.root / "compose.yml").write_text("services: {app: {tmpfs: /tmp, volumes: ['db:/data']}}")
        self.assertIsNone(compose.inspect(self.root).reason(self.root / "db"))

    def test_metadata_and_hard_link_changes(self):
        path = self.root / "file"
        path.write_text("test")
        with patch.object(index, "_mount_ids", return_value={"/": 1, str(path): 42}):
            report = index.build_index(self.root)
            os.link(path, self.root / "other")
            retry = index.build_index(self.root)
            self.assertEqual(retry["changed"], 1)
            self.assertEqual(retry["added"], 1)
            self.assertEqual(index.build_index(self.root)["reused"], 2)
        with closing(sqlite3.connect(report["database"])) as db:
            rows = db.execute("SELECT blocks,ctime_ns,nlink,mount_id FROM entries ORDER BY path").fetchall()
        info = path.stat()
        self.assertEqual(rows, [(info.st_blocks, info.st_ctime_ns, 2, mid) for mid in (42, 1)])

    def test_upgrade_preserves_inventory_until_complete(self):
        db = self.root / index.INDEX_RELATIVE_PATH
        db.parent.mkdir()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE entries(root, path, kind, size, mtime_ns, dev, ino, updated_at, generation, PRIMARY KEY(root,path))")
            conn.execute("INSERT INTO entries VALUES (?, 'previous', 'file', 1, 0, 0, 0, 0, 0)", (str(self.root),))
            conn.execute("CREATE TABLE pending(id INTEGER PRIMARY KEY, root, path)")
            conn.execute("INSERT INTO pending VALUES (1, ?, 'gone')", (str(self.root),))
            conn.commit()
        stopped = index.build_index(self.root, resume=True, max_memory_mb=0)
        self.assertFalse(stopped["resumed"])
        self.assertEqual(stopped["rootEntries"], 1)
        self.assertEqual(stopped["removed"], 0)
        self.assertEqual(index.build_index(self.root, resume=True)["removed"], 1)
