import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import budget, cli, index, open_inventory


class ResourceLimitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "pyproject.toml").touch()
        (self.root / "src").mkdir()
        (self.root / "src/example.py").touch()

    def command(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main([*args, "--json"])
        self.assertEqual(result, status, output.getvalue())
        return json.loads(output.getvalue())

    def test_cpu_cutoff_does_not_prune_previous_rows(self):
        index.build_index(self.root)
        (self.root / "src/example.py").unlink()
        with patch.object(budget.time, "process_time", side_effect=[10, 10, 10.1, 11, 11.1]):
            stopped = index.build_index(self.root, max_cpu_seconds=0.5)
        self.assertEqual(stopped["stoppedReason"], "max-cpu")
        self.assertEqual(stopped["scanned"], 1)
        self.assertEqual(stopped["removed"], 0)
        self.assertEqual(stopped["rootEntries"], 3)
        self.assertAlmostEqual(stopped["resources"]["cpuSeconds"], 1.1)
        final = index.build_index(self.root, resume=True)
        self.assertTrue(final["complete"] and final["resumed"])
        self.assertEqual(final["removed"], 1)

    def test_io_limit_inside_directory_and_fresh_resume_budget(self):
        for i in range(300):
            (self.root / str(i)).touch()
        with patch.object(budget, "storage_bytes", side_effect=[4096, 4096, 8192, 12288]):
            stopped = index.build_index(self.root, max_io_bytes=4096)
        self.assertEqual(stopped["stoppedReason"], "max-io")
        self.assertEqual(stopped["resources"]["storageIoBytes"], 8192)
        self.assertGreater(stopped["scanned"], 0)
        self.assertLess(stopped["scanned"], 300)
        with patch.object(budget, "storage_bytes", return_value=20000):
            final = index.build_index(self.root, resume=True, max_io_bytes=4096)
        self.assertTrue(final["complete"])
        self.assertEqual(final["resources"]["storageIoBytes"], 0)
        self.assertEqual(stopped["scanned"] + final["scanned"], 303)

    def test_wal_reserve_stops_early_and_reports_actual_io(self):
        with patch.object(budget, "storage_bytes", side_effect=[1000, 1512, 1900]):
            stopped = index.build_index(self.root, max_io_bytes=1024)
        self.assertEqual(stopped["stoppedReason"], "max-io")
        self.assertEqual(stopped["resources"]["storageIoBytes"], 900)
        self.assertEqual(stopped["scanned"], 0)

    def test_missing_counter_fails_closed_only_when_requested(self):
        with patch.object(budget, "storage_bytes", return_value=None):
            stopped = index.build_index(self.root, max_io_bytes=99)
            self.assertEqual(stopped["stoppedReason"], "io-unavailable")
            self.assertIsNone(stopped["resources"]["storageIoBytes"])
            self.assertTrue(index.build_index(self.root, resume=True)["complete"])

    def test_storage_accounting_and_adaptive_sampling(self):
        with patch.object(Path, "read_text", return_value="rchar: 99\nread_bytes: 50\nwrite_bytes: 30\n"):
            self.assertEqual(budget.storage_bytes(), 80)
        with patch.object(budget, "storage_bytes", side_effect=[100, 190, 200]):
            limits = budget.ScanBudget(max_io_bytes=100)
            self.assertIsNone(limits.stop())
            self.assertLess(limits.interval, 128)
            self.assertEqual(limits.stop(), "max-io")

    def test_cli_limits_and_report_only_restart(self):
        root = str(self.root)
        stopped = self.command("index", root, "--cpu-budget", "0s", status=1)
        self.assertEqual(stopped["stoppedReason"], "max-cpu")
        with patch.object(budget, "storage_bytes", return_value=12345):
            stopped = self.command("cache", "audit", root, "--resume", "--io-budget", "0B", status=1)
        self.assertEqual(stopped["phase"], "inventory")
        self.assertEqual(stopped["stoppedReason"], "max-io")
        with patch.object(cli, "_audit_report", side_effect=budget.BudgetExceeded("max-cpu")):
            cut = self.command("audit", root, "--resume", "--cpu-budget", "10s", status=1)
        self.assertEqual(cut["phase"], "report")
        self.assertNotIn("projects", cut)
        self.assertTrue(cut["inventory"]["complete"])
        with patch.object(index, "_scan_directory", side_effect=AssertionError("unexpected rescan")):
            result = self.command("audit", root, "--resume")
        self.assertTrue(result["complete"])
        self.assertEqual(result["inventory"]["generation"], cut["inventory"]["generation"])
        self.assertTrue(result["inventory"]["resumedReport"])
        self.assertEqual(result["inventory"]["scanned"], 0)
        self.assertFalse(self.command("audit", root, "--resume")["inventory"]["resumedReport"])

    def test_nested_change_invalidates_report_checkpoint(self):
        report = index.build_index(self.root)
        index.report_checkpoint(report, pending=True)
        (self.root / "src/new.pyc").touch()
        result = self.command("audit", str(self.root), "--resume")
        self.assertTrue(result["inventory"]["restartedAfterChange"])
        self.assertGreater(result["inventory"]["generation"], report["generation"])
        self.assertEqual(result["undeclared"][0]["path"], "src/new.pyc")

    def test_old_checkpoint_cannot_replace_newer_generation(self):
        old = index.build_index(self.root)
        new = index.build_index(self.root)
        index.report_checkpoint(new, pending=True)
        index.report_checkpoint(old, pending=True)
        index.report_checkpoint(old, pending=False)
        resumed = self.command("audit", str(self.root), "--resume")
        self.assertEqual(resumed["inventory"]["generation"], new["generation"])
        self.assertEqual(resumed["inventory"]["scanned"], 0)

    def test_sql_report_budget_interrupt(self):
        scan = index.build_index(self.root)
        limits = budget.ScanBudget()
        with patch.object(limits, "stop", return_value="max-cpu"):
            with self.assertRaisesRegex(budget.BudgetExceeded, "max-cpu"):
                with open_inventory(scan, budget=limits) as inventory:
                    inventory.connection.execute(
                        "WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM n WHERE i<50000) "
                        "SELECT SUM(i) FROM n"
                    ).fetchone()

    def test_invalid_budget_rejected_before_index_creation(self):
        for value in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                index.build_index(self.root, max_cpu_seconds=value)
        with self.assertRaises(ValueError):
            index.build_index(self.root, max_io_bytes=-1)
        self.assertFalse((self.root / ".fixmem").exists())
