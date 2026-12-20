import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cli, index, observe, open_inventory, storage


class IncrementalAuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def files(self, count):
        for i in range(count):
            (self.root / str(i)).touch()

    def command(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(list(args))
        self.assertEqual(result, status, output.getvalue())
        return json.loads(output.getvalue())

    def test_reordered_wide_directory_and_reset(self):
        self.files(257)
        index.build_index(self.root)
        (self.root / "256").unlink()
        report = index.build_index(self.root, reset=True, max_files=31)
        self.assertEqual(report["rootEntries"], 257)
        self.assertEqual(report["scanned"], 31)
        generation = report["generation"]
        total = report["scanned"]
        scandir = os.scandir

        @contextmanager
        def reverse(directory):
            with scandir(directory) as stream:
                yield reversed(list(stream))

        for i in range(12):
            if report["complete"]:
                break
            self.assertEqual(report["removed"], 0)
            self.assertEqual(report["rootEntries"], 257)
            with patch.object(os, "scandir", reverse if i % 2 == 0 else scandir):
                report = index.build_index(self.root, resume=True, max_files=31)
            self.assertTrue(report["resumed"])
            self.assertEqual(report["generation"], generation)
            self.assertLessEqual(report["scanned"], 31)
            total += report["scanned"]
        self.assertTrue(report["complete"])
        self.assertEqual(total, 256)
        self.assertEqual(report["rootEntries"], 256)

    def test_changed_directory_restarts_without_pruning(self):
        self.files(10)
        before = index.build_index(self.root)
        partial = index.build_index(self.root, max_files=4)
        with closing(sqlite3.connect(before["database"])) as db:
            path = db.execute("SELECT path FROM staged s JOIN versions v ON s.entry_id=v.id WHERE v.born<? LIMIT 1",
                              (partial["generation"],)).fetchone()[0]
        (self.root / path).unlink()
        (self.root / "replacement").touch()
        restarted = index.build_index(self.root, resume=True, max_files=1)
        self.assertTrue(restarted["restartedAfterChange"])
        self.assertGreater(restarted["generation"], partial["generation"])
        self.assertEqual(restarted["removed"], 0)
        final = index.build_index(self.root, resume=True)
        self.assertEqual(final["removed"], 1)
        self.assertEqual(final["rootEntries"], 10)

    def test_new_root_entry_after_parent_finished_restarts_scan(self):
        (self.root / "child").mkdir()
        (self.root / "child/item").touch()
        first = index.build_index(self.root, max_files=1)
        self.assertFalse(first["complete"])
        (self.root / "later").touch()
        final = index.build_index(self.root, resume=True)
        self.assertTrue(final["restartedAfterChange"])
        self.assertEqual(final["rootEntries"], 3)

    def test_inventory_rejects_stale_child_listing(self):
        child = self.root / "child"
        child.mkdir()
        report = index.build_index(self.root)
        (child / "new.pyc").touch()
        with open_inventory(report) as inventory, self.assertRaisesRegex(ValueError, "listing has changed"):
            audit.audit_project(self.root, inventory=inventory)

    def test_elapsed_time_and_memory_stop_inside_directory(self):
        self.files(400)
        with patch.object(index.time, "monotonic", side_effect=[0, 0, 0, 0, 2]):
            partial = index.build_index(self.root, max_seconds=1)
        self.assertEqual(partial["stoppedReason"], "max-seconds")
        self.assertEqual(partial["scanned"], 2)
        with patch.object(observe, "rss_bytes", side_effect=[1, 200 * 1024**2]):
            second = index.build_index(self.root, max_memory_mb=64, resume=True)
        self.assertEqual(second["stoppedReason"], "max-memory")
        self.assertGreater(second["scanned"], 0)
        self.assertLess(second["scanned"], 400)
        final = index.build_index(self.root, resume=True)
        self.assertEqual(sum(r["scanned"] for r in (partial, second, final)), 400)
        self.assertTrue(final["complete"])

    def test_indexed_walk_matches_live_and_skips_cache_descendants(self):
        for name in ("app", "app/inner"):
            project = self.root / name
            (project / "src/.pytest_cache/ignored").mkdir(parents=True)
            (project / "src/.pytest_cache/ignored/extra.pyc").touch()
            (project / "pyproject.toml").touch()
            (project / "odd.pyc").touch()
            (project / "a[1]").mkdir()
            (project / "a[1]/direct.pyo").touch()
            (project / "linked").symlink_to(project / "src")
        live = audit.audit_workspace(self.root, recursive=True, include_nested=True)
        scan = index.build_index(self.root)
        with open_inventory(scan) as inventory, patch.object(
            os, "walk", side_effect=AssertionError("unexpected second walk")
        ), patch.object(Path, "iterdir", side_effect=AssertionError("unexpected listing")), patch.object(
            storage, "measure_path", side_effect=AssertionError("unexpected live size scan")
        ):
            cached = audit.audit_workspace(self.root, recursive=True, include_nested=True, inventory=inventory)
        self.assertEqual(cached["projectCount"], 2)
        for project in cached["projects"]:
            for item in project["discovered"]:
                self.assertEqual(item.pop("inventoryGeneration"), scan["generation"])
        self.assertEqual(cached, live)

    def test_cli_partial_and_resume(self):
        (self.root / "pyproject.toml").touch()
        (self.root / ".pytest_cache").mkdir()
        for option, value, reason in (("--timeout", "0s", "max-seconds"),
                                      ("--memory-budget", "0MiB", "max-memory"),
                                      ("--max-files", "1", "max-files")):
            partial = self.command("audit", str(self.root), "--incremental", option, value, "--json", status=1)
            self.assertFalse(partial["complete"])
            self.assertNotIn("projects", partial)
            self.assertEqual(partial["inventory"]["stoppedReason"], reason)
        result = self.command("cache", "audit", str(self.root), "--recursive", "--include-nested",
                              "--incremental", "--timeout", "30s", "--memory-budget", "1GiB",
                              "--resume", "--jsonl")
        self.assertTrue(result["inventory"]["resumed"])
        self.assertTrue(result["complete"])
        self.assertEqual(result["projects"][0]["undeclared"][0]["path"], ".pytest_cache")
        self.assertFalse((self.root / ".cache").exists())

    def test_incremental_write_rejected_before_io(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["audit", str(self.root), "--incremental", "--write"]), 1)
        self.assertFalse((self.root / ".fixmem").exists())
        self.assertFalse((self.root / ".cache").exists())
