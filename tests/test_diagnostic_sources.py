"""Classify live process use and disclose source exclusions without sampling devices."""

import io
import json
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, cli, diagnostics, index, open_inventory, safety


class DiagnosticSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "pyproject.toml").touch()

    def test_links_to_files_directories_and_dangling_links_cannot_be_eligible(self):
        for name, target in (("regular", "pyproject.toml"), ("folder", "."), ("broken", "missing")):
            alias = self.root / name
            alias.symlink_to(target)
            with self.subTest(target=target), patch.object(safety, "open_paths", side_effect=AssertionError):
                record = diagnostics.classify_path(alias)
                self.assertEqual((record["kind"], record["classification"]), ("symlink", "protected"))
                self.assertEqual(record["cleanup"], "never")
                self.assertFalse(record["automatic_delete"])

    @unittest.skipUnless(sys.platform == "linux", "real proc descriptor check")
    def test_live_open_file_and_its_directory_are_protected(self):
        folder = self.root / "__pycache__"
        folder.mkdir()
        target = folder / "module.pyc"
        with target.open("wb"):
            for path in (target, folder):
                result = diagnostics.classify_path(path)
                self.assertEqual(result["classification"], "protected")
                self.assertTrue(result["open_by_process"])
                self.assertFalse(result["automatic_delete"])
                self.assertEqual(result["cleanup"], "never")

    def test_one_visibility_snapshot_per_command_and_no_false_assurance(self):
        files = [self.root / name for name in ("input.txt", "module.pyc")]
        for item in files:
            item.touch()
        stream = io.StringIO()
        with patch.object(safety, "open_paths", return_value=(set(), 2)) as probe, redirect_stdout(stream):
            self.assertEqual(cli.main(["classify", *map(str, files), "--json"]), 0)
        probe.assert_called_once_with()
        rows = json.loads(stream.getvalue())["results"]
        self.assertEqual(len(rows), 2)
        for record in rows:
            self.assertEqual(record["process_visibility"], "incomplete")
            self.assertFalse(record["automatic_delete"])
            self.assertIsNone(record["open_by_process"])
            self.assertTrue(record["reviewRequired"])
        with patch.object(safety, "open_paths", return_value=(set(), 0)):
            result = diagnostics.classify_path(files[0])
        self.assertEqual(result["process_visibility"], "complete")
        self.assertFalse(result["open_by_process"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "special files need a POSIX fixture")
    def test_explain_special_files_and_oversize_sources_in_live_and_indexed_scans(self):
        fifo = self.root / "stream.py"
        os.mkfifo(fifo)
        (self.root / "fat.py").write_bytes(b"#" * 512001)
        (self.root / "writer.py").write_text("open('runtime/idx', 'w')\n")
        (self.root / "link.py").symlink_to("writer.py")
        with socket.socket(socket.AF_UNIX) as sock:
            previous = os.getcwd()
            try:
                os.chdir(self.root)
                sock.bind("endpoint.js")
            finally:
                os.chdir(previous)
            snapshot = index.build_index(self.root)
            original = os.open

            def guard(path, flags, *args, **kwargs):
                if Path(path).name in {"stream.py", "endpoint.js", "link.py", "fat.py"}:
                    raise AssertionError(f"opened excluded source {path}")
                return original(path, flags, *args, **kwargs)

            with patch.object(os, "open", side_effect=guard), open_inventory(snapshot) as inv:
                live = analysis.analyze_project(self.root)
                indexed = analysis.analyze_project(self.root, inventory=inv)
                report = audit.audit_project(self.root, analyze=True)
            self.assertEqual(live, indexed)
            self.assertTrue(live["complete"])
            self.assertEqual(live["filesScanned"], 1)
            skipped = {row["path"]: row["reason"] for row in live["exclusions"]}
            self.assertEqual(skipped, {"stream.py": "special-file", "endpoint.js": "special-file",
                                       "link.py": "symlink", "fat.py": "max-file-bytes"})
            self.assertEqual(live["summary"]["excluded"], 4)
            self.assertEqual(report["analysis"]["exclusions"], live["exclusions"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX race fixture")
    def test_replacing_empty_regular_source_with_fifo_during_open_is_not_success(self):
        target = self.root / "writer.py"
        target.touch()
        original = os.open
        swapped = False

        def replace(path, flags, *args, **kwargs):
            nonlocal swapped
            if Path(path).name == target.name and not swapped:
                self.assertTrue(flags & os.O_NONBLOCK)
                target.unlink()
                os.mkfifo(target)
                swapped = True
            return original(path, flags, *args, **kwargs)

        with patch.object(os, "open", side_effect=replace):
            report = analysis.analyze_project(self.root)
        self.assertTrue(swapped)
        self.assertFalse(report["complete"])
        self.assertEqual(report["summary"]["errors"], 1)
        self.assertIn("writer.py", report["errors"][0])

    def test_error_and_exclusion_examples_are_bounded_and_totals_are_exact(self):
        for n in range(100):
            (self.root / f"{n}.py").write_text("if broken:\n")
            (self.root / f"{n}.ts").write_bytes(b"x" * 100)
        report = analysis.analyze_project(self.root, max_file_bytes=50)
        self.assertFalse(report["complete"])
        self.assertEqual(report["summary"]["parseErrors"], 100)
        self.assertEqual(report["summary"]["errors"], 100)
        self.assertEqual(report["summary"]["excluded"], 100)
        self.assertEqual(report["summary"]["exclusionCounts"], {"max-file-bytes": 100})
        self.assertEqual(len(report["exclusions"]), 64)
        self.assertEqual(len(report["errors"]), 64)
