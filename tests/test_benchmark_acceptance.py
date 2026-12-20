"""Benchmark results must reflect independent workers and actual cleanup."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import budget, fileio, index, memory, mounts, observe


class BenchmarkAcceptanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        for i in range(10):
            (self.root / str(i)).touch()

    @unittest.skipUnless(fileio.PINNED_REMOVAL, "requires independent workers sharing a protected database")
    def test_isolated_cold_and_warm_ignore_project_imports(self):
        (self.root / "fixmem.py").write_text("raise RuntimeError('must never be imported')\n")
        report = index.benchmark(self.root, max_memory_mb=64)
        self.assertTrue(report["complete"], report)
        self.assertEqual(len({report["cold"]["pid"], report["warm"]["pid"], os.getpid()}), 3)
        self.assertEqual(report["cold"]["added"], 11)
        self.assertEqual(report["warm"]["reused"], 11)
        self.assertEqual(report["entries"], 11)
        self.assertEqual(report["peakRssBytes"], max(row["peakRssBytes"] for row in
                                                     [report["cold"], report["warm"]]))
        self.assertGreater(report["peakRssBytes"], 1 << 20)
        self.assertLess(report["peakRssBytes"], 64 << 20)
        self.assertTrue(report["benchmarkDatabaseRemoved"])

    @unittest.skipUnless(fileio.PINNED_REMOVAL, "requires a protected benchmark database")
    def test_incomplete_cold_has_no_warm_measurement(self):
        report = index.benchmark(self.root, max_files=3)
        self.assertFalse(report["complete"])
        self.assertEqual(report["cold"]["scanned"], 3)
        self.assertEqual(report["coldStoppedReason"], "max-files")
        self.assertIsNone(report["warm"])
        self.assertIsNone(report["warmEntriesPerSecond"])
        self.assertTrue(report["benchmarkDatabaseRemoved"])

    @unittest.skipUnless(fileio.PINNED_REMOVAL, "requires descriptor-relative removal")
    def test_false_successful_unlink_is_detected_and_reported(self):
        unlink = os.unlink

        def leave_database(name, **kwargs):
            if Path(name).name == "index.sqlite3":
                return None
            return unlink(name, **kwargs)

        with patch.object(os, "unlink", side_effect=leave_database):
            report = index.benchmark(self.root)
        self.assertFalse(report["complete"])
        self.assertFalse(report["benchmarkDatabaseRemoved"])
        self.assertTrue(report["cleanupError"])
        self.assertTrue(Path(report["remainingDirectory"]).is_dir())
        self.assertEqual(len(list((self.root / ".fixmem").glob("bench-*/index.sqlite3"))), 1)

    @unittest.skipUnless(fileio.PINNED_REMOVAL, "requires descriptor-relative removal")
    def test_no_follow_of_linked_benchmark_directory(self):
        other = self.root / "real"
        other.mkdir()
        (self.root / ".fixmem").symlink_to(other)
        with self.assertRaises((ValueError, OSError)):
            index.benchmark(self.root)
        self.assertFalse(list(other.iterdir()))

    def test_unsupported_benchmark_never_creates_any_state(self):
        baseline = sorted(self.root.iterdir())
        with patch.object(fileio, "PINNED_REMOVAL", False), patch("fixmem.benchmark._scan") as worker:
            with self.assertRaisesRegex(ValueError, "descriptor-relative removal"):
                index.benchmark(self.root)
            worker.assert_not_called()
        with patch.object(fileio, "PINNED_REMOVAL", True), patch.object(fileio, "PINNED_READS", True), \
                patch.dict(sys.modules, {"fcntl": None}):
            with self.assertRaisesRegex(ValueError, "advisory file locks"):
                index.benchmark(self.root)
        if not fileio.PINNED_REMOVAL:
            driver = Path(__file__).with_name("benchmark_inventory.py")
            run = subprocess.run([sys.executable, "-IB", str(driver), "--directory", str(self.root),
                                  "--files", "1000", "--isolated"], text=True, capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertIn("descriptor-relative removal", run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(sorted(self.root.iterdir()), baseline)

    def test_non_linux_sampling_never_uses_a_volume_relative_proc_directory(self):
        with patch.object(sys, "platform", "win32"), patch.object(Path, "read_text", side_effect=AssertionError), \
                patch.object(memory, "_working_set", return_value=(17 << 20, 33 << 20)):
            self.assertEqual(observe.rss_bytes(), 17 << 20)
            self.assertEqual(memory.peak_rss_bytes(), 33 << 20)
            self.assertEqual(budget.ScanBudget(max_memory_mb=16).stop(), "max-memory")
            self.assertIsNone(budget.ScanBudget(max_memory_mb=18).stop())
            self.assertEqual(budget.ScanBudget(max_io_bytes=100).stop(), "io-unavailable")
            self.assertEqual(mounts.snapshot(), {})
            self.assertEqual(memory.read_meminfo(), {})
            self.assertEqual(memory.scan_process_memory(), [])
            self.assertIsNone(memory.read_pressure())
            self.assertIsNone(memory.read_swappiness())
        with patch.object(sys, "platform", "darwin"), patch.object(memory, "peak_rss_bytes", return_value=19 << 20):
            self.assertEqual(observe.rss_bytes(), 19 << 20)
            self.assertEqual(budget.ScanBudget(max_memory_mb=18).stop(), "max-memory")
        with patch.object(sys, "platform", "win32"), patch.object(memory, "_working_set", return_value=(0, 0)):
            self.assertIsNone(memory.peak_rss_bytes())
            self.assertEqual(observe.budget_stop(max_memory_mb=64), "memory-unavailable")
            self.assertEqual(budget.ScanBudget(max_memory_mb=64).stop(), "memory-unavailable")

    def test_current_and_peak_rss_are_reported_in_bytes(self):
        if sys.platform not in {"linux", "darwin", "win32", "freebsd"}:
            self.skipTest("no RSS backend for this platform")
        self.assertGreater(observe.rss_bytes(), 1 << 20)
        self.assertGreater(memory.peak_rss_bytes(), 1 << 20)

    def test_peak_units(self):
        from fixmem.benchmark import normalize_peak
        self.assertEqual(normalize_peak(12345, "darwin"), 12345)
        self.assertEqual(normalize_peak(12345, "linux"), 12345 * 1024)
        self.assertIsNone(normalize_peak(0, "linux"))
        self.assertIsNone(normalize_peak(12345, "unsupported"))
