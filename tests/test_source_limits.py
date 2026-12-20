"""Check source analysis inside a scan budget, including the native AST parser."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fixmem import analysis, audit, cli, python_writes
from fixmem.budget import BudgetExceeded, ScanBudget


class SourceLimitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "pyproject.toml").touch()
        self.script = self.root / "produce.py"

    def run_audit(self, option, cap, status):
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "audit", str(self.root), option, "--analyze",
             "--memory-budget", cap, "--jsonl"], capture_output=True, timeout=30,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        )
        self.assertEqual(result.returncode, status, (result.stderr, result.stdout[:512]))
        return json.loads(result.stdout)

    @unittest.skipUnless(sys.platform == "linux", "Linux RSS measurement")
    def test_sparse_declaration_exceeding_available_rss_stops_before_decoding(self):
        path = self.root / ".cache"
        with path.open("wb") as file:
            file.truncate(128 << 20)
        limited = self.run_audit("--incremental", "64MiB", 1)
        self.assertEqual(limited["stoppedReason"], "max-memory")
        self.assertEqual(limited["phase"], "report")
        self.assertTrue(limited["inventory"]["complete"])
        self.assertEqual(path.stat().st_size, 128 << 20)
        path.write_text('{"schema":"wellmanifest.cache/v1","entries":[]}\n')
        complete = self.run_audit("--resume", "64MiB", 0)
        self.assertTrue(complete["inventory"]["restartedAfterChange"])
        self.assertTrue(complete["cacheFile"]["valid"])

    @unittest.skipUnless(sys.platform == "linux", "Linux address-space limit and /proc RSS")
    def test_equal_source_sizes_different_ast_complexity_and_report_only_resume(self):
        suffix = "open('abc', 'w')\n"
        self.script.write_text("#" + "x" * 259998 + "\n" + suffix)
        first = self.run_audit("--incremental", "64MiB", 0)
        self.assertTrue(first["complete"])
        self.assertEqual(first["analysis"]["summary"]["findings"], 1)
        self.script.write_text("a=1\n" * 65000 + suffix)
        limited = self.run_audit("--incremental", "64MiB", 1)
        self.assertFalse(limited["complete"])
        self.assertEqual(limited["phase"], "report")
        self.assertEqual(limited["stoppedReason"], "max-memory")
        self.assertTrue(limited["inventory"]["complete"])
        done = self.run_audit("--resume", "384MiB", 0)
        self.assertTrue(done["complete"])
        self.assertTrue(done["inventory"]["resumedReport"])
        self.assertEqual(done["inventory"]["generation"], limited["inventory"]["generation"])
        self.assertEqual(done["inventory"]["scanned"], 0)
        self.assertEqual(done["analysis"]["summary"]["findings"], 1)
        self.assertFalse((self.root / "abc").exists())

    @unittest.skipUnless(sys.platform == "linux", "isolated parser on Linux")
    def test_worker_deadline_and_failure_do_not_look_like_empty_source(self):
        budget = ScanBudget(max_cpu_seconds=1)
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("parser", 1)):
            with self.assertRaisesRegex(BudgetExceeded, "max-cpu"):
                analysis._limited_python("pass", None, budget, 64 << 20)
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=b"")):
            with self.assertRaisesRegex(BudgetExceeded, "parser-limited-query-failed"):
                analysis._limited_python("pass", None, ScanBudget(), 64 << 20)
        with self.assertRaisesRegex(BudgetExceeded, "max-memory"):
            analysis._limited_python("pass", None, ScanBudget(), 1 << 20)

    def test_analysis_time_limit_inside_one_source(self):
        self.script.write_text("open('example', 'w')\n" * 1000)
        original = python_writes._destination
        expired = False

        def visit(*args):
            nonlocal expired
            expired = True
            return original(*args)

        with patch.object(python_writes, "_destination", side_effect=visit) as calls, \
                patch.object(analysis.time, "monotonic", side_effect=lambda: 2 if expired else 0):
            report = analysis.analyze_project(self.root, max_seconds=1)
        self.assertFalse(report["complete"])
        self.assertEqual(report["stoppedReason"], "max-seconds")
        self.assertGreater(calls.call_count, 0)
        self.assertLess(calls.call_count, 1000)
        self.assertEqual(report["findings"], [])

    def test_audit_cannot_mask_an_incomplete_source_analysis(self):
        self.script.write_text("if broken:\n")
        report = audit.audit_workspace(self.root, recursive=True, analyze=True)
        self.assertFalse(report["complete"])
        for flags in ([], ["--incremental"]):
            stream = io.StringIO()
            with redirect_stdout(stream):
                code = cli.main(["audit", str(self.root), "--analyze", "--json", *flags])
            data = json.loads(stream.getvalue())
            self.assertEqual(code, 1)
            self.assertFalse(data["complete"])
            self.assertFalse(data["analysis"]["complete"])
            self.assertTrue(data["analysis"]["errors"])
            if flags:
                self.assertTrue(data["inventory"]["complete"])
