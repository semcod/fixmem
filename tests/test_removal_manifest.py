import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cachefile, safety, storage
from fixmem.removal import CheckedTree


class RemovalManifestTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.folder = self.root / "out" / "nested"
        self.folder.mkdir(parents=True)
        self.leaf = self.folder / "result"
        self.leaf.write_bytes(b"before")
        cachefile.write_cache(self.root, [{
            "pattern": "out", "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "disposable example",
        }])
        visible = patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def test_plan_changes_after_equal_size_nested_edit_and_mtime_restore(self):
        plan = storage.cleanup_plan(self.root)
        info = self.leaf.stat()
        self.leaf.write_bytes(b"after!")
        os.utime(self.leaf, ns=(info.st_atime_ns, info.st_mtime_ns))
        next_plan = storage.cleanup_plan(self.root)
        self.assertNotEqual(plan["planId"], next_plan["planId"])
        receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=plan["planId"])
        self.assertEqual(receipt["status"], "plan-mismatch")
        self.assertEqual(receipt["removed"], [])
        self.assertEqual(self.leaf.read_bytes(), b"after!")

    def test_temporary_metadata_is_ordered_and_handles_arbitrary_byte_names(self):
        with closing(CheckedTree()) as one, closing(CheckedTree()) as two:
            names = ["z", "a", "has:colon", os.fsdecode(b"\xff")]
            info = self.leaf.stat()
            for name in names:
                one.add("folder", name, info)
            for name in reversed(names):
                two.add("folder", name, info)
            self.assertEqual(one.digest(), two.digest())
            self.assertEqual([name for name, _ in one.children("folder")], sorted(names, key=os.fsencode))
            self.assertEqual(list(one.children("")), [])

    def test_incomplete_check_never_yields_an_operation(self):
        item = storage.cleanup_plan(self.root)["candidates"][0]
        with patch.object(CheckedTree, "add", side_effect=sqlite3.OperationalError("disk is full")):
            plan = storage.cleanup_plan(self.root)
            self.assertFalse(plan["candidates"])
            self.assertEqual(plan["skipped"][0]["reason"], "unreadable-content")
            self.assertIn("disk is full", storage._remove(self.root, item))
        self.assertTrue(self.leaf.exists())

    def test_final_lstat_failure_blocks_candidate(self):
        original = safety.check_candidate
        original_lstat = os.lstat
        inspected = False

        def inspect(*args, **kwargs):
            nonlocal inspected
            result = original(*args, **kwargs)
            inspected = True
            return result

        def denied(path, *args, **kwargs):
            if inspected and path == self.root / "out":
                raise PermissionError("test")
            return original_lstat(path, *args, **kwargs)

        with patch.object(safety, "check_candidate", inspect), patch.object(os, "lstat", denied):
            plan = storage.cleanup_plan(self.root)
        self.assertFalse(plan["candidates"])
        self.assertTrue(self.leaf.exists())

    def test_edited_or_replaced_descendant_before_removal_is_not_unlinked(self):
        for native in (True, False):
            with self.subTest(descriptors=native), patch.object(storage, "_HAS_DIR_FD", native):
                item = storage.cleanup_plan(self.root)["candidates"][0]
                self.leaf.write_text("changed" if native else "changed again")
                self.assertEqual(storage._remove(self.root, item), "directory-changed")
                self.assertTrue(self.leaf.exists())

    def test_new_entry_is_never_swept_up_after_an_unlink(self):
        original = os.unlink
        late = self.folder / "late.txt"

        def create(name, *args, **kwargs):
            original(name, *args, **kwargs)
            if Path(name).name == "result":
                late.write_bytes(b"keep")

        for native in (True, False):
            with self.subTest(descriptors=native), patch.object(storage, "_HAS_DIR_FD", native):
                self.leaf.write_text("old")
                item = storage.cleanup_plan(self.root)["candidates"][0]
                with patch.object(os, "unlink", create):
                    self.assertIsNotNone(storage._remove(self.root, item))
                if not native:
                    self.assertTrue(self.leaf.exists())
                    self.assertFalse(late.exists())
                    continue
                self.assertEqual(late.read_bytes(), b"keep")
                self.assertFalse(self.leaf.exists())
                late.unlink()

    def test_new_file_or_fifo_under_an_already_checked_name_is_refused(self):
        original = CheckedTree.children

        for native in (True, False):
            for fifo in (False, True):
                with self.subTest(descriptors=native, fifo=fifo), patch.object(storage, "_HAS_DIR_FD", native):
                    item = storage.cleanup_plan(self.root)["candidates"][0]

                    def replace(tree, parent):
                        for row in original(tree, parent):
                            if parent == "nested":
                                self.leaf.unlink()
                                if fifo:
                                    os.mkfifo(self.leaf)
                                else:
                                    self.leaf.write_text("keep")
                            yield row

                    with patch.object(CheckedTree, "children", replace):
                        reason = "directory-changed" if native else "cleanup-backend-unsupported"
                        self.assertEqual(storage._remove(self.root, item), reason)
                    self.assertTrue(self.leaf.exists())
                    self.leaf.unlink()
                    self.leaf.write_text("before")

    def test_ambiguous_malformed_or_oversize_results_prevent_success(self):
        (self.folder / "ok.json").write_text('{"passed":true}')
        self.assertIsNone(safety.run_result(self.folder))
        for value in ('{"ok":false,"ok":true}', "bad", '{"success":"yes"}',
                      '{"passed":true}' + " " * safety.RESULT_LIMIT):
            with self.subTest(length=len(value)):
                (self.folder / "other.json").write_text(value)
                self.assertEqual(safety.run_result(self.folder), "success-unverified")

    def test_exact_link_updates_across_a_tree_and_two_candidates(self):
        other = self.root / "other"
        other.mkdir()
        os.link(self.leaf, self.folder / "second")
        os.link(self.leaf, other / "third")
        outside = self.root / "keep"
        os.link(self.leaf, outside)
        cachefile.write_cache(self.root, [
            {"pattern": name, "kind": "directory", "disposition": "generated",
             "cleanup": "after-success", "reason": "disposable example"} for name in ("other", "out")
        ], merge=True)
        receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertTrue(receipt["passed"], receipt.get("failed"))
        self.assertEqual(len(receipt["removed"]), 2)
        self.assertEqual(outside.read_bytes(), b"before")
        self.assertEqual(outside.stat().st_nlink, 1)
        self.assertEqual(receipt["freed_owned_allocated_bytes"], 0)

    def test_link_change_does_not_authorize_later_edit(self):
        second = self.folder / "second"
        os.link(self.leaf, second)
        item = storage.cleanup_plan(self.root)["candidates"][0]
        original = storage.LinkUpdates.unlink

        def edit(ledger, path, info, **kwargs):
            original(ledger, path, info, **kwargs)
            second.write_bytes(b"edited")

        with patch.object(storage.LinkUpdates, "unlink", edit):
            self.assertEqual(storage._remove(self.root, item), "directory-changed")
        self.assertEqual(second.read_bytes(), b"edited")
