"""Path explanations must be consistent with a live default cleanup plan."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, diagnostics, fileio, index, mounts, open_inventory, patterns, safety, storage


def rule(pattern, kind="directory", disposition="generated", cleanup="after-success"):
    return {"pattern": pattern, "kind": kind, "disposition": disposition, "cleanup": cleanup, "reason": "test"}


class ExplainEligibilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.target = self.root / "pkg" / "__pycache__"
        self.target.mkdir(parents=True)
        self.output = self.target / "file.pyc"
        self.output.write_bytes(b"test")
        cachefile.write_cache(self.root, [rule("**/__pycache__")])

    def check(self, expected, opened=(), hidden=0):
        snapshot = (set(opened), hidden)
        with patch.object(safety, "open_paths", return_value=snapshot) as probe:
            report = diagnostics.explain_path(self.target)
        probe.assert_called_once_with()
        plan = storage.cleanup_plan(self.root, process_snapshot=snapshot)
        self.assertEqual(report["removableByClean"], bool(plan["candidates"]), (report, plan))
        self.assertEqual(report["safety"]["processVisibility"], "incomplete" if hidden else "complete")
        if expected is not None:
            self.assertFalse(report["removableByClean"])
            self.assertIn(expected, report["safety"]["reasons"])
        else:
            self.assertTrue(report["removableByClean"])
        self.assertTrue(report["declared"])

    def test_partial_visibility_and_live_open_file(self):
        self.check("open-files-unverified", hidden=2)
        self.check("open-by-process", opened=[str(self.output)])
        self.check("open-by-process", opened=[str(self.target)])
        self.check(None)

    def test_temporary_outputs_need_explicit_success(self):
        cachefile.write_cache(self.root, [rule("**/__pycache__", disposition="temporary")], force=True)
        self.check("success-unverified")
        result = self.target / "result.json"
        result.write_text('{"passed": false}')
        self.check("run-failed")
        result.write_text('{"passed": true}')
        self.check(None)

    def test_conflicting_kinds_and_a_skipped_child(self):
        cachefile.add_entry(self.root, rule("pkg/__pycache__", kind="file"))
        self.check("kind-mismatch")
        cachefile.write_cache(self.root, [rule("**/__pycache__"), rule("**/*.pyc", kind="directory")], force=True)
        self.check("contains-skipped-path")
        cachefile.write_cache(self.root, [rule("**/__pycache__"), rule("**/*.pyc", kind="file")], force=True)
        self.check(None)

    def test_mount_or_explicit_retention_never_claim_eligibility(self):
        with patch.object(mounts, "snapshot", return_value={str(self.target): 12}):
            self.check("foreign-mount")
        cachefile.write_cache(self.root, [rule("**/__pycache__", cleanup="manual")], force=True)
        self.check("manual-review")
        cachefile.write_cache(self.root, [rule("**/__pycache__"), rule("pkg", disposition="protected", cleanup="never")],
                              force=True)
        self.check("retained-declaration")

    def test_unsafe_wildcards_reject_even_an_otherwise_valid_target(self):
        for pattern in ("*", "**/*", "*/*", "?*", "**/*?", "*?*", "**/**", "*/**/?*"):
            with self.subTest(pattern=pattern):
                cachefile.write_cache(self.root, [rule("**/__pycache__"), rule(pattern)], force=True)
                self.assertTrue(audit.dangerous_rules([rule(pattern)]))
                self.check("unsafe-root-wildcard")
        for pattern in ("**/__pycache__", "**/*.pyc", "[*]", "out/*", "**/a?"):
            self.assertFalse(patterns.unrestricted(pattern))

    def test_no_project_wide_match_list_or_sibling_scan_to_explain_a_tool_cache(self):
        sibling = self.root / "sibling"
        (sibling / "__pycache__").mkdir(parents=True)
        cachefile.add_entry(self.root, rule("**/*.pyc", "file"))
        original = fileio.directory_entries

        def focused_only(path):
            if path != self.target:
                raise AssertionError(f"unrelated listing {path}")
            yield from original(path)

        with open_inventory(index.build_index(self.root)) as snapshot:
            for listing in (None, snapshot):
                with self.subTest(indexed=bool(listing)), \
                        patch.object(cachefile, "match_entries", side_effect=AssertionError), \
                        patch.object(fileio, "directory_entries", focused_only), \
                        patch.object(safety, "open_paths", return_value=(set(), 0)):
                    report = diagnostics.explain_path(self.target, inventory=listing)
                    self.assertTrue(report["removableByClean"])
                    self.assertEqual(report["coverage"], "full")
                    self.assertEqual(len(report["discovered"]), 1)
                    self.assertEqual(report["usage"]["logical_bytes"], 4)
                    self.assertEqual(report["matchingEntries"], [rule("**/__pycache__")])

    def test_scoped_matching_is_a_subset_of_actual_matches(self):
        (self.root / "pkg" / "other").touch()
        (self.root / "elsewhere").mkdir()
        (self.root / "elsewhere" / "test.pyc").touch()
        (self.root / "alias").symlink_to(self.target, target_is_directory=True)
        names = ["pkg", "pkg/*", "pkg/**", "**/*.pyc", "elsewhere", "pkg/__pycache__/file.pyc", "**/*", "alias"]
        complete = list(patterns.grouped(self.root, names))
        for focus in ["pkg", "pkg/__pycache__", "pkg/__pycache__/file.pyc", "alias", "alias/file.pyc", "missing"]:
            expected = [row for row in complete if patterns.related(row[0], focus)]
            self.assertEqual(list(patterns.grouped(self.root, names, focus=focus)), expected)
        for focus in ("../escape", os.path.abspath(self.root)):
            with self.assertRaises(ValueError):
                list(patterns.grouped(self.root, names, focus=focus))
            with self.assertRaises(ValueError):
                audit.discover_cache_candidates(self.root, focus=focus)

    def test_unreadable_discovery_does_not_authorize_removal(self):
        with patch.object(audit, "discover_cache_candidates", side_effect=PermissionError("read failed")), \
                patch.object(safety, "open_paths", return_value=(set(), 0)):
            report = diagnostics.explain_path(self.target)
        self.assertFalse(report["removableByClean"])
        self.assertIn("discovery-incomplete", report["safety"]["reasons"])
