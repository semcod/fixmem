"""Reviewed declaration diffs and no-clobber checks using disposable projects."""

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, cli, diagnostics, fileio, index, observe, open_inventory, safety, storage


def rule(pattern):
    return {"pattern": pattern, "kind": "any", "disposition": "generated",
            "cleanup": "manual", "reason": "explicit operator review"}


class WorkspaceConflictTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.healthy = self.root / "a-healthy"
        self.problem = self.root / "z-project"
        for project in (self.healthy, self.problem):
            (project / ".pytest_cache").mkdir(parents=True)
            (project / ".pytest_cache/state").write_bytes(b"untouched")
        self.declaration = self.healthy / ".cache"
        self.contents = b'{"schema":"wellmanifest.cache/v1","entries":[]}\n'
        self.declaration.write_bytes(self.contents)
        self.storage = self.problem / ".cache"
        self.storage.mkdir()
        (self.storage / "private").write_bytes(b"operator data")
        (self.storage / "pyproject.toml").touch()
        (self.storage / ".cache").write_bytes(self.contents)
        visible = patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def invoke(self, *args, status):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(["--jsonl", *map(str, args)])
        self.assertEqual(result, status, output.getvalue()[:1000])
        self.assertIn("CACHE-DIRECTORY-CONFLICT", output.getvalue())
        self.assertNotIn(str(self.storage / "private"), output.getvalue())
        return json.loads(output.getvalue())

    def assert_preserved(self, declaration=None):
        self.assertEqual(self.declaration.read_bytes(), self.contents if declaration is None else declaration)
        self.assertEqual((self.storage / "private").read_bytes(), b"operator data")
        self.assertEqual((self.storage / ".cache").read_bytes(), self.contents)
        for project in (self.healthy, self.problem):
            self.assertEqual((project / ".pytest_cache/state").read_bytes(), b"untouched")
            self.assertFalse((project / ".fixmem").exists())

    def test_conflict_visible_in_mixed_workspace_with_and_without_manifest(self):
        for manifest in (False, True):
            if manifest:
                (self.problem / "pyproject.toml").touch()
            with self.subTest(manifest=manifest):
                for action in ("validate", "verify"):
                    report = self.invoke("cache", action, self.root, "--recursive", status=1)
                    self.assertEqual(report["projectCount"], 2)
                    self.assertFalse(report["passed"])
                    self.assertEqual(self.invoke("cache", action, self.storage, "--recursive", status=1)["file"],
                                     str(self.storage))
                for args in (("discover",), ("audit",), ("cache", "coverage")):
                    report = self.invoke(*args, self.root, "--recursive", "--include-nested", status=0)
                    self.assertEqual(report["projectCount"], 2)
                    project = report["projects"][1]
                    self.assertEqual(project["root"], str(self.problem))
                    self.assertTrue(project.get("cacheFile", project)["directoryConflict"])
                self.assertFalse(self.invoke("scan", self.root, status=1)["passed"])
                self.assertFalse(self.invoke("clean", self.root, "--dry-run", status=1)["passed"])
                self.assertFalse(self.invoke("optimize", self.root, "--target-free", "1", status=1)["complete"])
                self.assert_preserved()

    def test_known_conflict_blocks_earlier_writes(self):
        (self.problem / "pyproject.toml").touch()
        (self.healthy / "pyproject.toml").touch()
        for args in (("audit", self.root, "--write"), ("cache", "reconcile", self.root, "--apply", "--yes")):
            with self.subTest(command=args[0]):
                result = self.invoke(*args, "--recursive", "--include-nested", status=1)
                self.assertFalse(result["passed"])
                self.assert_preserved()

    def test_conflict_blocks_an_otherwise_eligible_cleanup_in_another_project(self):
        (self.problem / "pyproject.toml").touch()
        entry = {"pattern": ".pytest_cache", "kind": "directory", "disposition": "generated",
                 "cleanup": "after-success", "reason": "disposable test output"}
        declaration = json.dumps({"schema": "wellmanifest.cache/v1", "entries": [entry]}).encode()
        self.declaration.write_bytes(declaration)
        plan = storage.cleanup_workspace_plan(self.root)
        self.assertFalse(plan["passed"])
        eligible, conflicted = plan["projects"]
        self.assertTrue(eligible["passed"])
        self.assertEqual([item["path"] for item in eligible["candidates"]], [".pytest_cache"])
        self.assertFalse(conflicted["passed"])
        receipt = storage.apply_workspace_cleanup(self.root, confirmed=True, expected_plan_id=plan["planId"])
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["removed"], 0)
        self.assert_preserved(declaration)

    def test_isolated_directory_and_container_are_distinct(self):
        self.assertFalse(self.invoke("cache", "validate", self.problem, "--recursive", status=1)["passed"])
        (self.root / ".cache").mkdir()
        self.assertEqual(storage.discover_projects(self.root), [self.healthy, self.problem])
        self.assert_preserved()

    def test_explicit_init_creates_alternate_and_preserves_storage(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["cache", "init", str(self.problem), "--json"]), 0)
        alternate = self.problem / ".cache.json"
        self.assertEqual(json.loads(output.getvalue())["file"], str(alternate))
        self.assertEqual(cachefile.validate_path(self.problem)["file"], str(alternate))
        self.assertTrue(cachefile.validate_path(alternate)["passed"])
        self.assertTrue(audit.audit_project(self.problem)["cacheFile"]["valid"])
        self.assertEqual(storage.discover_projects(self.root), [self.healthy, self.problem])
        plan = storage.cleanup_plan(self.problem)
        self.assertTrue(plan["passed"])
        self.assertEqual(plan["declarationFile"], ".cache.json")
        self.assertEqual([row["path"] for row in plan["candidates"]], [".pytest_cache"])
        cachefile.add_entry(self.problem, rule("runtime"))
        self.assertTrue(any(row["pattern"] == "runtime" for row in cachefile.load_cache(self.problem)["entries"]))
        self.assert_preserved()

    def test_alternate_hardlink_alias_is_protected(self):
        cachefile.write_cache(self.problem, [rule(".pytest_cache")], allow_alternate_create=True)
        alternate = self.problem / ".cache.json"
        os.link(alternate, self.problem / ".pytest_cache/alias")
        plan = storage.cleanup_plan(self.problem, include_manual=True)
        self.assertFalse(plan["candidates"])
        self.assertEqual(plan["skipped"][0]["reason"], "protected-path")
        self.assertTrue(alternate.exists())
        for pattern in (".cache.json", ".cache.json/*"):
            self.assertTrue(cachefile.validate_document({"schema": cachefile.SCHEMA, "entries": [rule(pattern)]}))

    def test_ambiguous_alternate_never_overwritten(self):
        alternate = self.healthy / ".cache.json"
        alternate.write_bytes(self.contents)
        result = cachefile.validate_path(self.healthy)
        self.assertFalse(result["passed"])
        self.assertEqual(result["findings"][0]["code"], "CACHE-LOCATION-002")
        with self.assertRaises(cachefile.DeclarationConflict):
            cachefile.write_cache(self.healthy, [], force=True, allow_alternate_create=True)
        self.assertFalse(storage.cleanup_plan(self.healthy)["passed"])
        self.assertEqual(alternate.read_bytes(), self.contents)
        self.assert_preserved()

    @unittest.skipUnless(fileio.PINNED_READS, "requires a persistent inventory")
    def test_live_and_indexed_conflict_discovery_agree(self):
        report = index.build_index(self.root)
        self.assertTrue(report["complete"])
        with open_inventory(report) as saved:
            for inventory in (None, saved):
                result = audit.audit_workspace(self.root, inventory=inventory, recursive=True, include_nested=True)
                self.assertFalse(result["passed"])
                self.assertEqual(result["projectCount"], 2)
                self.assertTrue(result["projects"][1]["cacheFile"]["directoryConflict"])
        self.assert_preserved()


class ReconcileAcceptanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "pyproject.toml").write_text("[tool.fixture]\n")
        self.declaration = self.root / ".cache"
        self.edited = (json.dumps({"schema": cachefile.SCHEMA, "entries": [rule("operator")]}) + "\n").encode()

    def reconcile(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(["cache", "reconcile", str(self.root), *args, "--json"])
        self.assertEqual(result, status, output.getvalue())
        return json.loads(output.getvalue())

    def test_wildcard_boundaries(self):
        broad = {"*", "**", "**/*", "*/*", "runtime/*", "runtime/**", "out/?*", "tmp/**/*"}
        specific = {"runtime/indexes/*", "runtime/indexes", "runtime/*.idx", "**/__pycache__",
                    "out/[*]", "**/*.pyc", "literal[?]"}
        self.assertEqual({row["pattern"] for row in audit.dangerous_rules(
            [rule(p) for p in broad | specific])}, broad)

    def test_descendant_rule_does_not_hide_unrelated_data(self):
        folder = self.root / "runtime/indexes"
        (folder / "search").mkdir(parents=True)
        (folder / "search/docs").touch()
        (folder / "vectors").touch()
        (folder / "CACHEDIR.TAG").write_bytes(audit.CACHEDIR_TAG_SIGNATURE + b"\n")
        cachefile.write_cache(self.root, [rule("runtime/indexes/search/*")])
        report = audit.audit_project(self.root)
        candidate, = [row for row in report["undeclared"] if row["path"] == "runtime/indexes"]
        self.assertEqual(candidate["coverage"], "partial")
        self.assertFalse(candidate["safeToWrite"])
        self.assertEqual(diagnostics.explain_path(folder)["coverage"], "partial")
        self.assertEqual(diagnostics.explain_path(folder / "vectors")["coverage"], "none")
        self.assertEqual(diagnostics.explain_path(folder / "search/docs")["coverage"], "full")

    def test_symlink_tag_is_never_an_observation(self):
        data = self.root / "valid-signature"
        data.write_bytes(audit.CACHEDIR_TAG_SIGNATURE)
        folder = self.root / "other"
        folder.mkdir()
        (folder / "CACHEDIR.TAG").symlink_to(data)
        self.assertFalse(audit.has_cachedir_tag(folder))
        self.assertIsNone(observe._candidate("other/CACHEDIR.TAG", "file", self.root))
        self.assertIsNone(observe._candidate("other", "directory", self.root))

    def test_preview_hash_and_diff_are_exact_and_idempotent(self):
        cachefile.write_cache(self.root, [rule("handwritten")])
        (self.root / ".pytest_cache").mkdir()
        (self.root / "build").mkdir()
        (self.root / "unknown").write_text("protected")
        expected = hashlib.sha256(self.declaration.read_bytes()).hexdigest()
        preview = self.reconcile()
        project, = preview["projects"]
        self.assertEqual(project["baseSha256"], expected)
        self.assertEqual(project["unmatchedPatterns"], ["handwritten"])
        self.assertEqual([row["pattern"] for row in project["diff"]["added"]], [".pytest_cache"])
        result = self.reconcile("--apply", "--yes", "--expect-plan", preview["planId"])
        self.assertEqual(result["projects"][0]["written"]["diff"], project["diff"])
        self.assertEqual(cachefile.load_cache(self.root)["entries"][0], rule("handwritten"))
        self.assertEqual((self.root / "unknown").read_text(), "protected")
        self.assertEqual(self.reconcile()["projects"][0]["diff"], {"added": [], "removed": []})
        before = self.declaration.stat()
        self.assertEqual(self.reconcile("--apply", "--yes")["changedProjects"], 0)
        self.assertEqual(before, self.declaration.stat())

    def test_changed_manifest_or_flags_reject_preview(self):
        (self.root / "__pycache__").mkdir()
        preview = self.reconcile()
        for change in (["--include-review"], []):
            if not change:
                self.declaration.write_bytes(self.edited)
            with self.subTest(change=change):
                failed = self.reconcile("--apply", "--yes", "--expect-plan", preview["planId"], *change, status=1)
                self.assertIn("plan", failed["error"])
        self.assertEqual(self.declaration.read_bytes(), self.edited)

    def test_exact_overlap_keeps_manual_rules_and_lists_exclusive_matches(self):
        (self.root / "runtime").mkdir()
        for path in ("runtime/a", "runtime/b"):
            (self.root / path).touch()
        manual = [rule("runtime/*"), rule("runtime/a")]
        cachefile.write_cache(self.root, manual)
        project, = self.reconcile()["projects"]
        first, second = project["declarationChecks"]
        self.assertEqual(first["exclusiveMatches"], 1)
        self.assertEqual(first["exclusiveExamples"], ["runtime/b"])
        self.assertEqual(second["exclusiveMatches"], 0)
        self.assertEqual(project["declarationIssues"][0]["type"], "redundant")
        self.assertFalse(project["diff"]["removed"])
        self.assertEqual(cachefile.load_cache(self.root)["entries"], manual)

    def test_edit_during_locked_audit_fails_without_overwriting(self):
        cachefile.write_cache(self.root, [])
        (self.root / "__pycache__").mkdir()
        original = audit.audit_project

        def edit(*args, **kwargs):
            result = original(*args, **kwargs)
            self.declaration.write_bytes(self.edited)
            return result

        with patch.object(audit, "audit_project", side_effect=edit), self.assertRaisesRegex(ValueError, "changed"):
            audit.write_cache_suggestions(self.root)
        self.assertEqual(self.declaration.read_bytes(), self.edited)

    def test_editor_wins_while_temporary_file_is_synced(self):
        (self.root / "__pycache__").mkdir()
        sync = os.fsync

        def edit(fd):
            sync(fd)
            if not getattr(edit, "done", False):
                edit.done = True
                self.declaration.write_bytes(self.edited)

        for existing in (True, False):
            with self.subTest(existing=existing):
                if existing:
                    cachefile.write_cache(self.root, [])
                else:
                    self.declaration.unlink()
                edit.done = False
                with patch.object(os, "fsync", side_effect=edit), self.assertRaisesRegex(ValueError, "changed"):
                    audit.write_cache_suggestions(self.root)
                self.assertEqual(self.declaration.read_bytes(), self.edited)
                self.assertFalse(list(self.root.glob(".fixmem-*")))

    def test_directory_conflict_is_reported_even_without_suggestions(self):
        self.declaration.mkdir()
        data = self.declaration / "operator-data"
        data.write_text("protected")
        for args in ([], ["--apply", "--yes"]):
            result = self.reconcile(*args, status=1)
            project, = result["projects"]
            self.assertTrue(project["cacheFile"]["directoryConflict"])
            self.assertEqual(project["diff"]["added"], [])
            self.assertEqual(result["changedProjects"], 0)
            self.assertEqual(data.read_text(), "protected")
