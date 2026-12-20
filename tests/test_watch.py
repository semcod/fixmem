import os
import sqlite3
import struct
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import InventoryWatch, events, index, index_store, observe, open_inventory, profiles
from fixmem.budget import ScanBudget


class WatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.folder = self.root / "runtime/deep"
        self.folder.mkdir(parents=True)
        self.path = self.folder / "data.bin"
        self.path.write_bytes(b"old")

    def live(self):
        watch = InventoryWatch(self.root)
        watch.__enter__()
        self.addCleanup(watch.__exit__)
        first = watch.refresh()
        self.assertTrue(first["complete"])
        if not first["watchAvailable"]:
            self.skipTest("inotify unavailable")
        return watch

    def snapshot(self, report):
        with closing(sqlite3.connect(report["database"])) as db:
            return db.execute(
                "SELECT path,kind,size,mtime_ns,dev,ino,parent,blocks,ctime_ns,nlink,mount_id "
                "FROM entries ORDER BY path"
            ).fetchall()

    def compare_full(self, report):
        before = self.snapshot(report)
        full = index.build_index(self.root)
        self.assertEqual(full["rootEntries"], report["rootEntries"])
        self.assertEqual(self.snapshot(full), before)
        self.assertEqual(full["reused"], full["scanned"])

    def test_refresh_rescans_when_profile_changes_between_generations(self):
        watch = self.live()
        with patch.object(profiles, "PROFILE_VERSION", "revised"):
            result = watch.refresh()
            self.assertFalse(result["incremental"])
            self.assertEqual(result["watchFallback"], "baseline-changed")
            self.assertEqual(result["profileVersion"], "revised")
            self.compare_full(result)

    def test_deep_change_uses_no_directory_walk(self):
        watch = self.live()
        self.path.write_bytes(b"new")
        with patch.object(index, "_scan_directory", side_effect=AssertionError("unexpected full scan")):
            second = watch.refresh(capture_changes=True)
            idle = watch.refresh(capture_changes=True)
        self.assertTrue(second["incremental"] and second["complete"])
        self.assertEqual(second["changes"]["modified"], ["runtime/deep/data.bin"])
        self.assertEqual(second["scanned"], 2)
        self.assertEqual(idle["scanned"], 0)
        self.assertEqual(idle["filesystemEvents"], [])
        self.compare_full(idle)

    def test_diff_work_tracks_changed_paths_with_both_schema_seven_indexes(self):
        # A four-entry refresh can still scan every row in the SQL diff.
        # Count VM instructions independently of filesystem speed or caching.
        with closing(sqlite3.connect(":memory:")) as db:
            index_store.initialize(db)
            db.execute("INSERT INTO roots(id,root,published) VALUES(1,'project',3)")
            insert = (
                "INSERT INTO versions(root_id,path,kind,size,mtime_ns,dev,ino,updated_at,parent,born,retired) "
                "VALUES(1,?,'file',0,0,1,1,0,'',?,?)"
            )
            db.executemany(insert, ((str(i), 1, None) for i in range(10_000)))
            db.executemany(insert, [
                ("modified", 1, 2), ("modified", 2, 3), ("modified", 3, None),
                ("back", 1, 2), ("back", 3, None), ("gone", 1, 3), ("transient", 3, 3),
            ])
            for layout in ("covering", "original"):
                if layout == "original":
                    db.execute("DROP INDEX children")
                    db.execute("CREATE INDEX children ON versions(root_id,parent,kind,path)")
                with self.subTest(layout=layout):
                    ticks = []
                    db.set_progress_handler(lambda: ticks.append(1), 1_000)
                    try:
                        changes = index_store.changes(db, "project", 3, ScanBudget())
                    finally:
                        db.set_progress_handler(None, 0)
                    self.assertEqual(changes, {"created": {"back": "file"}, "modified": ["modified"],
                                              "deleted": ["gone"], "stoppedReason": None})
                    self.assertLess(len(ticks), 10, "SQL diff scanned unrelated versions")

    def test_create_subtree_move_and_delete(self):
        watch = self.live()
        nested = self.folder / "another"
        (nested / "sub").mkdir(parents=True)
        (nested / "sub/foo").touch()
        self.path.rename(self.root / "renamed")
        first = watch.refresh(capture_changes=True)
        self.assertTrue(first["incremental"])
        self.assertEqual(set(first["changes"]["created"]), {
            "runtime/deep/another", "runtime/deep/another/sub", "runtime/deep/another/sub/foo", "renamed",
        })
        self.assertEqual(first["changes"]["deleted"], ["runtime/deep/data.bin"])
        (nested / "sub/foo").write_text("deep")
        second = watch.refresh(capture_changes=True)
        self.assertEqual(second["changes"]["modified"], ["runtime/deep/another/sub/foo"])
        self.assertTrue(second["incremental"])
        self.compare_full(second)

    def test_lost_watch_falls_back_and_rearms(self):
        watch = self.live()
        self.path.unlink()
        self.folder.rmdir()
        report = watch.refresh(capture_changes=True)
        self.assertFalse(report["incremental"])
        self.assertIn(report["watchFallback"], {"watch-lost", "directory-removed"})
        self.assertEqual(set(report["changes"]["deleted"]), {"runtime/deep", "runtime/deep/data.bin"})
        (self.folder.parent / "fresh").touch()
        next_report = watch.refresh(capture_changes=True)
        self.assertTrue(next_report["incremental"])
        self.assertEqual(next_report["changes"]["created"], {"runtime/fresh": "file"})
        self.compare_full(next_report)

    def test_overflow_rescans_and_recovers(self):
        watch = self.live()
        self.path.write_text("changed")
        overflow = struct.pack("=iIII", -1, 0x4000, 0, 0)
        original = os.read
        fd = watch.stream.fd
        with patch.object(os, "read", lambda x, size: overflow if x == fd else original(x, size)):
            report = watch.refresh(capture_changes=True)
        self.assertEqual(report["watchFallback"], "queue-overflow")
        self.assertFalse(report["incremental"])
        self.assertEqual(report["changes"]["modified"], ["runtime/deep/data.bin"])
        self.compare_full(report)

    def test_incomplete_delta_keeps_checkpoint_and_invalidates_watches(self):
        watch = self.live()
        self.path.write_text("changed")
        (self.root / "other").touch()
        report = watch.refresh(max_files=1, capture_changes=True)
        self.assertFalse(report["complete"])
        self.assertEqual(report["stoppedReason"], "max-files")
        self.assertIsNone(report["changes"])
        resumed = index.build_index(self.root, resume=True)
        self.assertTrue(resumed["resumed"] and resumed["complete"])
        self.assertFalse(watch.refresh()["incremental"])

    def test_newer_generation_supersedes_the_event_baseline(self):
        watch = self.live()
        self.path.write_bytes(b"changed")
        index.build_index(self.root)
        report = watch.refresh()
        self.assertEqual(report["watchFallback"], "baseline-changed")
        self.assertFalse(report["incremental"])
        self.compare_full(report)

    def test_hardlinks_fall_back_to_complete_scan(self):
        watch = self.live()
        os.link(self.path, self.root / "alias")
        report = watch.refresh()
        self.assertEqual(report["watchFallback"], "hard-links")
        self.path.write_text("update both")
        other = watch.refresh(capture_changes=True)
        self.assertFalse(other["incremental"])
        self.assertEqual(set(other["changes"]["modified"]), {"alias", "runtime/deep/data.bin"})
        self.compare_full(other)

    def test_symlink_is_indexed_but_target_never_walked(self):
        watch = self.live()
        (self.root / "alias").symlink_to(self.folder, target_is_directory=True)
        report = watch.refresh(capture_changes=True)
        self.assertEqual(report["changes"]["created"], {"alias": "symlink"})
        self.compare_full(report)

    def test_private_observation_records_transient_write_without_index(self):
        command = [sys.executable, "-c", (
            "from pathlib import Path; p=Path('short-lived'); p.write_text('v'); p.unlink()"
        )]
        with patch.object(observe, "snapshot_detail", side_effect=AssertionError("in-memory snapshot")):
            report = observe.run_observe(self.root, command)
        self.assertTrue(report["complete"])
        self.assertFalse((self.root / ".fixmem").exists())
        self.assertFalse(report["created"] or report["deleted"])
        if report["incremental"]:
            event = report["filesystemEvents"][0]
            self.assertEqual(event["path"], "short-lived")
            self.assertIn("close-write", event["operations"])
            self.assertIn("delete", event["operations"])

    def test_no_events_backend_still_reports_correct_diff(self):
        with patch.object(events.sys, "platform", "unsupported"):
            report = observe.run_observe(self.root, [
                sys.executable, "-c", "from pathlib import Path; Path('result').touch()"
            ])
        self.assertTrue(report["complete"])
        self.assertFalse(report["incremental"])
        self.assertEqual(report["watchFallback"], "unsupported-platform")
        self.assertEqual(report["created"], ["result"])

    def test_unreadable_snapshot_suppresses_unjustified_deletions(self):
        scan = index._directory_entries

        def denied(path):
            if path == self.folder and (self.root / "trigger").exists():
                raise PermissionError("test denial")
            return scan(path)

        with patch.object(events.sys, "platform", "unsupported"), patch.object(index, "_directory_entries", denied):
            report = observe.run_observe(self.root, [
                sys.executable, "-c", "from pathlib import Path; Path('trigger').touch()"
            ])
        self.assertFalse(report["complete"])
        self.assertFalse(report["created"] or report["deleted"] or report["candidates"])
        self.assertEqual(report["after"]["errors"], ["test denial"])
        self.assertEqual(report["stoppedReason"], "unreadable")

    def test_watch_cannot_be_used_outside_context(self):
        watch = InventoryWatch(self.root)
        with self.assertRaises(ValueError):
            watch.refresh()
        with watch:
            report = watch.refresh()
        with open_inventory(report) as reader:
            self.assertEqual(reader.measure(self.path)["logical_bytes"], 3)
        with self.assertRaises(ValueError):
            watch.refresh()
