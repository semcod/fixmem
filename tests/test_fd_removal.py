import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import safety, storage  # noqa: E402


class FdRemovalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        visible = mock.patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def declare(self, *entries):
        (self.root / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1", "entries": list(entries),
        }) + "\n")

    def test_nested_symlinks_are_unlinked_without_touching_targets(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep")
        out = self.root / "out"
        (out / "nested").mkdir(parents=True)
        (out / "link-dir").symlink_to(outside, target_is_directory=True)
        (out / "nested" / "link-file").symlink_to(outside / "keep.txt")
        self.declare({
            "pattern": "out", "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "test",
        })
        receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertTrue(receipt["passed"])
        self.assertFalse(out.exists())
        self.assertEqual((outside / "keep.txt").read_text(), "keep")

    def test_open_parent_fd_rejects_symlink_component(self):
        real = self.root / "real"
        real.mkdir()
        (self.root / "alias").symlink_to(real, target_is_directory=True)
        with self.assertRaises(OSError):
            storage._open_parent_fd(self.root, "alias/child")

    def test_remove_rejects_symlink_swap_after_plan(self):
        out = self.root / "out"
        out.mkdir()
        (out / "file").write_text("x")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        (self.root / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1",
            "entries": [{
                "pattern": "out", "kind": "directory", "disposition": "generated",
                "cleanup": "after-success", "reason": "test",
            }],
        }) + "\n")
        plan = storage.cleanup_plan(self.root)
        item = plan["candidates"][0]
        for child in out.iterdir():
            child.unlink()
        out.rmdir()
        out.symlink_to(outside, target_is_directory=True)
        error = storage._remove(self.root, item)
        self.assertIn(error, {"symlink", "path changed after plan"})
        self.assertTrue((outside / "keep").exists())


if __name__ == "__main__":
    unittest.main()
