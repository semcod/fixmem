import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cli, index, memory


class PressureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "project"
        self.root.mkdir()
        self.report = self.root.parent / "index.json"

    def invoke(self, *args, status=0, lines=False):
        stream = io.StringIO()
        with redirect_stdout(stream):
            result = cli.main(["status", *map(str, args), "--jsonl" if lines else "--json"])
        self.assertEqual(result, status, stream.getvalue())
        if lines:
            return [json.loads(line) for line in stream.getvalue().splitlines()]
        return json.loads(stream.getvalue())

    def sample(self, *args):
        series = self.invoke("--pressure", self.root, *args)
        self.assertEqual(series["schema"], "fixmem.pressure-series/v1")
        self.assertEqual(len(series["samples"]), 1)
        return series["samples"][0]

    def test_explicit_foreground_samples_do_not_scan_processes_or_run_policy(self):
        values = {"MemTotal": 1000, "MemAvailable": 300, "SwapTotal": 2000, "SwapFree": 1500,
                  "CommitLimit": 1000, "Committed_AS": 1200}
        usage = SimpleNamespace(total=100, free=13, used=80)
        swap_sources = {"zramTotalBytes": 1600, "zramUsedBytes": 500, "nonZramTotalBytes": 400, "nonZramUsedBytes": 0}
        with patch.object(memory, "memory_status", side_effect=AssertionError), \
                patch.object(memory, "read_meminfo", return_value=values), \
                patch.object(memory, "read_pressure", side_effect=[0.1, 0.4, 79.5] * 3), \
                patch.object(memory, "read_swap_sources", return_value=swap_sources), \
                patch("shutil.disk_usage", return_value=usage), patch("time.sleep") as wait:
            rows = self.invoke("--pressure", self.root, "--samples", 3, "--interval", "2s", lines=True)
        self.assertEqual([row["sequence"] for row in rows], [1, 2, 3])
        self.assertEqual(wait.call_count, 2)
        for row in rows:
            self.assertEqual(row["schema"], "fixmem.pressure/v1")
            self.assertTrue(row["readOnly"])
            self.assertEqual(row["host"]["ramPercent"], 70)
            self.assertEqual(row["host"]["commitPercent"], 120)
            self.assertEqual(row["host"]["storagePercent"], 87)
            self.assertEqual(row["host"]["swapPercent"], 25)
            self.assertEqual(row["host"]["memoryPressureFull"], 0.1)
            self.assertEqual(row["host"]["ioPressureFull"], 0.4)
            self.assertEqual(row["host"]["cpuPressureSome"], 79.5)
            self.assertEqual(row["swap"]["sources"], swap_sources)
            self.assertEqual(row["disk"]["availableBytes"], 13)
            self.assertEqual(row["index"]["status"], "not-supplied")
            self.assertNotIn("process", json.dumps(row).lower())
            self.assertNotIn(str(self.root), json.dumps(row))

    def test_missing_signals_are_unknown_not_healthy(self):
        with patch.object(memory, "read_meminfo", return_value={}), \
                patch.object(memory, "read_pressure", side_effect=[float("nan"), -1, -1]), \
                patch.object(memory, "read_swap_sources", return_value=None), \
                patch("shutil.disk_usage", side_effect=OSError):
            row = self.sample()
        for key in ("ramPercent", "commitPercent", "swapPercent", "storagePercent",
                    "memoryPressureFull", "ioPressureFull", "cpuPressureSome"):
            self.assertIsNone(row["host"][key])
        self.assertIsNone(row["swap"]["sources"])
        self.assertIsNone(row["index"]["stale"])
        self.assertNotIn("NaN", json.dumps(row))

    def test_read_swap_sources_separates_zram_from_non_zram(self):
        swaps = self.root.parent / "swaps"
        swaps.write_text(
            "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
            "/dev/zram0                              partition\t16777212\t15743780\t100\n"
            "/swap.img                               file\t\t41943032\t0\t\t-2\n",
            encoding="utf-8",
        )
        self.assertEqual(
            memory.read_swap_sources(swaps),
            {
                "zramTotalBytes": 16777212 * 1024,
                "zramUsedBytes": 15743780 * 1024,
                "nonZramTotalBytes": 41943032 * 1024,
                "nonZramUsedBytes": 0,
            },
        )

    def test_default_status_stays_single_and_invalid_loops_fail_before_waiting(self):
        with patch.object(memory, "memory_status", return_value={"legacy": True}), \
                patch("time.sleep", side_effect=AssertionError):
            self.assertEqual(self.invoke(), {"legacy": True})
            for args in (("--samples", 2), ("--inventory", self.report),
                         ("--pressure", self.root, "--samples", 0), ("--pressure", self.root, "--samples", 1001),
                         ("--pressure", self.root, "--interval", "0s"),
                         ("--pressure", self.root, "--interval", "86401s")):
                with self.subTest(args=args):
                    self.assertFalse(self.invoke(*args, status=2)["passed"])

    @unittest.skipUnless(os.name == "posix", "requires a local file lock")
    def test_inventory_age_and_binding_are_read_only(self):
        report = index.build_index(self.root)
        self.report.write_text(json.dumps(report))
        db = Path(report["database"])
        files = {path.name: path.stat().st_mtime_ns for path in db.parent.iterdir()}
        with patch.object(index, "build_index", side_effect=AssertionError):
            fresh = self.sample("--inventory", self.report)["index"]
            self.assertEqual(fresh["status"], "current")
            self.assertFalse(fresh["stale"])
            self.assertEqual(fresh["generation"], report["generation"])
            self.report.write_text(json.dumps(dict(report, indexedAt="2000-01-01T00:00:00Z")))
            old = self.sample("--inventory", self.report, "--max-index-age", "30s")["index"]
            self.assertTrue(old["stale"])
            self.assertEqual(old["status"], "expired")
        self.assertEqual({path.name: path.stat().st_mtime_ns for path in db.parent.iterdir()}, files)
        self.report.write_text(json.dumps(report))
        (self.root / ".cache").write_text("{}")
        self.assertEqual(self.sample("--inventory", self.report)["index"]["status"], "refresh-required")
        index.build_index(self.root)
        self.assertTrue(self.sample("--inventory", self.report)["index"]["stale"])
        self.report.write_text(json.dumps(dict(report, complete=False)))
        self.assertEqual(self.sample("--inventory", self.report)["index"]["status"], "incomplete")
        self.report.write_text('{"token": "private-value"}')
        damaged = self.sample("--inventory", self.report)
        self.assertNotIn("private-value", json.dumps(damaged))
        self.assertEqual(damaged["index"]["status"], "unavailable")
        self.assertIsNone(damaged["index"]["stale"])

    @unittest.skipUnless(os.name == "posix", "requires symlinks")
    def test_reloads_inventory_each_sample_without_following_replacement(self):
        self.report.write_text(json.dumps(index.build_index(self.root)))
        def replace(_):
            backup = self.report.with_suffix(".old")
            self.report.rename(backup)
            self.report.symlink_to(backup)
        with patch("time.sleep", side_effect=replace):
            series = self.invoke("--pressure", self.root, "--samples", 2, "--inventory", self.report)
        self.assertEqual([row["index"]["status"] for row in series["samples"]], ["current", "unavailable"])
