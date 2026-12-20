"""Benchmark results must reflect independent workers and actual cleanup."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import index


class BenchmarkAcceptanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        for i in range(10):
            (self.root / str(i)).touch()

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

    def test_incomplete_cold_has_no_warm_measurement(self):
        report = index.benchmark(self.root, max_files=3)
        self.assertFalse(report["complete"])
        self.assertEqual(report["cold"]["scanned"], 3)
        self.assertEqual(report["coldStoppedReason"], "max-files")
        self.assertIsNone(report["warm"])
        self.assertIsNone(report["warmEntriesPerSecond"])
        self.assertTrue(report["benchmarkDatabaseRemoved"])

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

    def test_no_follow_of_linked_benchmark_directory(self):
        other = self.root / "real"
        other.mkdir()
        (self.root / ".fixmem").symlink_to(other)
        with self.assertRaises((ValueError, OSError)):
            index.benchmark(self.root)
        self.assertFalse(list(other.iterdir()))

    def test_peak_units(self):
        from fixmem.benchmark import normalize_peak
        self.assertEqual(normalize_peak(12345, "darwin"), 12345)
        self.assertEqual(normalize_peak(12345, "linux"), 12345 * 1024)
        self.assertIsNone(normalize_peak(0, "linux"))
        self.assertIsNone(normalize_peak(12345, "unsupported"))
