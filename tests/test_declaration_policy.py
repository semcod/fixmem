import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, diagnostics, index, open_inventory, safety, storage


def rule(pattern, disposition="generated", cleanup="after-success", kind="directory"):
    return {"pattern": pattern, "kind": kind, "disposition": disposition, "cleanup": cleanup, "reason": "test"}


class DeclarationPolicyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.folder = self.root / "runtime/indexes"
        self.cache = self.folder / ".pytest_cache"
        self.cache.mkdir(parents=True)
        self.data = self.cache / "state"
        self.data.write_bytes(b"keep")

    def plan(self, **kwargs):
        return storage.cleanup_plan(self.root, process_snapshot=(set(), 0), **kwargs)

    def test_retention_beats_a_more_specific_child_rule(self):
        for disposition in ("durable", "evidence", "protected"):
            cachefile.write_cache(self.root, [rule("runtime/*", disposition, "never"),
                                              rule("**/.pytest_cache")], force=True)
            plan = self.plan(include_manual=True)
            self.assertFalse(plan["candidates"])
            self.assertIn("retained-ancestor", [item["reason"] for item in plan["skipped"]])
            report = audit.audit_project(self.root)
            self.assertEqual(report["declarationIssues"][0]["type"], "conflict")
            self.assertFalse(report["semantic"]["passed"])
            self.assertFalse(diagnostics.explain_path(self.cache)["removableByClean"])
            self.assertEqual(diagnostics.classify_path(self.cache)["classification"], "protected")
        self.assertEqual(self.data.read_bytes(), b"keep")

    def test_manual_parent_and_nested_explicit_declaration(self):
        cachefile.write_cache(self.root, [rule("runtime/indexes", cleanup="manual"),
                                          rule("**/.pytest_cache")])
        self.assertFalse(self.plan()["candidates"])
        self.assertEqual([item["path"] for item in self.plan(include_manual=True)["candidates"]],
                         ["runtime/indexes"])
        self.assertFalse(diagnostics.explain_path(self.cache)["removableByClean"])

    def test_retained_descendant_excludes_parent(self):
        cachefile.write_cache(self.root, [rule("runtime/indexes"),
                                          rule("**/state", "evidence", "never", "file")])
        self.assertFalse(self.plan(include_manual=True)["candidates"])
        report = diagnostics.explain_path(self.folder)
        self.assertIn("contains-skipped-path", report["safety"]["reasons"])
        self.assertFalse(report["removableByClean"])

    def test_report_redundant_and_unmatched_patterns(self):
        cachefile.write_cache(self.root, [rule("runtime"), rule("**/.pytest_cache"), rule("absent")])
        report = audit.audit_project(self.root)
        self.assertEqual(report["unmatchedPatterns"], ["absent"])
        self.assertEqual(report["declarationIssues"], [{
            "type": "redundant", "pattern": "**/.pytest_cache", "otherPattern": "runtime",
            "count": 1, "examples": ["runtime/indexes/.pytest_cache"],
        }])
        self.assertEqual(report["discovered"][0]["coverage"], "full")
        self.assertTrue(report["semantic"]["passed"])
        self.assertFalse(report["undeclared"])

    def test_wrong_kind_cannot_be_applied_and_root_wildcards_fail_closed(self):
        cachefile.write_cache(self.root, [rule("**/.pytest_cache", kind="file")])
        plan = self.plan()
        self.assertEqual(plan["skipped"][0]["reason"], "kind-mismatch")
        self.assertFalse(plan["candidates"])
        for pattern in ("*", "**/*", "**"):
            cachefile.write_cache(self.root, [rule(pattern, kind="any")], force=True)
            result = self.plan(include_manual=True)
            self.assertFalse(result["passed"] or result["candidates"])

    def test_directory_conflict_is_actionable_without_overwriting_storage(self):
        declaration = self.root / ".cache"
        declaration.mkdir()
        (declaration / "keep").touch()
        report = audit.audit_project(self.root)
        self.assertTrue(report["cacheFile"]["directoryConflict"])
        self.assertEqual(report["cacheFile"]["findings"][0]["code"], "CACHE-DIRECTORY-CONFLICT")
        self.assertFalse(report["undeclared"][0]["safeToWrite"])
        with self.assertRaises(cachefile.DeclarationDirectory):
            audit.write_cache_suggestions(self.root, include_review=True)
        with self.assertRaises(cachefile.DeclarationDirectory):
            cachefile.write_cache(self.root, [], force=True)
        self.assertTrue((declaration / "keep").exists())

    def test_nested_protected_state_and_special_files(self):
        cachefile.write_cache(self.root, [rule("runtime")])
        for name in (".cache", ".fixmem", ".ssh", ".env", ".worktrees"):
            item = self.cache / name
            item.touch()
            self.assertEqual(self.plan()["skipped"][0]["reason"], "protected-path")
            item.unlink()
        os.mkfifo(self.cache / "result.json")
        self.assertEqual(self.plan()["skipped"][0]["reason"], "special-file")
        self.assertEqual(safety.run_result(self.cache), "success-unverified")

    def test_no_follow_for_special_declarations_and_parent_links(self):
        os.mkfifo(self.root / ".cache")
        with patch.object(os, "open", side_effect=AssertionError("unexpected FIFO open")):
            self.assertFalse(cachefile.validate_path(self.root)["passed"])
        (self.root / ".cache").unlink()
        (self.root / "link").symlink_to(self.folder, target_is_directory=True)
        linked = self.root / "link/.pytest_cache"
        self.assertEqual(diagnostics.classify_path(linked)["reason"], "symlink-ancestor")
        self.assertFalse(diagnostics.explain_path(linked)["removableByClean"])
        cachefile.write_cache(self.root, [rule("link/*")])
        self.assertFalse(cachefile.match_entries(self.root))

    def test_duplicate_fields_and_invalid_values(self):
        path = self.root / ".cache"
        path.write_text('{"schema":"wellmanifest.cache/v1","entries":[],"entries":[]}')
        self.assertFalse(cachefile.validate_path(self.root)["passed"])
        path.write_bytes(b'{"schema":"wellmanifest.cache/v1","entries":[]}\r\n')
        self.assertFalse(cachefile.validate_path(self.root)["passed"])
        for name in ("kind", "disposition", "cleanup"):
            row = rule("out")
            row[name] = []
            self.assertTrue(cachefile.validate_document({"schema": cachefile.SCHEMA, "entries": [row]}))

    def test_idempotent_reconcile_and_indexed_globs(self):
        audit.write_cache_suggestions(self.root)
        before = (self.root / ".cache").stat()
        self.assertEqual(audit.write_cache_suggestions(self.root)["added"], 0)
        after = (self.root / ".cache").stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        cachefile.write_cache(self.root, [rule("runtime/**/.pytest_cache"), rule("**/st?te", kind="file")],
                              force=True)
        live = audit.audit_project(self.root)
        scan = index.build_index(self.root)
        with open_inventory(scan) as inventory, patch.object(os, "scandir", side_effect=AssertionError):
            cached = audit.audit_project(self.root, inventory=inventory)
        self.assertEqual(cached["declarationChecks"], live["declarationChecks"])
        self.assertEqual([rule["matches"] for rule in cached["declarationChecks"]], [1, 1])

    def test_receipt_paths_reject_linked_state_before_removing_any_file(self):
        cachefile.write_cache(self.root, [rule("runtime")])
        expected = storage.cleanup_plan(self.root, process_snapshot=(set(), 0))["planId"]
        outside = self.root / "elsewhere"
        outside.mkdir()
        state = self.root / ".fixmem"
        for link in (state, state / "receipts", state / ".gitignore"):
            link.parent.mkdir(exist_ok=True)
            link.symlink_to(outside, target_is_directory=True)
            with patch.dict(os.environ, {"FIXMEM_EMERGENCY_DIR": ""}):
                receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected,
                                                 process_snapshot=(set(), 0))
            self.assertEqual(receipt["status"], "receipt-failed")
            self.assertTrue(self.data.is_file())
            self.assertEqual(list(outside.iterdir()), [])
            link.unlink()
            if (state / ".gitignore").exists():
                (state / ".gitignore").unlink()

    def test_same_process_keeps_separate_receipts_for_each_apply(self):
        cachefile.write_cache(self.root, [])
        expected = storage.cleanup_plan(self.root, process_snapshot=(set(), 0))["planId"]
        with patch.object(storage.time, "strftime", return_value="fixed"):
            receipts = [storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected,
                                                 process_snapshot=(set(), 0))
                        for _ in range(2)]
        self.assertNotEqual(receipts[0]["receipt"], receipts[1]["receipt"])
        self.assertTrue(all(Path(r["receipt"]).exists() for r in receipts))

    def test_partial_writes_complete_or_keep_previous_document(self):
        write = os.write
        with patch.object(os, "write", lambda fd, data: write(fd, data[:7])):
            document = cachefile.write_cache(self.root, [rule("runtime")])
        self.assertEqual(cachefile.load_cache(self.root), document)
        with patch.object(os, "write", return_value=0), self.assertRaisesRegex(OSError, "short write"):
            cachefile.write_cache(self.root, [rule("dist")], force=True)
        self.assertEqual(cachefile.load_cache(self.root), document)
        self.assertEqual(list(self.root.glob(".fixmem-*")), [])

    def test_unreadable_glob_fails_before_planning(self):
        cachefile.write_cache(self.root, [rule("runtime"), rule("**/state", "evidence", "never", "file")])
        with patch.object(os, "scandir", side_effect=PermissionError("unreadable")):
            plan = self.plan()
            report = storage.scan_project(self.root)
        self.assertFalse(plan["passed"] or plan["candidates"] or report["passed"])
        self.assertIn("unreadable", plan["error"])

    def test_invalid_glob_and_nonrelative_drive_patterns(self):
        for pattern in ("foo**", "x/**x/out", "C:/important"):
            with self.assertRaises(ValueError):
                cachefile.write_cache(self.root, [rule(pattern)])

    def test_linked_parents_and_loops_are_never_measured(self):
        link = self.root / "link"
        cachefile.write_cache(self.root, [rule("link/.pytest_cache")])
        for target in (self.folder, link):
            link.symlink_to(target, target_is_directory=True)
            with patch.object(storage, "measure_path", side_effect=AssertionError):
                self.assertFalse(storage.scan_project(self.root)["passed"])
                self.assertEqual(self.plan()["skipped"][0]["reason"], "unsafe-path")
            link.unlink()

    def test_partial_fd_visibility_counted_once_per_process(self):
        process = self.root / "123"
        (process / "fd").mkdir(parents=True)
        (process / "cmdline").write_bytes(b"process")
        (process / "fd/1").touch()
        with patch.object(safety, "PROC_PATH", self.root), patch.object(os, "readlink", side_effect=PermissionError):
            self.assertEqual(safety.open_paths(), (set(), 1))
        with patch.object(safety, "PROC_PATH", self.root), patch.object(Path, "iterdir", side_effect=PermissionError):
            self.assertEqual(safety.open_paths(), (set(), 1))
