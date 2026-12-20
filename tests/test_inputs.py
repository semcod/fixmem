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
from fixmem import cli, correlation, inputs, isolation, mounts, regeneration, repro
from fixmem.fileio import pinned_directory


class InputEvidenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        (self.root / "source").mkdir()
        (self.root / "source/data").write_text("private-input")
        (self.root / "source/config").write_text("xxx")
        (self.root / "uv.lock").write_text("v1")
        (self.root / "result").write_text("private-input")
        self.script = self.root / "build.py"
        self.script.write_text(
            "from pathlib import Path\n"
            "Path('result').write_bytes(Path('source/data').read_bytes())\n"
        )
        self.command = [sys.executable, "-I", "build.py", "private-argument"]

    def verify(self):
        return repro.run_repro(self.root, ["result"], self.command, input_paths=["source/data"])

    def test_cli_input_options_and_redacted_evidence(self):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(["repro", "--input", "source/config", str(self.root),
                               "--input=source/data", "--remove", "result", "--json", "--", *self.command])
        self.assertEqual(result, 0, output.getvalue())
        report = json.loads(output.getvalue())
        self.assertTrue(report["passed"] and report["inputsUnchanged"])
        self.assertEqual({row["path"]: row["role"] for row in report["inputs"]["files"]}, {
            "build.py": "script", "source/data": "declared-source", "source/config": "declared-source",
            "uv.lock": "manifest",
        })
        evidence = correlation.correlate(self.root, [report]).paths["result"][0]
        self.assertEqual(evidence["inputs"], ["build.py", "source/config", "source/data", "uv.lock"])
        self.assertEqual(evidence["network"], "isolated")
        self.assertNotIn("private-input", json.dumps(evidence))
        self.assertNotIn("private-argument", json.dumps(evidence))
        self.assertNotIn("sha256", json.dumps(evidence))

    def test_timing_and_reproduction_depend_on_local_inputs(self):
        report = self.verify()
        candidate = {"projectRoot": str(self.root), "path": "result"}
        fresh = candidate.copy()
        regeneration.apply_timings([fresh], [report], [])
        self.assertEqual(fresh["regenerationCostSource"], "measured")
        for name in ("source/data", "build.py", "uv.lock", "package.json"):
            with self.subTest(path=name):
                path = self.root / name
                before = path.read_bytes() if path.exists() else None
                path.write_bytes(b"edited")
                item = candidate.copy()
                regeneration.apply_timings([item], [report], [])
                self.assertEqual(item["regenerationCostSource"], "heuristic")
                result = correlation.correlate(self.root, [report])
                self.assertFalse(result.paths)
                self.assertEqual(result.ignored["stale-inputs"], 1)
                if before is None:
                    path.unlink()
                else:
                    path.write_bytes(before)
                self.assertTrue(inputs.current(self.root, report))
        (self.root / "uv.lock").unlink()
        self.assertFalse(inputs.current(self.root, report))

    def test_unstable_source_fails_even_for_matching_output(self):
        original = isolation._run

        def changed(*args):
            result = original(*args)
            self.script.write_text("pass\n")
            return result

        with patch.object(isolation, "_run", changed):
            report = self.verify()
        self.assertTrue(report["allRegenerated"])
        self.assertFalse(report["inputsUnchanged"])
        self.assertFalse(report["passed"])
        self.assertIsNone(regeneration.sample(report))

    def test_concurrent_live_output_change_invalidates_a_matching_copy(self):
        original = isolation._run

        def changed(*args):
            result = original(*args)
            (self.root / "result").write_text("different live result")
            return result

        with patch.object(isolation, "_run", changed):
            report = self.verify()
        self.assertTrue(report["allRegenerated"])
        self.assertTrue(report["inputsUnchanged"])
        self.assertFalse(report["passed"])
        self.assertFalse(report["originalsUnchanged"])
        self.assertFalse(report["contentVerified"])
        self.assertIsNone(regeneration.sample(report))

    def test_tool_or_argv_change_invalidates_earlier_measurement(self):
        report = self.verify()
        candidate = {"projectRoot": str(self.root), "path": "result"}
        self.assertTrue(report["originalsUnchanged"])
        self.assertEqual(report["inputs"]["tool"]["kind"], "system")
        for change in ({"command": [*self.command, "new-option"]}, {"executable": "sh"},
                       {"originalsUnchanged": False}, {"removed": [{"path": "result", "removed": 1}]}):
            with self.subTest(change=change):
                edited = dict(report, **change)
                item = candidate.copy()
                regeneration.apply_timings([item], [edited], [])
                self.assertEqual(item["regenerationCostSource"], "heuristic")
                self.assertFalse(correlation.correlate(self.root, [edited]).paths)
        with patch.object(inputs, "_tool", return_value={"kind": "system", "inode": 0}):
            self.assertFalse(inputs.current(self.root, report))
            self.assertFalse(correlation.correlate(self.root, [report]).paths)
            regeneration.apply_timings([candidate], [report], [])
            self.assertEqual(candidate["regenerationCostSource"], "heuristic")

    def test_executable_inside_project_is_an_input_without_a_dot_prefix(self):
        executable = self.root / "source/build"
        executable.write_text("#!/bin/sh\ncat source/data > result\n")
        executable.chmod(0o700)
        report = repro.run_repro(self.root, ["result"], ["source/build"], input_paths=["source/data"])
        self.assertTrue(report["passed"], report["stderr"])
        self.assertIn("source/build", {item["path"] for item in report["inputs"]["files"]})
        executable.chmod(0o600)
        self.assertFalse(inputs.current(self.root, report))
        executable.chmod(0o700)
        self.assertTrue(inputs.current(self.root, report))
        executable.write_text("#!/bin/sh\nexit 1\n")
        self.assertFalse(inputs.current(self.root, report))

    def test_declared_inputs_must_be_safe_and_bounded(self):
        (self.root / "alias").symlink_to(self.root / "source")
        (self.root / "link").symlink_to(self.root / "source/data")
        os.mkfifo(self.root / "fifo")
        with pinned_directory(self.root) as project:
            for name in ("result", "missing", "/etc/passwd", "./build.py", "source/../build.py",
                         "alias/data", "link", "fifo", ".env", ".aws/config", "source"):
                with self.subTest(path=name), self.assertRaises((ValueError, OSError)):
                    inputs.describe(project, self.command, [name], ["result"])
            with patch.object(inputs, "INPUT_LIMIT", self.script.stat().st_size), \
                    self.assertRaisesRegex(ValueError, "input byte limit"):
                inputs.describe(project, self.command, ["source/data"], ["result"])
            with self.assertRaisesRegex(ValueError, "at most"):
                inputs.describe(project, self.command, ["source/data"] * 33, ["result"])

    def test_untrusted_or_unrelated_reports_are_rejected(self):
        report = self.verify()
        for fields in ({"inputsUnchanged": False}, {"command": [[]]}, {"inputs": {"declared": [[]]}},
                       {"inputs": None}, {"command": ["python3", "../build.py"]}, {"removePaths": [[]]}):
            with self.subTest(fields=fields):
                self.assertFalse(correlation.correlate(self.root, [dict(report, **fields)]).paths)
        with patch.object(inputs, "current", side_effect=AssertionError):
            regeneration.apply_timings([], [report], [])
            self.assertFalse(correlation.correlate(self.top, [report]).paths)
            self.assertFalse(correlation.correlate(self.root, [report], only="unrelated").paths)
        with redirect_stdout(io.StringIO()) as output, patch.object(regeneration, "read_report", side_effect=AssertionError):
            self.assertEqual(cli.main(["optimize", str(self.root), "--target-free", "1",
                                       *(["--repro-report", "sample"] * 17)]), 1)
        self.assertIn("at most 16", output.getvalue())

    def test_report_parent_link_and_nested_mount_are_rejected(self):
        (self.top / "alias").symlink_to(self.root)
        (self.root / "report").write_text("{}")
        with self.assertRaises(ValueError):
            regeneration.read_json_report(self.top / "alias" / "report")
        with patch.object(mounts, "descriptor_mount", side_effect=[1, 2]), \
                self.assertRaisesRegex(ValueError, "mount boundary"):
            regeneration.project_fingerprint(self.root, "result")

    def test_hardlinked_credentials_are_not_copied(self):
        (self.root / ".env").write_text("private")
        os.link(self.root / ".env", self.root / "alias")
        self.script.write_text(self.script.read_text() + "assert not Path('alias').exists()\n")
        report = self.verify()
        self.assertTrue(report["passed"], report["stderr"])
        with pinned_directory(self.root) as project, self.assertRaisesRegex(ValueError, "single-link"):
            inputs.describe(project, self.command, ["alias"], ["result"])

    def test_target_budgets_are_shared_across_files(self):
        for name in ("a", "b"):
            (self.root / name).write_bytes(b"1234")
        with patch.object(isolation, "_run", side_effect=AssertionError), \
                self.assertRaisesRegex(ValueError, "fingerprint byte limit"):
            repro.run_repro(self.root, ["a", "b"], self.command, max_copy_bytes=6)
        with patch.object(isolation, "_run", side_effect=AssertionError), \
                self.assertRaisesRegex(ValueError, "fingerprint entry limit"):
            repro.run_repro(self.root, ["a", "b"], self.command, max_entries=1)
