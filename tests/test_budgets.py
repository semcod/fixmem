import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import fileio, index, observe  # noqa: E402


class BudgetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "src" / "a.txt").write_text("a")
        (self.root / "src" / "b.txt").write_text("b")

    def test_observe_memory_budget_stops_cleanly(self):
        report = observe.run_observe(
            self.root, [sys.executable, "-c", "pass"], max_memory_mb=0)
        self.assertFalse(report["complete"])
        self.assertTrue(report["truncated"])
        self.assertEqual(report["stoppedReason"], "max-memory")
        self.assertEqual(report["exitCode"], 0)

    @unittest.skipUnless(fileio.PINNED_READS, "requires a persistent inventory")
    def test_index_memory_budget_stops_before_scan(self):
        report = index.build_index(self.root, max_memory_mb=0)
        self.assertTrue(report["truncated"])
        self.assertFalse(report["complete"])
        self.assertEqual(report["stoppedReason"], "max-memory")
        self.assertGreaterEqual(report["pendingDirectories"], 1)

    def test_observe_cli_time_budget(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith("FIXMEM_")}
        env["PYTHONPATH"] = str(ROOT / "src")
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "observe", "--json",
             "--max-seconds", "0", str(self.root), "--", sys.executable, "-c", "pass"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["complete"])
        self.assertEqual(payload["stoppedReason"], "max-seconds")

    @unittest.skipUnless(fileio.PINNED_REMOVAL, "requires a protected benchmark database")
    def test_benchmark_cold_warm_and_cleanup(self):
        report = index.benchmark(self.root)
        self.assertEqual(report["schema"], "fixmem.benchmark/v1")
        self.assertTrue(report["complete"])
        self.assertGreater(report["entries"], 0)
        self.assertGreaterEqual(report["coldSeconds"], 0.0)
        self.assertGreaterEqual(report["warmSeconds"], 0.0)
        self.assertEqual(report["warmReused"], report["entries"])
        self.assertTrue(report["benchmarkDatabaseRemoved"])
        self.assertFalse(list((self.root / ".fixmem").glob("bench-*")))

    def test_cli_bench(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith("FIXMEM_")}
        env["PYTHONPATH"] = str(ROOT / "src")
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "bench", str(self.root), "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        if not fileio.PINNED_REMOVAL:
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("descriptor-relative removal", result.stdout + result.stderr)
            self.assertFalse((self.root / ".fixmem").exists())
            return
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "fixmem.benchmark/v1")
        self.assertTrue(payload["complete"])


if __name__ == "__main__":
    unittest.main()
