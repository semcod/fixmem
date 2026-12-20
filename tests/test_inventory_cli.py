import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import accounting, cachefile, cli, index, open_inventory, profiles, safety
from fixmem.inventory import open_snapshot


class SnapshotCommands(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        self.output = self.root / "__pycache__"
        self.output.mkdir(parents=True)
        (self.output / "module.pyc").write_bytes(b"old")
        (self.root / ".pytest_cache").mkdir()
        (self.root / "build.py").write_text("open('runtime/feature', 'w')\n")
        cachefile.write_cache(self.root, [{
            "pattern": "**/__pycache__", "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "test",
        }])
        self.report = index.build_index(self.root)
        self.path = self.top / "inventory.json"
        self.path.write_text(json.dumps(self.report))
        self.database = Path(self.report["database"])

    def invoke(self, *args, status=0):
        stream = io.StringIO()
        with redirect_stdout(stream):
            code = cli.main(list(map(str, (*args, "--inventory", self.path, "--json"))))
        self.assertEqual(code, status, stream.getvalue())
        return stream.getvalue() if status else json.loads(stream.getvalue())

    def metadata(self):
        def stamp(path):
            info = path.stat()
            return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        return {p: stamp(p) for p in (self.root, *self.root.rglob("*"))}

    def test_complete_report_is_reused_by_existing_commands_without_writes(self):
        before = self.metadata()
        with patch.object(index, "build_index", side_effect=AssertionError), \
                patch.object(index, "scan_with_budget", side_effect=AssertionError), \
                patch.object(accounting, "live_files", side_effect=AssertionError), \
                patch.object(safety, "open_paths", return_value=(set(), 0)):
            listed = self.invoke("discover", self.root)
            scanned = self.invoke("scan", self.root)
            audit = self.invoke("audit", self.root, "--analyze")
            alias = self.invoke("cache", "audit", self.root)
            coverage = self.invoke("cache", "coverage", self.root)
            classification = self.invoke("classify", self.output, self.root)
            explanation = self.invoke("explain", self.output)
            analysis = self.invoke("analyze", self.root)
            optimized = self.invoke("optimize", self.root, "--target-free", "999TiB", status=1)
        self.assertEqual(self.metadata(), before)
        self.assertEqual(listed["projectCount"], 1)
        self.assertEqual(scanned["totals"]["logical_bytes"], 3)
        self.assertEqual(coverage["projects"][0]["declared"], 1)
        self.assertEqual(analysis["findings"][0]["path"], "runtime/feature")
        self.assertEqual(alias["discovered"], audit["discovered"])
        for row in [*scanned["entries"], *audit["undeclared"], *classification["results"],
                    explanation["classification"], *json.loads(optimized)["selected"]]:
            self.assertEqual(row["inventoryGeneration"], self.report["generation"])

    def test_no_live_listing_for_discovery_scan_or_analysis(self):
        with patch.object(os, "walk", side_effect=AssertionError), \
                patch.object(os, "scandir", side_effect=AssertionError), \
                patch.object(Path, "iterdir", side_effect=AssertionError):
            for args in (("discover", self.root, "--include-nested"), ("scan", self.root),
                         ("audit", self.root, "--analyze"), ("analyze", self.root)):
                self.invoke(*args)

    def test_wrong_report_wrong_root_incomplete_and_superseded(self):
        self.assertIn("outside", self.invoke("audit", self.top, status=1))
        self.assertIn("outside", self.invoke("classify", self.output, self.top, status=1))
        for report in ({}, dict(self.report, complete=False), dict(self.report, generation=True),
                       dict(self.report, rootEntries=0), dict(self.report, errors=["unreadable"]),
                       dict(self.report, databaseId="another"), dict(self.report, database=None),
                       dict(self.report, pendingDirectories=1)):
            self.path.write_text(json.dumps(report))
            self.invoke("audit", self.root, status=1)
        self.path.write_text(json.dumps(self.report))
        index.build_index(self.root)
        self.assertIn("superseded", self.invoke("audit", self.root, status=1))

    def test_id_collision_after_database_replacement(self):
        database = self.top / "another" / "inventory.db"
        other = index.build_index(self.root, db_path=database)
        self.assertEqual(other["generation"], self.report["generation"])
        self.assertNotEqual(other["databaseId"], self.report["databaseId"])
        self.assertFalse((database.parent / ".gitignore").exists())
        self.path.write_text(json.dumps(dict(self.report, database=str(database))))
        self.assertIn("identity changed", self.invoke("scan", self.root, status=1))

    def test_stale_root_and_stale_target_stop_without_a_live_fallback(self):
        (self.output / "new").touch()
        with patch.object(accounting, "live_files", side_effect=AssertionError):
            self.assertIn("refresh inventory", self.invoke("classify", self.output, status=1))
            self.assertIn("refresh inventory", self.invoke("scan", self.root, status=1))
        (self.root / "new-directory").mkdir()
        self.assertIn("listing has changed", self.invoke("discover", self.root, status=1))

    def test_in_place_declaration_edit_invalidates_indexed_diagnostics(self):
        manifest = self.root / ".cache"
        original = manifest.stat()
        manifest.write_text(manifest.read_text().replace('"test"', '"edit"'))
        os.utime(manifest, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertEqual(original.st_size, manifest.stat().st_size)
        for args in (["audit", self.root], ["classify", self.output], ["cache", "coverage", self.root],
                     ["scan", self.root], ["optimize", self.root, "--target-free", "1"]):
            with self.subTest(command=args[0]):
                self.assertIn("refresh inventory", self.invoke(*args, status=1))

    def test_policy_is_bound_to_report_and_generation_and_restart_on_resume(self):
        self.assertEqual(self.report["profileVersion"], profiles.PROFILE_VERSION)
        self.assertRegex(self.report["policySha256"], r"^[0-9a-f]{64}$")
        self.path.write_text(json.dumps(dict(self.report, policySha256="0" * 64)))
        self.assertIn("policy", self.invoke("audit", self.root, status=1))
        self.path.write_text(json.dumps(self.report))
        with patch.object(profiles, "PROFILE_VERSION", "test-change"):
            self.assertIn("policy", self.invoke("audit", self.root, status=1))
            cut = index.build_index(self.root, max_files=1)
            self.assertFalse(cut["complete"])
        fresh = index.build_index(self.root, resume=True)
        self.assertTrue(fresh["complete"])
        self.assertTrue(fresh["restartedAfterChange"])
        self.assertGreater(fresh["generation"], cut["generation"])

    def test_in_place_nested_config_change_invalidates_workspace_report(self):
        nested = self.root / "library"
        nested.mkdir()
        settings = nested / "package.json"
        settings.write_text('{"jest":{"cacheDirectory":"unit"}}')
        (nested / "unit").mkdir()
        cachefile.write_cache(nested, [])
        self.path.write_text(json.dumps(index.build_index(self.root)))
        settings.write_text('{"jest":{"cacheDirectory":"logs"}}')
        self.assertIn("refresh inventory", self.invoke("audit", self.root, "--recursive", "--include-nested", status=1))

    def test_busy_or_uncheckpointed_database_is_rejected(self):
        with index._writer(self.database):
            self.assertIn("writer active", self.invoke("audit", self.root, status=1))
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO meta VALUES('pending-test', 'one')")
            db.commit()
            self.assertIn("checkpoint", self.invoke("audit", self.root, status=1))
        db.close()

    def test_snapshot_rejects_writes_and_blocks_writers(self):
        before = self.metadata()
        for option in ("--write", "--incremental", "--resume"):
            self.assertIn("incompatible", self.invoke("audit", self.root, option, status=1))
        with open_snapshot(self.report, [self.output]) as snapshot:
            with self.assertRaises(sqlite3.OperationalError):
                snapshot.connection.execute("DELETE FROM meta")
            with self.assertRaisesRegex(ValueError, "writer already active"):
                index.build_index(self.root)
        self.assertEqual(self.metadata(), before)

    def test_unsafe_report_files_and_sidecars(self):
        outside = self.top / "outside"
        outside.touch()
        for suffix in ("-wal", "-journal", "-shm"):
            path = Path(str(self.database) + suffix)
            path.symlink_to(outside)
            self.assertIn("sidecar", self.invoke("audit", self.root, status=1))
            path.unlink()
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertIn("regular report", self.invoke("audit", self.root, status=1))
        self.assertEqual(outside.read_bytes(), b"")

    def test_subtree_root_cannot_be_a_link(self):
        folder = self.root / "linked"
        folder.symlink_to(self.top, target_is_directory=True)
        self.path.write_text(json.dumps(index.build_index(self.root)))
        self.assertIn("linked", self.invoke("scan", folder, status=1))

    def test_prior_python_reader_can_still_coexist_with_new_publication(self):
        with open_inventory(self.report) as snapshot:
            newer = index.build_index(self.root)
            self.assertNotEqual(newer["generation"], snapshot.generation)
            self.assertEqual(snapshot.measure(self.output)["logical_bytes"], 3)
