"""Verify the physical boundary even for a declaration below a bind mount."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from fixmem import cachefile, diagnostics, mounts, storage


class CleanupBoundaries(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        self.nested = self.root / "volume"
        for parent in (self.top / "outside", self.nested):
            (parent / "__pycache__").mkdir(parents=True)
            (parent / "__pycache__/keep").write_text("protected")
        cachefile.write_cache(self.root, [
            {"pattern": "volume/__pycache__", "kind": "directory", "disposition": "generated",
             "cleanup": "after-success", "reason": "temporary fixture"}
        ])
        self.visible = (set(), 0)

    def test_mount_above_target_blocks_both_plan_and_last_live_check(self):
        plan = storage.cleanup_plan(self.root, process_snapshot=self.visible)
        item, = plan["candidates"]
        with patch.object(mounts, "snapshot", return_value={"/": 101, str(self.nested): 102}):
            guarded = storage.cleanup_plan(self.root, process_snapshot=self.visible)
            self.assertFalse(guarded["candidates"])
            self.assertEqual(guarded["skipped"][0]["reason"], "foreign-mount")
            with patch.object(storage, "_remove_fd", side_effect=AssertionError):
                self.assertEqual(storage._remove(self.root, item), "foreign-mount")
        self.assertEqual((self.nested / "__pycache__/keep").read_text(), "protected")

    @unittest.skipUnless(sys.platform == "linux" and os.path.exists("/usr/bin/bwrap") and os.geteuid() != 0,
                         "non-root Linux user namespaces")
    def test_real_same_device_bind_is_not_eligible(self):
        # The host directories are private fixtures. Only the worker sees the mount.
        script = """
import json,sys
from pathlib import Path
sys.path.insert(0, '/src')
from fixmem import storage, mounts
p = Path('/case/project')
target = p / 'volume/__pycache__'
mounts_now = mounts.snapshot()
assert p.stat().st_dev == target.stat().st_dev
assert mounts.identity(p, mounts_now) != mounts.identity(target, mounts_now)
plan = storage.cleanup_plan(p, process_snapshot=(set(),0))
print(json.dumps(plan))
"""
        command = ["/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--die-with-parent", "--disable-userns",
                   "--new-session", "--cap-drop", "ALL", "--ro-bind", "/usr", "/usr",
                   "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
                   "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                   "--ro-bind", str(SRC), "/src", "--ro-bind", str(self.top), "/case",
                   "--ro-bind", str(self.top / "outside"), "/case/project/volume",
                   "--clearenv", "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp",
                   "--chdir", "/case/project",
                   "--", "/usr/bin/python3", "-ISB", "-c", script]
        proc = subprocess.run(command, capture_output=True, timeout=15, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan = json.loads(proc.stdout)
        self.assertTrue(plan["passed"], plan)
        self.assertFalse(plan["candidates"])
        self.assertEqual(plan["skipped"][0]["reason"], "foreign-mount")
        self.assertEqual((self.top / "outside/__pycache__/keep").read_text(), "protected")

    def test_unsafe_path_only_backend_refuses_before_mutation(self):
        with patch.object(storage, "_HAS_DIR_FD", False), patch("fixmem.safety.open_paths", return_value=self.visible):
            preview = storage.cleanup_plan(self.root)
            self.assertFalse(preview["applySupported"])
            self.assertTrue(preview["candidates"])
            explanation = diagnostics.explain_path(self.nested / "__pycache__")
            self.assertFalse(explanation["removableByClean"])
            self.assertIn("cleanup-backend-unsupported", explanation["safety"]["reasons"])
            result = storage.apply_cleanup(self.root, confirmed=True, process_snapshot=self.visible)
        self.assertFalse(result["passed"])
        self.assertIn("unsupported", result["status"])
        self.assertTrue((self.nested / "__pycache__/keep").is_file())
