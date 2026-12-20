import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import safety, storage  # noqa: E402


class PortableAdapterTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.real_open_paths = safety.open_paths
        visible = mock.patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def declare(self, *entries):
        (self.root / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1", "entries": list(entries),
        }) + "\n")

    def rule(self, pattern):
        return {
            "pattern": pattern, "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "test",
        }

    def test_portable_removal_without_dir_fd(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        out = self.root / "out"
        (out / "nested").mkdir(parents=True)
        (out / "nested" / "file").write_text("x")
        (out / "link").symlink_to(outside, target_is_directory=True)
        self.declare(self.rule("out"))
        with mock.patch.object(storage, "_HAS_DIR_FD", False):
            receipt = storage.apply_cleanup(self.root, confirmed=True)
        self.assertTrue(receipt["passed"], receipt)
        self.assertFalse(out.exists())
        self.assertTrue((outside / "keep").exists())

    def test_portable_removal_rejects_symlink_swap(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        out = self.root / "out"
        out.mkdir()
        (out / "file").write_text("x")
        self.declare(self.rule("out"))
        item = storage.cleanup_plan(self.root)["candidates"][0]
        (out / "file").unlink()
        out.rmdir()
        out.symlink_to(outside, target_is_directory=True)
        with mock.patch.object(storage, "_HAS_DIR_FD", False):
            error = storage._remove(self.root, item)
        self.assertIn(error, {"symlink", "path changed after plan"})
        self.assertTrue((outside / "keep").exists())

    def test_portable_parent_swapped_during_listing(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("safe")
        nested = self.root / "out" / "nested"
        nested.mkdir(parents=True)
        (nested / "keep").write_text("local")
        self.declare(self.rule("out"))
        item = storage.cleanup_plan(self.root)["candidates"][0]
        original = storage.CheckedTree.children

        def swap(manifest, parent):
            for row in original(manifest, parent):
                if parent == "nested":
                    nested.rename(self.root / "saved")
                    nested.symlink_to(outside, target_is_directory=True)
                yield row

        with mock.patch.object(storage, "_HAS_DIR_FD", False), \
                mock.patch.object(storage.CheckedTree, "children", swap):
            self.assertEqual(storage._remove(self.root, item), "directory-changed")
        self.assertTrue(nested.is_symlink())
        self.assertEqual((self.root / "saved/keep").read_text(), "local")
        self.assertEqual((outside / "keep").read_text(), "safe")

    def test_lock_falls_back_when_fcntl_is_unavailable(self):
        (self.root / "out").mkdir()
        self.declare(self.rule("out"))
        with mock.patch.dict(sys.modules, {"fcntl": None}):
            receipt = storage.apply_cleanup(self.root, confirmed=True)
        self.assertTrue(receipt["passed"], receipt)
        self.assertFalse((self.root / "out").exists())
        self.assertFalse((self.root / ".fixmem" / "cleanup.lock").exists())

    def test_lsof_fallback_reports_paths_and_fails_closed(self):
        target = self.root / "open-file.txt"
        target.write_text("x")
        fake_proc = self.root / "missing-proc"
        with mock.patch.object(safety, "PROC_PATH", fake_proc), \
                mock.patch.object(safety.shutil, "which", return_value="/usr/bin/lsof"), \
                mock.patch.object(safety.subprocess, "run",
                                  return_value=SimpleNamespace(returncode=0, stdout=f"n{target}\n")):
            paths, hidden = self.real_open_paths()
        self.assertIn(str(target), paths)
        self.assertEqual(hidden, 0)
        with mock.patch.object(safety, "PROC_PATH", fake_proc), \
                mock.patch.object(safety.shutil, "which", return_value=None):
            paths, hidden = self.real_open_paths()
        self.assertEqual(paths, set())
        self.assertEqual(hidden, 1)


if __name__ == "__main__":
    unittest.main()
