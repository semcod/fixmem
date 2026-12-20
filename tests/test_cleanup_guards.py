"""Regression tests for data that cleanup must not remove."""
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import cli, safety, storage


def rule(pattern, disposition="generated", cleanup="after-success", kind="directory"):
    return {"pattern": pattern, "kind": kind, "disposition": disposition, "cleanup": cleanup, "reason": "test"}


def qcow2(path, backing=None):
    name = str(backing).encode() if backing else b""
    header = struct.pack(">4sIQI", b"QFI\xfb", 3, 104 if name else 0, len(name))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header.ljust(104, b"\0") + name.ljust(600, b"\0"))


class CleanupGuardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        visible = mock.patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def declare(self, *entries, root=None):
        ((root or self.root) / ".cache").write_text(
            json.dumps({"schema": "wellmanifest.cache/v1", "entries": list(entries)}) + "\n")

    def apply(self, **options):
        expected = storage.cleanup_plan(self.root, **options)["planId"]
        receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected, **options)
        return [item["path"] for item in receipt["removed"]], {
            item["path"]: item["reason"] for item in receipt["skipped"]}

    def work(self, name, **result):
        path = self.root / "work" / name
        path.mkdir(parents=True)
        (path / "data").write_text("x")
        if result:
            (path / "qualification.json").write_text(json.dumps(result))
        return path

    def git(self, path, *names):
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        if names:
            subprocess.run(["git", "-C", str(path), "add", "--", *names], check=True)

    def test_base_image_of_an_outside_overlay_stays(self):
        used, free = self.work("used", passed=True), self.work("free", passed=True)
        for path in (used, free):
            qcow2(path / "base.qcow2")
            qcow2(path / "own.qcow2", "base.qcow2")
        qcow2(self.root / "runs/overlay.qcow2", used / "base.qcow2")
        self.declare(rule("work/*", "temporary"))
        self.assertEqual(self.apply(), (["work/free"], {"work/used": "disk-image-in-use"}))

    def test_relative_json_and_raw_bases_are_resolved(self):
        for name in ("relative", "json", "raw"):
            (self.work(name, passed=True) / "base.img").write_bytes(b"raw disk" * 200)
        qcow2(self.root / "runs/a.qcow2", "../work/relative/base.img")
        qcow2(self.root / "runs/b.qcow2", 'json:{"driver":"raw","file":{"filename":"%s"}}' % (self.root / "work/json/base.img"))
        qcow2(self.root / "runs/c.qcow2", "file:" + str(self.root / "work/raw/base.img"))
        self.declare(rule("work/*", "temporary"))
        self.assertEqual(self.apply()[0], [])

    def test_manual_entries_need_an_explicit_option(self):
        (self.root / "dist").mkdir()
        self.declare(rule("dist", cleanup="manual"))
        self.assertEqual(self.apply(), ([], {"dist": "manual-review"}))
        self.assertEqual(self.apply(include_manual=True)[0], ["dist"])

    def test_manual_path_also_protects_its_parent(self):
        (self.work("a", passed=True) / "keep").mkdir()
        self.declare(rule("work/*", "temporary"), rule("work/a/keep", cleanup="manual"))
        self.assertEqual(self.apply(), ([], {"work/a": "contains-skipped-path", "work/a/keep": "manual-review"}))

    def test_after_success_needs_a_successful_result(self):
        self.work("good", passed=True)
        self.work("bad", passed=False)
        self.work("unknown")
        (self.work("mixed", passed=True) / "second.json").write_text('{"ok": false}')
        self.declare(rule("work/*", "temporary"))
        self.assertEqual(self.apply(), (["work/good"], {
            "work/bad": "run-failed", "work/mixed": "run-failed", "work/unknown": "success-unverified"}))

    def test_database_inside_a_directory_blocks_it(self):
        for name in ("out", ".mypy_cache"):
            (self.root / name / "deep").mkdir(parents=True)
            base = sqlite3.connect(self.root / name / "deep" / "state")
            base.execute("create table t (a)")
            base.commit()
            base.close()
        self.declare(rule("out"), rule(".mypy_cache"))
        self.assertEqual(self.apply(), ([".mypy_cache"], {"out": "database-file"}))

    def test_symlink_never_removes_its_target(self):
        (self.root / "src").mkdir()
        (self.root / "src/code.py").write_text("x")
        (self.root / "out").symlink_to("src")
        (self.root / "alias").symlink_to(".")
        self.declare(rule("out"), rule("alias/src"))
        self.assertEqual(self.apply(), ([], {"out": "symlink", "alias/src": "unsafe-path"}))
        self.assertTrue((self.root / "src/code.py").exists())

    def test_tracked_files_are_protected_below_a_container(self):
        repo = self.root / "repo"
        for name in ("dist", "out"):
            (repo / name).mkdir(parents=True)
            (repo / name / "file").write_text("x")
        self.git(repo, "dist/file")
        self.declare(rule("repo/dist"), rule("repo/out"))
        self.assertEqual(self.apply(), (["repo/out"], {"repo/dist": "git-tracked"}))

    def test_tracked_files_are_protected_in_a_repository_subfolder(self):
        repository, self.root = self.root, self.root / "packages/app"
        (self.root / "dist").mkdir(parents=True)
        (self.root / "dist/file").write_text("x")
        self.git(repository, "packages/app/dist/file")
        self.declare(rule("dist"))
        self.assertEqual(self.apply(), ([], {"dist": "git-tracked"}))

    def test_discovery_descends_into_a_container(self):
        (self.root / "Makefile").write_text("")
        for name in ("one", "two"):
            self.git(self.root / name)
        (self.root / "plain").mkdir()
        (self.root / "plain/package.json").write_text("{}")
        self.declare(root=self.root / "two")
        for start in (self.root, self.root.parent):
            with mock.patch.object(storage, "DISCOVERY_SKIP", storage.DISCOVERY_SKIP | {
                    item.name for item in self.root.parent.iterdir() if item != self.root}):
                found = storage.discover_projects(start, require_cache=False)
            self.assertEqual([item.name for item in found], ["one", "plain", "two"])

    def test_commands_treat_a_container_as_a_workspace(self):
        (self.root / "Makefile").write_text("")
        for name in ("one", "two"):
            self.git(self.root / name)
            (self.root / name / "__pycache__").mkdir()
        self.assertFalse(cli._is_project_root(self.root))
        self.assertTrue(cli._is_project_root(self.root / "one"))

    def test_receipt_exists_before_the_first_removal(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))

        def interrupted(descriptor, device, **kwargs):
            written = list((self.root / ".fixmem/receipts").glob("*.json"))
            self.assertEqual(json.loads(written[0].read_text())["status"], "started")
            raise KeyboardInterrupt

        with mock.patch.object(storage, "_empty_directory_fd", interrupted), self.assertRaises(KeyboardInterrupt):
            self.apply()
        receipt, = (self.root / ".fixmem/receipts").glob("*.json")
        self.assertEqual(json.loads(receipt.read_text())["planned"], ["out"])
        self.assertEqual((self.root / ".fixmem/.gitignore").read_text(), "*\n")

    def test_receipt_failure_blocks_cleanup_by_default(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        with mock.patch.object(storage, "_write_receipt", side_effect=OSError(28, "No space left")):
            receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["status"], "receipt-failed")
        self.assertTrue((self.root / "out").exists())

    def test_receipt_failure_can_be_explicitly_acknowledged(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        with mock.patch.object(storage, "_write_receipt", side_effect=OSError(28, "No space left")):
            receipt = storage.apply_cleanup(self.root, confirmed=True, allow_unreceipted=True,
                                            expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertTrue(receipt["passed"])
        self.assertEqual(receipt["status"], "finished-unreceipted")
        self.assertFalse(receipt["receiptWritten"])
        self.assertFalse((self.root / "out").exists())
        self.assertIn("receipt not written", " ".join(receipt["warnings"]))

    def test_receipt_falls_back_to_emergency_directory(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        emergency = self.root / "emergency-receipts"
        real_write = storage._write_receipt

        def write(path, receipt):
            if path.parent.parent.name == ".fixmem":
                raise OSError(28, "No space left")
            real_write(path, receipt)

        with mock.patch.dict(os.environ, {"FIXMEM_EMERGENCY_DIR": str(emergency)}), \
                mock.patch.object(storage, "_write_receipt", side_effect=write):
            receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertTrue(receipt["passed"])
        self.assertTrue(receipt["receiptWritten"])
        self.assertEqual(receipt["status"], "finished")
        self.assertTrue((emergency).is_dir())
        self.assertTrue(Path(receipt["receipt"]).is_file())
        self.assertFalse((self.root / "out").exists())

    def test_cleanup_lock_blocks_concurrent_apply(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        other = storage._CleanupLock(self.root)
        self.assertIsNone(other.acquire())
        blocked = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertEqual((blocked["status"], blocked["passed"]), ("locked", False))
        self.assertTrue((self.root / "out").exists())
        other.release()
        self.assertTrue(storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])["passed"])

    def test_killed_run_does_not_leave_the_project_locked(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        code = ("import os, sys; from pathlib import Path; from fixmem import storage;"
                "error = storage._CleanupLock(Path(sys.argv[1])).acquire(); os._exit(9 if error is None else 1)")
        ended = subprocess.run([sys.executable, "-c", code, str(self.root)], check=False,
                               env={"PYTHONPATH": str(ROOT / "src")})
        self.assertEqual(ended.returncode, 9)
        self.assertEqual(storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])["status"], "finished")

    def test_full_disk_can_be_cleaned_in_emergency_mode(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        full = OSError(28, "No space left")
        with mock.patch.object(Path, "mkdir", side_effect=full), mock.patch.object(os, "write", side_effect=full), \
                mock.patch.object(Path, "write_text", side_effect=full):
            receipt = storage.apply_cleanup(self.root, confirmed=True, allow_unreceipted=True,
                                            expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertEqual(receipt["status"], "finished-unreceipted")
        self.assertFalse((self.root / "out").exists())

    def test_image_root_finds_an_overlay_outside_the_project(self):
        top, self.root = self.root, self.root / "project"
        qcow2(self.work("used", passed=True) / "base.qcow2")
        qcow2(top / "machines/overlay.qcow2", self.root / "work/used/base.qcow2")
        self.declare(rule("work/*", "temporary"))
        self.assertEqual(self.apply(image_roots=[top / "machines"]), ([], {"work/used": "disk-image-in-use"}))
        with self.assertRaises(ValueError):
            self.apply(image_roots=[top / "typo"])
        workspace = storage.cleanup_workspace_plan(top, image_roots=[top / "machines"])
        self.assertEqual(workspace["projects"][0]["candidates"], [])
        self.assertEqual(self.apply()[0], ["work/used"])

    def test_tool_caches_do_not_need_the_image_scan(self):
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__/a.pyc").write_bytes(b"x")
        self.declare(rule("**/__pycache__"), rule("**/*.pyc", kind="file"))
        with mock.patch.object(safety, "DiskImages", side_effect=AssertionError("scanned")):
            self.assertEqual(self.apply()[0], ["__pycache__"])

    def test_unreadable_processes_and_folders_are_reported(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        with mock.patch.object(safety, "open_paths", return_value=(set(), 3)):
            plan = storage.cleanup_plan(self.root)
        self.assertIn("3 processes", plan["warnings"][0])

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_unreadable_folder_blocks_disk_images(self):
        qcow2(self.work("image", passed=True) / "base.qcow2")
        self.work("plain", passed=True)
        hidden = self.root / "hidden"
        hidden.mkdir()
        hidden.chmod(0)
        self.addCleanup(hidden.chmod, 0o700)
        self.declare(rule("work/*", "temporary"))
        removed, skipped = self.apply()
        self.assertEqual(removed, ["work/plain"])
        self.assertEqual(skipped, {"work/image": "disk-image-unverified"})


if __name__ == "__main__":
    unittest.main()
