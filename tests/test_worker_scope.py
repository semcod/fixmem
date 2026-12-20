import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cli, isolation, run_repro


class WorkerScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "output").write_text("expected")
        self.command = [sys.executable, "-c", "from pathlib import Path; Path('output').write_text('expected')"]

    def test_explicit_cgroup_requirement_never_falls_back(self):
        with patch.object(isolation, "SYSTEMD_RUN", "/missing"), \
                patch.object(isolation, "_run", side_effect=AssertionError):
            for args in (["--require-cgroup", str(self.root)], [str(self.root), "--require-cgroup"]):
                with self.subTest(args=args), redirect_stdout(io.StringIO()) as output:
                    status = cli.main(["repro", *args, "--remove", "output", "--", *self.command])
                    self.assertEqual(status, 1)
                    self.assertIn("requires systemd-run", output.getvalue())
        with patch.object(isolation, "_scope", side_effect=AssertionError):
            report = run_repro(self.root, ["output"], self.command)
            self.assertTrue(report["passed"])
            self.assertIsNone(report["workerCgroup"])

    def test_all_limits_are_checked_including_swap(self):
        valid = {"memory.max": str(512 << 20), "memory.swap.max": "0", "pids.max": "64",
                 "cpu.max": "100000 100000"}
        for name, value in valid.items():
            (self.root / name).write_text(value + "\n")
        self.assertEqual(isolation._limits(self.root)["tasksMax"], 64)
        for name, value in (("memory.max", "max"), ("memory.max", str(513 << 20)),
                            ("memory.swap.max", "1"), ("pids.max", "65"), ("pids.max", "max"),
                            ("cpu.max", "max 100000"), ("cpu.max", "200000 100000"), ("cpu.max", "0 0")):
            with self.subTest(name=name, value=value):
                (self.root / name).write_text(value + "\n")
                with self.assertRaises(ValueError):
                    isolation._limits(self.root)
                (self.root / name).write_text(valid[name] + "\n")

    def test_membership_and_quiescence_are_required(self):
        with patch.object(Path, "read_text", return_value="0::/somewhere/unexpected.scope\n"):
            with self.assertRaisesRegex(ValueError, "did not join"):
                isolation._verified_scope(1234, "expected.scope")
        (self.root / "cgroup.events").write_text("populated 1\nfrozen 0\n")
        with patch.object(isolation.time, "monotonic", side_effect=[0, 3]):
            with self.assertRaisesRegex(ValueError, "still populated"):
                isolation._require_empty(self.root)
        (self.root / "cgroup.events").write_text("populated 0\nfrozen 0\n")
        isolation._require_empty(self.root)


@unittest.skipUnless(os.environ.get("FIXMEM_TEST_CGROUP") == "1", "requires systemd user scope opt-in")
class LiveWorkerScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "output").write_text("expected")

    def test_multiple_workers_and_literal_arguments(self):
        builder = self.root / "producer.py"
        builder.write_text(
            "import subprocess, sys\n"
            "from pathlib import Path\n"
            "assert sys.argv[1] == '$HOME'\n"
            "code = 'import time; data = bytearray(16 << 20); time.sleep(.1)'\n"
            "children = [subprocess.Popen([sys.executable, '-c', code]) for _ in range(4)]\n"
            "assert all(child.wait() == 0 for child in children)\n"
            "Path('output').write_text('expected')\n"
        )
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(["repro", str(self.root), "--require-cgroup", "--json", "--remove", "output",
                               "--", sys.executable, "producer.py", "$HOME"])
        self.assertEqual(result, 0, output.getvalue())
        report = json.loads(output.getvalue())
        self.assertTrue(report["contentVerified"])
        group = report["workerCgroup"]
        self.assertTrue(group["emptyAfterExit"])
        self.assertLessEqual(group["memoryMaxBytes"], 512 << 20)
        self.assertEqual(group["swapMaxBytes"], 0)
        self.assertLessEqual(group["tasksMax"], 64)
        self.assertLessEqual(group["cpuQuotaMicros"], group["cpuPeriodMicros"])

    def test_timeout_covers_detached_child(self):
        command = [sys.executable, "-c",
                   "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', "
                   "'import time; time.sleep(20)'], start_new_session=True); "
                   "print('spawned', flush=True); time.sleep(20)"]
        report = run_repro(self.root, ["output"], command, timeout=0.5, require_cgroup=True)
        self.assertIn("spawned", report["stdout"])
        self.assertTrue(report["timedOut"])
        self.assertEqual(report["exitCode"], 124)
        self.assertFalse(report["passed"])
        self.assertTrue(report["workerCgroup"]["emptyAfterExit"])
        self.assertEqual((self.root / "output").read_text(), "expected")

    def test_changed_limits_prevent_the_operator_command_from_starting(self):
        original = isolation._verified_scope
        calls = 0

        def changed(pid, unit):
            nonlocal calls
            calls += 1
            path, limits = original(pid, unit)
            if calls == 2:
                limits["tasksMax"] = 65
            return path, limits

        with patch.object(isolation, "_verified_scope", changed), \
                patch.object(isolation, "_run", side_effect=AssertionError), \
                self.assertRaisesRegex(ValueError, "changed during project copy"):
            run_repro(self.root, ["output"], [sys.executable, "-c", "pass"], require_cgroup=True)
