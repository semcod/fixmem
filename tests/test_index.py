import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import index  # noqa: E402


class IndexTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "src" / "nested").mkdir(parents=True)
        (self.root / "src" / "a.txt").write_text("a")
        (self.root / "src" / "nested" / "b.txt").write_text("b")
        (self.root / "empty").mkdir()

    def test_first_scan_then_incremental_reuse(self):
        first = index.build_index(self.root)
        self.assertEqual(first["schema"], "fixmem.index/v1")
        self.assertTrue(first["complete"])
        self.assertEqual(first["database"], str(self.root / ".fixmem" / "index.sqlite3"))
        self.assertEqual((self.root / ".fixmem" / ".gitignore").read_text(), "*\n")
        self.assertEqual(first["added"], first["scanned"])
        self.assertEqual(first["reused"], 0)
        self.assertGreater(first["rootEntries"], 0)
        second = index.build_index(self.root)
        self.assertEqual(second["added"], 0)
        self.assertEqual(second["changed"], 0)
        self.assertEqual(second["removed"], 0)
        self.assertEqual(second["reused"], second["scanned"])
        self.assertEqual(second["rootEntries"], first["rootEntries"])

    def test_changed_and_removed_entries_are_updated(self):
        first = index.build_index(self.root)
        target = self.root / "src" / "a.txt"
        target.write_text("changed content with a different size")
        second = index.build_index(self.root)
        self.assertGreaterEqual(second["changed"], 1)
        self.assertEqual(second["added"], 0)
        self.assertEqual(second["removed"], 0)
        self.assertEqual(second["rootEntries"], first["rootEntries"])
        (self.root / "src" / "nested" / "b.txt").unlink()
        third = index.build_index(self.root)
        self.assertGreaterEqual(third["removed"], 1)
        self.assertTrue(third["complete"])
        self.assertLess(third["rootEntries"], first["rootEntries"])

    def test_truncated_scan_does_not_delete_previous_entries(self):
        first = index.build_index(self.root)
        truncated = index.build_index(self.root, max_files=1)
        self.assertTrue(truncated["truncated"])
        self.assertFalse(truncated["complete"])
        self.assertEqual(truncated["removed"], 0)
        self.assertGreaterEqual(truncated["rootEntries"], first["rootEntries"])
        recovered = index.build_index(self.root)
        self.assertTrue(recovered["complete"])
        self.assertEqual(recovered["removed"], 0)

    def test_reset_rebuilds_root_entries(self):
        index.build_index(self.root)
        (self.root / "src" / "a.txt").unlink()
        reset = index.build_index(self.root, reset=True)
        self.assertEqual(reset["added"], reset["scanned"])
        self.assertEqual(reset["removed"], 0)
        self.assertEqual(reset["rootEntries"], reset["scanned"])

    def test_time_budget_saves_checkpoint_and_resume_completes(self):
        stopped = index.build_index(self.root, max_seconds=0)
        self.assertTrue(stopped["truncated"])
        self.assertFalse(stopped["complete"])
        self.assertEqual(stopped["stoppedReason"], "max-seconds")
        self.assertFalse(stopped["resumed"])
        self.assertGreaterEqual(stopped["pendingDirectories"], 1)
        resumed = index.build_index(self.root, resume=True, max_seconds=10)
        self.assertTrue(resumed["resumed"])
        self.assertTrue(resumed["complete"])
        self.assertFalse(resumed["truncated"])
        self.assertGreater(resumed["rootEntries"], 0)

    def test_file_budget_checkpoint_resumes_pending_directories(self):
        stopped = index.build_index(self.root, max_files=1)
        self.assertTrue(stopped["truncated"])
        self.assertEqual(stopped["stoppedReason"], "max-files")
        self.assertGreater(stopped["pendingDirectories"], 0)
        resumed = index.build_index(self.root, resume=True)
        self.assertTrue(resumed["resumed"])
        self.assertTrue(resumed["complete"])
        self.assertGreater(resumed["rootEntries"], stopped["rootEntries"])

    def test_reset_and_resume_are_exclusive(self):
        with self.assertRaises(ValueError):
            index.build_index(self.root, reset=True, resume=True)

    def test_cli_resume_flow(self):
        env = {"PYTHONPATH": str(ROOT / "src")}
        stopped = subprocess.run(
            [sys.executable, "-m", "fixmem", "index", str(self.root),
             "--max-seconds", "0", "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
        self.assertEqual(json.loads(stopped.stdout)["stoppedReason"], "max-seconds")
        resumed = subprocess.run(
            [sys.executable, "-m", "fixmem", "index", str(self.root), "--resume", "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        payload = json.loads(resumed.stdout)
        self.assertTrue(payload["resumed"])
        self.assertTrue(payload["complete"])

    def test_cli_index_and_incomplete_exit_code(self):
        env = {"PYTHONPATH": str(ROOT / "src")}
        first = subprocess.run(
            [sys.executable, "-m", "fixmem", "index", str(self.root), "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        payload = json.loads(first.stdout)
        self.assertEqual(payload["schema"], "fixmem.index/v1")
        self.assertTrue(payload["complete"])
        second = subprocess.run(
            [sys.executable, "-m", "fixmem", "index", str(self.root), "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(second.returncode, 0)
        self.assertGreater(json.loads(second.stdout)["reused"], 0)
        incomplete = subprocess.run(
            [sys.executable, "-m", "fixmem", "index", str(self.root),
             "--max-files", "1", "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(incomplete.returncode, 1, incomplete.stdout + incomplete.stderr)
        self.assertFalse(json.loads(incomplete.stdout)["complete"])


if __name__ == "__main__":
    unittest.main()
