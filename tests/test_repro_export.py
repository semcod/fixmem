"""Repro checks local capacity and identifies interrupted exports."""

import errno
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import isolation, repro


class ReproExportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        self.base = self.top / "exports"
        self.base.mkdir()
        self.output = self.root / "output"
        self.output.write_text("original")
        (self.root / "write.py").write_text("from pathlib import Path\nPath('output').write_text('original')\n")
        self.command = [sys.executable, "write.py"]

    def export(self):
        return repro.run_repro(self.root, ["output"], self.command, sandbox_root=self.base, keep_sandbox=True)

    def test_worker_out_of_blocks_or_inodes_is_stopped_before_command(self):
        for blocks, inodes in ((0, 1000), (1000, 0)):
            with self.subTest(blocks=blocks, inodes=inodes):
                full = SimpleNamespace(f_frsize=4096, f_bavail=blocks, f_files=1024, f_favail=inodes)
                with patch.object(os, "fstatvfs", return_value=full), \
                        patch.object(isolation, "_run", side_effect=AssertionError), \
                        self.assertRaisesRegex(ValueError, "insufficient.*space"):
                    self.export()
                self.assertEqual(self.output.read_text(), "original")
                self.assertFalse(list(self.base.iterdir()))

    def test_export_checks_capacity_before_creating_a_directory(self):
        statvfs = os.fstatvfs

        def full_export(fd):
            if os.path.samestat(os.fstat(fd), self.base.stat()):
                return SimpleNamespace(f_frsize=4096, f_bavail=0, f_files=1024, f_favail=2)
            return statvfs(fd)

        with patch.object(os, "fstatvfs", side_effect=full_export):
            result = self.export()
        self.assertFalse(result["passed"] or result["contentVerified"] or result["sandboxKept"])
        self.assertIn("insufficient", result["export"]["error"])
        self.assertIsNone(result["export"]["partialPath"])
        self.assertFalse(list(self.base.iterdir()))
        self.assertEqual(self.output.read_text(), "original")

    def test_mid_export_enospc_is_identified_and_never_accepted_as_verified(self):
        original = os.open

        def full(name, flags, *args, **kwargs):
            if (flags & os.O_CREAT and kwargs.get("dir_fd") is not None
                    and str(self.base) in os.readlink(f'/proc/self/fd/{kwargs["dir_fd"]}')):
                raise OSError(errno.ENOSPC, "fixture full")
            return original(name, flags, *args, **kwargs)

        with patch.object(os, "open", side_effect=full):
            result = self.export()
        self.assertFalse(result["passed"] or result["contentVerified"] or result["sandboxKept"])
        self.assertEqual(result["export"]["status"], "incomplete")
        path = Path(result["export"]["partialPath"])
        self.assertEqual(path.parent, self.base)
        self.assertTrue(path.is_dir() and path.name.endswith(".partial"))
        self.assertIsNone(result["sandboxPath"])
        self.assertEqual(self.output.read_text(), "original")

    def test_large_producer_stdout_and_stderr_have_bounded_tails(self):
        with (self.root / "write.py").open("a") as source:
            source.write("import os\nfor fd in (1, 2):\n    for i in range(1024): os.write(fd, b'x' * 8192)\n")
        report = self.export()
        self.assertTrue(report["passed"] and report["sandboxKept"])
        for stream in ("stdout", "stderr"):
            self.assertTrue(report[stream + "Truncated"])
            self.assertLessEqual(len(report[stream]), 4096)
        self.assertEqual(report["export"]["status"], "complete")
        self.assertEqual(list(self.base.iterdir()), [Path(report["sandboxPath"])])
        self.assertEqual(self.output.read_text(), "original")
