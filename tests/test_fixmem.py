import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import audit, cachefile, memory, safety, storage, storage_rules  # noqa: E402


class FixmemTests(unittest.TestCase):
    def setUp(self):
        visible = mock.patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def test_memory_snapshot_and_policy_without_kernel_writes(self):
        info = Path("/proc/meminfo")
        if not info.is_file():
            self.skipTest("Linux /proc not available")
        snapshot = memory.capture_memory_snapshot()
        self.assertGreaterEqual(snapshot["ram_total_bytes"], 0)
        policy = memory.fixswap_policy(snapshot)
        self.assertFalse(policy["apply_authorized"])
        self.assertIn(policy["target"], (1, 10, 60))

    def test_extracted_storage_rules_preserve_protection(self):
        self.assertEqual(storage_rules.file_kind(Path("disk.qcow2"), b"QFI\xfb"), "disk-image")
        decision = storage_rules.decide_file({
            "path": "home/user/.ssh/id_rsa", "kind": "other", "allocated_bytes": 100,
            "link_count": 1, "process_visibility": "complete",
        })
        self.assertEqual(decision["decision"], "protected")
        self.assertEqual(decision["rule_id"], "RECOVERY_OR_SOURCE")

    def test_cache_init_artifacts_profile_contains_required_temporary_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document = cachefile.write_cache(
                root, cachefile.default_entries("artifacts"), project="paxlet-com/artifacts"
            )
            self.assertEqual(document["schema"], "wellmanifest.cache/v1")
            patterns = {entry["pattern"] for entry in document["entries"]}
            self.assertIn("work/mini-pc-lab-*", patterns)
            self.assertIn("work/pc-remote-access-*", patterns)
            self.assertIn("runs/mini-pc-079-*/build-store", patterns)
            self.assertIn("runs/heyasa-merge-test-*/slm-store", patterns)
            self.assertIn("runs/**/qa-flat.raw", patterns)
            self.assertIn("**/__pycache__", patterns)
            self.assertIn(".pytest_cache", patterns)
            self.assertIn("cache/libguestfs", patterns)
            self.assertTrue(cachefile.validate_path(root)["passed"])

    def test_scan_and_cleanup_are_safe_and_receipted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "work" / "mini-pc-lab-demo").mkdir(parents=True)
            (root / "work" / "mini-pc-lab-demo" / "blob.qcow2").write_bytes(b"x" * 1024)
            (root / "work" / "mini-pc-lab-demo" / "qualification.json").write_text('{"passed": true}')
            (root / "keep.txt").write_text("keep")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "mod.pyc").write_bytes(b"pyc")
            entries = cachefile.default_entries("generic") + [{
                "pattern": "work/mini-pc-lab-*", "kind": "directory", "disposition": "temporary",
                "cleanup": "after-success", "reason": "test workspace",
            }]
            cachefile.write_cache(root, entries)
            scan = storage.scan_project(root)
            self.assertTrue(scan["passed"])
            self.assertIn("work/mini-pc-lab-demo", {item["path"] for item in scan["entries"]})
            plan = storage.cleanup_plan(root)
            self.assertTrue(plan["dry_run"])
            paths = [item["path"] for item in plan["candidates"]]
            self.assertEqual(len(paths), len(set(paths)))
            self.assertNotIn("__pycache__/mod.pyc", paths)
            self.assertTrue((root / "work" / "mini-pc-lab-demo").exists())
            with self.assertRaises(ValueError):
                storage.apply_cleanup(root, confirmed=False)
            receipt = storage.apply_cleanup(root, confirmed=True, expected_plan_id=plan["planId"])
            self.assertTrue(receipt["removed"])
            self.assertFalse((root / "work" / "mini-pc-lab-demo").exists())
            self.assertTrue((root / "keep.txt").exists())
            self.assertTrue((root / receipt["receipt"]).is_file())

    def test_cli_cache_init_and_validate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env = {"PYTHONPATH": str(ROOT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "cache", "init", str(root), "--artifacts", "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((root / ".cache").is_file())
            validated = subprocess.run(
                [sys.executable, "-m", "fixmem", "cache", "validate", str(root), "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(validated.returncode, 0, validated.stdout + validated.stderr)

    def test_workspace_discovery_and_cleanup_across_projects(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name in ("org/one", "org/two", "other/three"):
                project = workspace / name
                project.mkdir(parents=True)
                cachefile.write_cache(project, cachefile.default_entries("generic") + [{
                    "pattern": "work/*", "kind": "directory", "disposition": "temporary",
                    "cleanup": "after-success", "reason": "test workspace",
                }])
                (project / "work" / "job-1").mkdir(parents=True)
                (project / "work" / "job-1" / "big.qcow2").write_bytes(b"x" * 2048)
                (project / "work" / "job-1" / "result.json").write_text('{"passed": true}')
                (project / "__pycache__").mkdir()
                (project / "__pycache__" / "mod.pyc").write_bytes(b"pyc")
                (project / ".pytest_cache").mkdir()
                (project / ".pytest_cache" / "state").write_text("cache")
                (project / "keep.txt").write_text("keep")
            (workspace / ".cache").mkdir()
            (workspace / "org" / "no-cache-project").mkdir()
            (workspace / "org" / "no-cache-project" / "work").mkdir()
            (workspace / "org" / "no-cache-project" / "work" / "do-not-touch").write_text("safe")
            projects = storage.discover_projects(workspace)
            self.assertEqual(len(projects), 3)
            scan = storage.scan_workspace(workspace)
            self.assertTrue(scan["passed"])
            self.assertEqual(scan["projectCount"], 3)
            self.assertGreater(scan["totals"]["matches"], 0)
            plan = storage.cleanup_workspace_plan(workspace)
            self.assertTrue(plan["dry_run"])
            self.assertEqual(len(plan["projects"]), 3)
            self.assertTrue((workspace / "org" / "one" / "work" / "job-1").exists())
            with self.assertRaises(ValueError):
                storage.apply_workspace_cleanup(workspace, confirmed=False)
            receipt = storage.apply_workspace_cleanup(workspace, confirmed=True, expected_plan_id=plan["planId"])
            self.assertEqual(receipt["projectCount"], 3)
            self.assertGreater(receipt["removed"], 0)
            for name in ("org/one", "org/two", "other/three"):
                project = workspace / name
                self.assertFalse((project / "work" / "job-1").exists())
                self.assertFalse((project / "__pycache__").exists())
                self.assertFalse((project / ".pytest_cache").exists())
                self.assertTrue((project / "keep.txt").exists())
            self.assertTrue((workspace / "org" / "no-cache-project" / "work" / "do-not-touch").exists())

    def test_cli_workspace_clean_dry_run_and_apply(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            project = workspace / "org" / "demo"
            project.mkdir(parents=True)
            cachefile.write_cache(project, cachefile.default_entries("generic") + [{
                "pattern": "work/*", "kind": "directory", "disposition": "temporary",
                "cleanup": "after-success", "reason": "test workspace",
            }])
            (project / "work" / "job").mkdir(parents=True)
            (project / "work" / "job" / "blob").write_text("x")
            (project / "work" / "job" / "result.json").write_text('{"passed": true}')
            env = {"PYTHONPATH": str(ROOT / "src")}
            dry = subprocess.run(
                [sys.executable, "-m", "fixmem", "clean", str(workspace), "--json", "--allow-unverified-open-files"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertTrue(json.loads(dry.stdout)["dry_run"])
            self.assertTrue((project / "work" / "job").exists())
            applied = subprocess.run(
                [sys.executable, "-m", "fixmem", "clean", str(workspace), "--apply", "--yes", "--json",
                 "--allow-unverified-open-files", "--expect-plan", json.loads(dry.stdout)["planId"]],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertFalse((project / "work" / "job").exists())
            self.assertTrue(json.loads(applied.stdout)["projects"][0]["removed"])

    def test_audit_finds_undeclared_cache_and_can_write_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".pytest_cache").mkdir()
            (root / ".pytest_cache" / "state").write_text("x")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "mod.pyc").write_bytes(b"pyc")
            (root / "node_modules" / "pkg").mkdir(parents=True)
            (root / "node_modules" / "pkg" / "index.js").write_text("x")
            (root / "src").mkdir()
            (root / "src" / "keep.py").write_text("x")
            report = audit.audit_project(root)
            self.assertFalse(report["cacheFile"]["exists"])
            undeclared = {item["path"] for item in report["undeclared"]}
            self.assertIn(".pytest_cache", undeclared)
            self.assertIn("__pycache__", undeclared)
            self.assertIn("node_modules", undeclared)
            self.assertNotIn("src", undeclared)
            written = audit.write_cache_suggestions(root, project="example/project")
            self.assertGreater(written["added"], 0)
            self.assertTrue(any(item["pattern"] == "node_modules" for item in written["skippedReview"]))
            self.assertTrue(cachefile.validate_path(root)["passed"])
            after = audit.audit_project(root)
            self.assertTrue(after["cacheFile"]["valid"])
            self.assertEqual({item["path"] for item in after["undeclared"]}, {"node_modules"})
            written_review = audit.write_cache_suggestions(root, project="example/project", include_review=True)
            self.assertGreater(written_review["added"], 0)
            self.assertEqual(audit.audit_project(root)["summary"]["undeclared"], 0)

    def test_audit_respects_existing_declarations(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".pytest_cache").mkdir()
            (root / "__pycache__").mkdir()
            cachefile.write_cache(root, [{
                "pattern": "**/__pycache__", "kind": "directory", "disposition": "generated",
                "cleanup": "after-success", "reason": "bytecode",
            }])
            report = audit.audit_project(root)
            undeclared = {item["path"] for item in report["undeclared"]}
            self.assertIn(".pytest_cache", undeclared)
            self.assertNotIn("__pycache__", undeclared)

    def test_cli_audit_works_on_project_without_cache_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".pytest_cache").mkdir()
            (root / "src.egg-info").mkdir()
            env = {"PYTHONPATH": str(ROOT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "audit", str(root), "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            paths = {item["path"] for item in payload["undeclared"]}
            self.assertIn(".pytest_cache", paths)
            self.assertIn("src.egg-info", paths)
            written = subprocess.run(
                [sys.executable, "-m", "fixmem", "audit", str(root), "--write", "--project", "example/demo", "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(written.returncode, 0, written.stdout + written.stderr)
            self.assertTrue((root / ".cache").is_file())
            self.assertTrue(cachefile.validate_path(root)["passed"])

    def test_safety_blocks_git_tracked_data_and_nested_repository(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / "tracked-cache").mkdir()
            (root / "tracked-cache" / "keep.txt").write_text("important")
            subprocess.run(["git", "-C", str(root), "add", "tracked-cache/keep.txt"], check=True)
            (root / "nested").mkdir()
            subprocess.run(["git", "init", "-q"], cwd=root / "nested", check=True)
            (root / "nested" / "x").write_text("nested")
            (root / ".cache").write_text(json.dumps({
                "schema": "wellmanifest.cache/v1",
                "entries": [
                    {"pattern": "tracked-cache", "kind": "directory", "disposition": "temporary", "cleanup": "manual", "reason": "test"},
                    {"pattern": "nested", "kind": "directory", "disposition": "temporary", "cleanup": "manual", "reason": "test"},
                ],
            }) + "\n")
            plan = storage.cleanup_plan(root)
            self.assertEqual(plan["candidates"], [])
            reasons = {item["path"]: item["reason"] for item in plan["skipped"]}
            self.assertEqual(reasons["tracked-cache"], "git-tracked")
            self.assertEqual(reasons["nested"], "nested-repository")
            receipt = storage.apply_cleanup(root, confirmed=True, expected_plan_id=plan["planId"])
            self.assertEqual(receipt["removed"], [])
            self.assertTrue((root / "tracked-cache" / "keep.txt").exists())
            self.assertTrue((root / "nested" / "x").exists())

    def test_cli_rejects_dry_run_and_apply_together(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = {"PYTHONPATH": str(ROOT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "clean", temporary, "--dry-run", "--apply", "--yes"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertNotEqual(result.returncode, 0)

    def test_recursive_discovery_includes_projects_without_cache_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "org" / "with-cache").mkdir(parents=True)
            cachefile.write_cache(workspace / "org" / "with-cache", cachefile.default_entries("generic"))
            (workspace / "org" / "no-cache").mkdir(parents=True)
            (workspace / "org" / "no-cache" / "pyproject.toml").write_text("[project]\nname='demo'\n")
            (workspace / "org" / "no-cache" / ".pytest_cache").mkdir()
            discovered = storage.discover_projects(workspace, require_cache=False)
            self.assertEqual({p.name for p in discovered}, {"with-cache", "no-cache"})
            report = audit.audit_workspace(workspace, recursive=True)
            self.assertEqual(report["projectCount"], 2)
            self.assertEqual(report["summary"]["missingCacheFile"], 1)
            by_name = {Path(item["root"]).name: item for item in report["projects"]}
            self.assertFalse(by_name["no-cache"]["cacheFile"]["exists"])
            self.assertIn(".pytest_cache", {item["path"] for item in by_name["no-cache"]["undeclared"]})

    def test_audit_flags_dangerous_rules_and_semantic_validate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cachefile.write_cache(root, [{
                "pattern": "work/*", "kind": "directory", "disposition": "temporary",
                "cleanup": "after-success", "reason": "broad work rule",
            }])
            report = audit.audit_project(root)
            self.assertEqual([item["pattern"] for item in report["dangerousRules"]], ["work/*"])
            self.assertFalse(report["semantic"]["passed"])
            env = {"PYTHONPATH": str(ROOT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "cache", "validate", str(root), "--semantic", "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertTrue(any(item["code"] == "CACHE-SEMANTIC-001" for item in payload["findings"]))

    def test_cli_cache_audit_recursive_alias(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            project = workspace / "org" / "demo"
            project.mkdir(parents=True)
            (project / "pyproject.toml").write_text("[project]\nname='demo'\n")
            (project / "__pycache__").mkdir()
            env = {"PYTHONPATH": str(ROOT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "cache", "audit", str(workspace), "--recursive", "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload.get("projectCount"), 1)
            self.assertTrue(any(item["path"] == "__pycache__" for item in payload["projects"][0]["undeclared"]))

    def test_cache_write_is_readable_and_init_pattern_accepts_plain_value(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env = {"PYTHONPATH": str(ROOT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "cache", "init", str(root),
                 "--pattern", "work/mini-pc-lab-*", "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            cache = root / ".cache"
            document = json.loads(cache.read_text())
            self.assertIn("work/mini-pc-lab-*", {item["pattern"] for item in document["entries"]})
            self.assertEqual(cache.stat().st_mode & 0o777, 0o644)

    def test_git_tracked_snapshot_handles_untracked_and_tracked(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / "cache-dir").mkdir()
            (root / "cache-dir" / "tracked.txt").write_text("x")
            (root / "cache-dir" / "untracked.txt").write_text("y")
            subprocess.run(["git", "-C", str(root), "add", "cache-dir/tracked.txt"], check=True)
            snapshot = safety.git_tracked_paths(root)
            self.assertIn("cache-dir/tracked.txt", snapshot)
            self.assertNotIn("cache-dir/untracked.txt", snapshot)
            self.assertTrue(safety.git_tracked(root, "cache-dir", snapshot))
            (root / "free-dir").mkdir()
            (root / "free-dir" / "new.txt").write_text("z")
            self.assertFalse(safety.git_tracked(root, "free-dir", snapshot))


if __name__ == "__main__":
    unittest.main()
