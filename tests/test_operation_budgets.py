import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, budget, cachefile, cli, index, optimize, storage


class OperationBudgets(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        (self.root / "pyproject.toml").touch()
        (self.root / "task.py").write_text("open('runtime/feature', 'w')\n")
        (self.root / ".pytest_cache").mkdir()
        self.commands = (
            ("discover", self.root, "--recursive"),
            ("analyze", self.root),
            ("optimize", self.root, "--target-free", "0"),
            ("audit", self.root, "--analyze"),
            ("scan", self.root),
            ("cache", "coverage", self.root),
            ("classify", self.root / "task.py", self.root),
            ("explain", self.root / "task.py"),
        )

    def invoke(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(list(map(str, args)))
        self.assertEqual(result, status, output.getvalue()[:800])
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        return json.loads(output.getvalue())

    def incomplete(self, report, reason):
        self.assertFalse(report["complete"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["stoppedReason"], reason)
        self.assertIn("cpuSeconds", report["resources"])
        for key in ("planId", "selected", "projects", "findings", "undeclared", "written"):
            self.assertNotIn(key, report)

    def test_immediate_stop_on_live_and_reused_read_only_reports(self):
        reference = self.top / "report.json"
        for reuse in [(), ("--inventory", reference)]:
            if reuse:
                reference.write_text(json.dumps(index.build_index(self.root)))
            for command in self.commands:
                for option, value, reason in (("--cpu-budget", "0s", "max-cpu"),
                                              ("--timeout", "0", "max-seconds"),
                                              ("--io-budget", "0", "max-io"),
                                              ("--memory-budget", "0MiB", "max-memory")):
                    with self.subTest(command=command, option=option, reuse=reuse), \
                            patch.object(budget, "storage_bytes", return_value=12345):
                        result = self.invoke(*command, *reuse, option, value, "--jsonl", status=1)
                        self.incomplete(result, reason)
                        self.assertEqual(result["phase"], "report")
            if not reuse:
                self.assertFalse((self.root / ".fixmem").exists())
            self.assertFalse((self.root / ".cache").exists())

    def test_two_stage_checkpoint_and_fresh_budget_for_each_query(self):
        for command, module, method in zip(self.commands, (storage, analysis, optimize),
                                           ("discover_projects", "analyze_project", "optimize")):
            with self.subTest(command=command):
                first = self.invoke(*command, "--incremental", "--max-entries", "1", "--jsonl", status=1)
                self.incomplete(first, "max-files")
                self.assertEqual(first["phase"], "inventory")
                with patch.object(module, method, side_effect=budget.BudgetExceeded("max-cpu")):
                    stopped = self.invoke(*command, "--resume", "--jsonl", status=1)
                self.incomplete(stopped, "max-cpu")
                self.assertEqual(stopped["phase"], "report")
                self.assertTrue(stopped["inventory"]["resumed"])
                self.assertTrue(stopped["inventory"]["complete"])
                with patch.object(index, "_scan_directory", side_effect=AssertionError):
                    result = self.invoke(*command, "--resume", "--cpu-budget", "5s", "--jsonl")
                self.assertTrue(result["inventory"]["resumedReport"])
                self.assertEqual(result["inventory"]["scanned"], 0)
                self.assertEqual(result["inventory"]["generation"], first["inventory"]["generation"])

    def test_never_write_declarations_on_a_limited_audit(self):
        for option in ("--timeout", "--memory-budget", "--cpu-budget", "--io-budget", "--max-entries"):
            result = self.invoke("audit", self.root, "--write", option, "9", "--jsonl", status=1)
            self.assertIn("report-only", result["error"])
        self.assertFalse((self.root / ".cache").exists())
        self.assertFalse((self.root / ".fixmem").exists())

    def test_keyboard_interrupt_rolls_back_active_directory_and_resumes(self):
        with patch.object(index, "_scan_directory", side_effect=KeyboardInterrupt):
            stopped = self.invoke("discover", self.root, "--incremental", "--recursive", "--jsonl", status=130)
        self.incomplete(stopped, "cancelled")
        self.assertEqual(stopped["phase"], "inventory")
        self.assertGreater(stopped["inventory"]["pendingDirectories"], 0)
        resumed = self.invoke("discover", self.root, "--resume", "--recursive", "--jsonl")
        self.assertTrue(resumed["inventory"]["resumed"])
        self.assertEqual(resumed["projectCount"], 1)

    def test_interrupted_index_cli_reports_checkpoint_instead_of_traceback(self):
        with patch.object(index, "_scan_directory", side_effect=KeyboardInterrupt):
            report = self.invoke("index", self.root, "--jsonl", status=130)
        self.assertFalse(report["complete"])
        self.assertEqual(report["stoppedReason"], "cancelled")
        self.assertGreater(report["pendingDirectories"], 0)
        self.assertTrue(self.invoke("index", self.root, "--jsonl", "--resume")["resumed"])

    def test_interrupted_report_does_not_leak_a_plan_or_limit_to_later_calls(self):
        with patch.object(optimize, "optimize", side_effect=KeyboardInterrupt):
            stopped = self.invoke(*self.commands[2], "--incremental", "--jsonl", status=130)
        self.incomplete(stopped, "cancelled")
        self.assertEqual(stopped["phase"], "report")
        resumed = self.invoke(*self.commands[2], "--resume", "--jsonl")
        self.assertIn("planId", resumed)
        self.assertTrue(resumed["inventory"]["resumedReport"])
        fresh = self.invoke(*self.commands[1], "--jsonl")
        self.assertTrue(fresh["complete"])
        self.assertNotIn("resources", fresh)

    def test_live_walk_stops_before_materializing_the_entire_listing(self):
        for i in range(500):
            (self.root / f"{i}.txt").touch()
        calls = 0

        def checkpoint(self, *, boundary=True):
            nonlocal calls
            calls += 1
            if calls >= 10:
                raise budget.BudgetExceeded("max-memory")

        with patch.object(budget.ScanBudget, "check_report", checkpoint):
            stopped = self.invoke("discover", self.root, "--include-nested", "--recursive",
                                  "--memory-budget", "1GiB", "--jsonl", status=1)
        self.incomplete(stopped, "max-memory")
        self.assertEqual(calls, 10)
        self.assertFalse((self.root / ".fixmem").exists())

    def test_declaration_is_parsed_once_and_limited_before_materialization(self):
        body = json.dumps({"schema": cachefile.SCHEMA, "entries": []})
        path = self.root / ".cache"
        path.write_text(body + " " * 128_000 + "\n")
        with patch.object(budget.ScanBudget, "helper_memory_bytes", return_value=1 << 20):
            limited = self.invoke("audit", self.root, "--incremental", "--memory-budget", "512MiB",
                                  "--jsonl", status=1)
        self.incomplete(limited, "max-memory")
        with patch.object(cachefile, "_read_document", wraps=cachefile._read_document) as read:
            final = self.invoke("audit", self.root, "--resume", "--jsonl")
        self.assertTrue(final["inventory"]["resumedReport"])
        self.assertEqual(read.call_count, 1)
        self.assertTrue(final["cacheFile"]["valid"])

    def test_saved_snapshot_is_limited_before_json_parsing(self):
        path = self.top / "large.json"
        path.write_text(json.dumps(index.build_index(self.root)) + " " * 128_000)
        with patch.object(budget.ScanBudget, "helper_memory_bytes", return_value=1 << 20):
            result = self.invoke("audit", self.root, "--inventory", path, "--memory-budget", "512MiB",
                                 "--jsonl", status=1)
        self.incomplete(result, "max-memory")
        self.assertTrue(self.invoke("audit", self.root, "--inventory", path, "--jsonl")["complete"])
