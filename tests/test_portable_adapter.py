import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import audit, cachefile, diagnostics, fileio, index, safety, storage  # noqa: E402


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
        }) + "\n", encoding="utf-8", newline="\n")

    def rule(self, pattern):
        return {
            "pattern": pattern, "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "test",
        }

    def test_path_only_cleanup_cannot_safely_remove_a_tree(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        out = self.root / "out"
        (out / "nested").mkdir(parents=True)
        (out / "nested" / "file").write_text("x")
        if os.name != "nt":
            (out / "link").symlink_to(outside, target_is_directory=True)
        self.declare(self.rule("out"))
        with mock.patch.object(storage, "_HAS_DIR_FD", False):
            receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertFalse(receipt["passed"], receipt)
        self.assertEqual(receipt["status"], "cleanup-backend-unsupported")
        self.assertEqual((out / "nested/file").read_text(), "x")
        self.assertTrue((outside / "keep").exists())

    @unittest.skipUnless(os.name == "nt", "requires Windows junctions")
    def test_junction_to_external_directory_stays_protected(self):
        import _winapi

        with tempfile.TemporaryDirectory() as external:
            target = Path(external).resolve()
            canary = target / "outside.txt"
            canary.write_bytes(b"untouched")
            junction = self.root / "out"
            try:
                _winapi.CreateJunction(str(target), str(junction))
            except OSError as error:
                if getattr(error, "winerror", None) in (1, 50):
                    self.skipTest("junction creation unsupported on this filesystem")
                raise
            try:
                self.assertTrue(fileio.linked(junction.lstat()))
                self.declare(self.rule("out"))
                for path in (junction, junction / canary.name):
                    self.assertEqual(diagnostics.classify_path(path)["classification"], "protected")
                plan = storage.cleanup_plan(self.root)
                self.assertFalse(plan["applySupported"])
                self.assertEqual(plan["candidates"], [])
                receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=plan["planId"])
                self.assertEqual(receipt["status"], "cleanup-backend-unsupported")
                self.assertEqual(canary.read_bytes(), b"untouched")
            finally:
                junction.rmdir()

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

    def test_pinned_parent_swapped_during_listing_keeps_both_trees(self):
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

        with mock.patch.object(storage.CheckedTree, "children", swap):
            self.assertEqual(storage._remove(self.root, item), "directory-changed")
        self.assertTrue(nested.is_symlink())
        self.assertEqual((self.root / "saved/keep").read_text(), "local")
        self.assertEqual((outside / "keep").read_text(), "safe")

    def test_lock_falls_back_when_fcntl_is_unavailable(self):
        (self.root / "out").mkdir()
        self.declare(self.rule("out"))
        with mock.patch.dict(sys.modules, {"fcntl": None}):
            receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertTrue(receipt["passed"], receipt)
        self.assertFalse((self.root / "out").exists())
        self.assertFalse((self.root / ".fixmem" / "cleanup.lock").exists())

    def test_release_does_not_unlink_a_replacement_lock(self):
        lock = storage._CleanupLock(self.root)
        with mock.patch.dict(sys.modules, {"fcntl": None}):
            self.assertIsNone(lock.acquire())
        path = self.root / ".fixmem" / "cleanup.lock"
        path.rename(self.root / "old-lock")
        path.write_text("someone else's lock")
        lock.release()
        self.assertEqual(path.read_text(), "someone else's lock")

    def test_lsof_fallback_reports_paths_and_fails_closed(self):
        target = self.root / "open-file.txt"
        target.write_text("x")
        fake_proc = self.root / "missing-proc"
        with mock.patch.object(safety, "PROC_PATH", fake_proc), \
                mock.patch.object(safety.shutil, "which", return_value="/usr/bin/lsof"), \
                mock.patch.object(safety.subprocess, "run",
                                  return_value=SimpleNamespace(returncode=0, stderr=b"",
                                                               stdout=os.fsencode(f"p1\0\nn{target}\0"))), \
                mock.patch.object(os, "geteuid", return_value=0):
            paths, hidden = self.real_open_paths()
        self.assertIn(str(target), paths)
        self.assertEqual(hidden, 0)
        with mock.patch.object(safety, "PROC_PATH", fake_proc), \
                mock.patch.object(safety.shutil, "which", return_value=None):
            paths, hidden = self.real_open_paths()
        self.assertEqual(paths, set())
        self.assertEqual(hidden, 1)

    def test_partial_lsof_preserves_visible_paths_without_claiming_completeness(self):
        target = self.root / "file\nwith newline"
        capture = SimpleNamespace(returncode=0, stdout=os.fsencode(f"p15\0\nn{target}\0"), stderr=b"")
        with mock.patch.object(safety.shutil, "which", return_value="/usr/bin/lsof"), \
                mock.patch.object(safety.subprocess, "run", return_value=capture) as command:
            with mock.patch.object(os, "geteuid", return_value=1000):
                self.assertEqual(safety._open_paths_lsof(), ({str(target)}, 1))
            self.assertIn("-F0n", command.call_args.args[0])
            with mock.patch.object(os, "geteuid", return_value=0):
                capture.stderr = b"some processes unavailable"
                self.assertEqual(safety._open_paths_lsof(), ({str(target)}, 1))
                capture.stderr = capture.stdout = b""
                self.assertEqual(safety._open_paths_lsof(), (set(), 1))

    def test_missing_or_restricted_proc_listing_is_incomplete(self):
        with mock.patch.object(safety, "PROC_PATH", self.root):
            self.assertEqual(self.real_open_paths(), (set(), 1))
        for options, hidden in ((b"rw,nosuid", False), (b"rw,hidepid=2", True), (b"rw,hidepid=invisible", True)):
            line = b"101 99 0:14 / /proc rw,nosuid - proc proc " + options + b"\n"
            with mock.patch.object(Path, "open", return_value=io.BytesIO(line)):
                self.assertEqual(safety._restricted_proc(), hidden)

    def test_no_fcntl_import_keeps_read_only_entrypoints_available(self):
        code = ("import sys; sys.modules['fcntl']=None; import fixmem; "
                "from fixmem import cli; sys.exit(cli.main(['integrations', '--json']))")
        result = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True,
                                text=True, env=dict(os.environ, PYTHONPATH=str(ROOT / "src")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["readOnly"])
        with mock.patch.dict(sys.modules, {"fcntl": None}):
            with self.assertRaisesRegex(ValueError, "advisory file locks"):
                cachefile.write_cache(self.root, [])
            with self.assertRaisesRegex(ValueError, "advisory file locks"):
                index.build_index(self.root)
        self.assertFalse((self.root / ".cache").exists())

    def test_path_only_matching_and_measurement_skip_links(self):
        output = self.root / "sub" / "__pycache__"
        output.mkdir(parents=True)
        (output / "mod.pyc").write_bytes(b"abc")
        extra = self.root / "private"
        extra.mkdir()
        (extra / "keep").write_text("private")
        (output / "alias").symlink_to(extra)
        self.declare(self.rule("**/__pycache__"))
        with mock.patch.object(fileio, "PINNED_READS", False):
            scan = storage.scan_project(self.root)
            self.assertTrue(scan["passed"], scan)
            self.assertEqual(scan["totals"]["logical_bytes"], 3)
            self.assertEqual(diagnostics.classify_path(output)["files"], 1)
            self.assertTrue(audit.audit_project(self.root)["cacheFile"]["valid"])
            self.assertEqual(fileio.regular_header(output / "alias/keep", 4), b"")
            with self.assertRaisesRegex(ValueError, "directory descriptors"):
                cachefile.write_cache(self.root, [], merge=True)

    def test_reparse_points_and_missing_block_counts(self):
        reparse = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        self.assertTrue(fileio.linked(reparse))
        item = self.root / "output.dat"
        item.write_bytes(b"hello")
        original = os.lstat
        info = item.lstat()
        without_blocks = SimpleNamespace(**{key: getattr(info, key) for key in dir(info)
                                            if key.startswith("st_") and key != "st_blocks"})
        with mock.patch.object(os, "lstat", side_effect=lambda path, **kwargs: (
                without_blocks if path == item else original(path, **kwargs))):
            row = diagnostics.classify_path(item)
        self.assertFalse(row["allocationKnown"])
        self.assertEqual((row["logical_bytes"], row["allocated_bytes"]), (5, 0))


if __name__ == "__main__":
    unittest.main()
