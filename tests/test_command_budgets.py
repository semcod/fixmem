"""Whole-operation limits must never start or retry an unapproved command."""

import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import budget, cli, command_budget, repro, watch


class CommandBudgets(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        (self.root / "artifact").write_bytes(b"one")
        self.once = self.root / "started"
        self.job = "from pathlib import Path\nwith Path('started').open('a') as log: log.write('1')\n"

    def run_job(self, name, *options, script=None, before=(), status=1):
        extra = ["--remove", "artifact"] if name == "repro" else []
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main([name, *before, str(self.root), *options, *extra, "--jsonl", "--",
                               sys.executable, "-ISB", "-c", script or self.job])
        self.assertEqual(result, status, output.getvalue()[:800])
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        return json.loads(output.getvalue())

    def check_stopped(self, report, reason, *, started):
        self.assertEqual(report["stoppedReason"], reason)
        self.assertFalse(report["complete"] or report["passed"] or report["retryAutomatically"])
        self.assertIs(report["commandStarted"], started)
        self.assertNotIn("candidates", report)
        self.assertNotIn("verifiedAt", report)
        self.assertIn("cpuSeconds", report["resources"])
        self.assertEqual((self.root / "artifact").read_bytes(), b"one")

    def test_preflight_limits_never_start_worker_or_observed_command(self):
        for name in ("observe", "repro"):
            for option, reason in (("--operation-timeout", "max-seconds"), ("--cpu-budget", "max-cpu"),
                                   ("--memory-budget", "max-memory"), ("--io-budget", "max-io")):
                with self.subTest(name=name, option=option), \
                        patch.object(budget, "storage_bytes", return_value=100), \
                        patch.object(repro, "worker", side_effect=AssertionError), \
                        patch.object(watch.InventoryWatch, "__enter__", side_effect=AssertionError):
                    report = self.run_job(name, option + "=0")
                    self.check_stopped(report, reason, started=False)
                    self.assertEqual(report["phase"], "preflight")
        self.assertFalse(self.once.exists())
        self.assertFalse((self.root / ".fixmem").exists())

    def test_before_scan_cancellation_is_propagated_without_launch(self):
        with patch.object(watch.InventoryWatch, "refresh", side_effect=KeyboardInterrupt):
            report = self.run_job("observe", "--operation-timeout", "5s", status=130)
        self.check_stopped(report, "cancelled", started=False)
        self.assertEqual(report["phase"], "snapshot-before")
        self.assertFalse(self.once.exists())

    def test_deadline_during_setup_does_not_launch_a_command(self):
        original = command_budget.phase
        for name, stage in (("observe", "snapshot-before"), ("repro", "copy")):
            def expire(phase, **options):
                if phase == stage:
                    budget.active_budget().deadline = time.monotonic()
                original(phase, **options)

            with self.subTest(name=name), patch.object(command_budget, "phase", side_effect=expire), \
                    patch.object(command_budget, "started", side_effect=AssertionError):
                report = self.run_job(name, "--operation-timeout", "10s")
                self.check_stopped(report, "max-seconds", started=False)
                self.assertEqual(report["phase"], stage)
                self.assertFalse(self.once.exists())
                self.assertFalse((self.root / ".fixmem").exists())

    def test_post_command_partial_reports_previous_exit_and_does_not_repeat(self):
        original = watch.InventoryWatch.refresh

        def stop_after(session, **options):
            if options.get("capture_changes"):
                raise budget.BudgetExceeded("max-cpu")
            return original(session, **options)

        with patch.object(watch.InventoryWatch, "refresh", stop_after):
            report = self.run_job("observe", before=("--cpu-budget", "10s"))
        self.check_stopped(report, "max-cpu", started=True)
        self.assertEqual(report["phase"], "snapshot-after")
        self.assertEqual(report["commandExitCode"], 0)
        self.assertEqual(self.once.read_text(), "1")
        self.assertFalse((self.root / ".fixmem").exists())

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_deadline_terminates_the_owned_command_group(self):
        import fcntl

        # Only the grandchild holds the lock. A timeout that kills just the
        # direct child cannot pass by returning before a delayed file write.
        script = (
            "import fcntl, os, time\n"
            "if os.fork() == 0:\n"
            "    marker = open('started', 'ab', buffering=0)\n"
            "    fcntl.flock(marker, fcntl.LOCK_EX)\n"
            "    marker.write(b'1')\n"
            "time.sleep(15)\n"
        )
        report = self.run_job("observe", "--operation-timeout", "3s", script=script)
        self.check_stopped(report, "max-seconds", started=True)
        self.assertEqual(report["phase"], "command")
        with self.once.open("r+b") as marker:
            self.assertEqual(marker.read(), b"1")
            until = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= until:
                        self.fail("the observed grandchild still holds its lock after timeout")
                    time.sleep(0.01)

    @unittest.skipUnless(sys.platform == "linux", "Linux child CPU and memory accounting")
    def test_command_cpu_and_memory_are_charged_to_the_operation(self):
        jobs = (("--cpu-budget", "0.25s", "max-cpu",
                 "import time\nend = time.process_time() + 1.5\nwhile time.process_time() < end: pass\n"),
                ("--memory-budget", "64MiB", "max-memory",
                 "import time\nblock = bytearray(80 << 20)\ntime.sleep(1.5)\n"))
        for option, value, reason, script in jobs:
            with self.subTest(option=option):
                if option == "--memory-budget":
                    from fixmem.observe import rss_bytes
                    value = str(rss_bytes() + 48 * 1024**2)
                report = self.run_job("observe", option, value, script=self.job + script + "Path('late').touch()")
                self.check_stopped(report, reason, started=True)
                self.assertEqual(report["phase"], "command")
                self.assertFalse((self.root / "late").exists())

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("strace"), "Linux write trace")
    def test_silent_traced_command_does_not_hide_the_operation_deadline(self):
        report = self.run_job("observe", "--trace-writes", "--operation-timeout=3s",
                              script=self.job + "import time\ntime.sleep(15)\n")
        self.check_stopped(report, "max-seconds", started=True)
        self.assertEqual(self.once.read_text(), "1")

    def test_repro_deadline_aborts_a_silent_isolated_command(self):
        result = self.run_job("repro", "--operation-timeout", "3s",
                              script=self.job + "import time\ntime.sleep(15)\n")
        self.check_stopped(result, "max-seconds", started=True)
        self.assertEqual(result["phase"], "command")
        self.assertFalse(self.once.exists())
        self.assertFalse((self.root / ".fixmem").exists())

    def test_limit_while_exporting_reports_only_the_incomplete_copy(self):
        original = repro._copy

        def copy(*args, **kwargs):
            if kwargs.get("space") is None and (self.top / "kept").exists():
                raise budget.BudgetExceeded("max-io")
            return original(*args, **kwargs)

        with patch.object(repro, "_copy", copy):
            result = self.run_job("repro", "--operation-timeout", "10", "--keep-sandbox",
                                  "--sandbox-root", str(self.top / "kept"),
                                  script="open('artifact','wb').write(b'one')")
        self.check_stopped(result, "max-io", started=True)
        self.assertEqual(result["phase"], "export")
        partial = Path(result["export"]["partialPath"])
        self.assertTrue(partial.is_dir())
        self.assertEqual(partial.suffix, ".partial")
        self.assertEqual(partial.parent, self.top / "kept")
        self.assertIsNone(result["export"]["path"])

    def test_success_and_opaque_child_flags(self):
        script = ("import sys\nassert sys.argv[1:] == ['--io-budget', '0', '--jsonl', '--']\n"
                  "open('artifact', 'wb').write(b'one')")
        for name in ("observe", "repro"):
            with self.subTest(name=name), redirect_stdout(io.StringIO()) as output:
                extra = ["--remove", "artifact"] if name == "repro" else []
                result = cli.main([name, "--operation-timeout=10s", "--jsonl", str(self.root), *extra,
                                   "--cpu-budget", "5s", "--", sys.executable, "-ISB", "-c", script,
                                   "--io-budget", "0", "--jsonl", "--"])
                self.assertEqual(result, 0, output.getvalue())
                data = json.loads(output.getvalue())
                self.assertIn("resources", data)
                self.assertEqual(data["exitCode"], 0)

    @unittest.skipUnless(sys.platform == "linux", "Linux wait and physical storage counters")
    def test_short_lived_command_is_charged_at_wait_even_between_samples(self):
        with patch("fixmem.command_budget._SAMPLE_SECONDS", 10):
            report = self.run_job("observe", "--cpu-budget", "5s", script=self.job, status=0)
        self.assertGreater(report["resources"]["workerCpuSeconds"], 0)
        self.assertGreaterEqual(report["resources"]["cpuSeconds"], report["resources"]["workerCpuSeconds"])
        self.assertEqual(self.once.read_text(), "1")

    @unittest.skipUnless(sys.platform == "linux", "Linux physical storage counters")
    def test_io_limit_after_fast_worker_records_the_exit_without_reporting_a_diff(self):
        probe = self.root / "probe"
        initial = budget.storage_bytes()
        if initial is None:
            self.skipTest("storage accounting unavailable")
        probe.write_bytes(b"a" * (1 << 20))
        if budget.storage_bytes() - initial < 1 << 20:
            self.skipTest("test volume does not charge physical storage writes")
        with patch("fixmem.command_budget._SAMPLE_SECONDS", 10):
            report = self.run_job("observe", "--io-budget", "512KiB",
                                  script=self.job + "Path('large').write_bytes(b'a' * (2 << 20))")
        self.check_stopped(report, "max-io", started=True)
        self.assertEqual(report["commandExitCode"], 0)
        self.assertGreaterEqual(report["resources"]["storageIoBytes"], 2 << 20)
        self.assertGreater(report["resources"]["workerOutputBlocks"], 0)
        self.assertEqual(self.once.read_text(), "1")
