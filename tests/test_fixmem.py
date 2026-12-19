import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import audit, cachefile, memory, storage, storage_rules  # noqa: E402


class FixmemTests(unittest.TestCase):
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
            (root / "keep.txt").write_text("keep")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "mod.pyc").write_bytes(b"pyc")
            cachefile.write_cache(root, cachefile.default_entries("generic"))
            scan = storage.scan_project(root)
            self.assertTrue(scan["passed"])
            self.assertEqual(scan["entries"][0]["path"], "work/mini-pc-lab-demo")
            plan = storage.cleanup_plan(root)
            self.assertTrue(plan["dry_run"])
            paths = [item["path"] for item in plan["candidates"]]
            self.assertEqual(len(paths), len(set(paths)))
            self.assertNotIn("__pycache__/mod.pyc", paths)
            self.assertTrue((root / "work" / "mini-pc-lab-demo").exists())
            with self.assertRaises(ValueError):
                storage.apply_cleanup(root, confirmed=False)
            receipt = storage.apply_cleanup(root, confirmed=True)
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
                cachefile.write_cache(project, cachefile.default_entries("generic"))
                (project / "work" / "job-1").mkdir(parents=True)
                (project / "work" / "job-1" / "big.qcow2").write_bytes(b"x" * 2048)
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
            receipt = storage.apply_workspace_cleanup(workspace, confirmed=True)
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
            cachefile.write_cache(project, cachefile.default_entries("generic"))
            (project / "work" / "job").mkdir(parents=True)
            (project / "work" / "job" / "blob").write_text("x")
            env = {"PYTHONPATH": str(ROOT / "src")}
            dry = subprocess.run(
                [sys.executable, "-m", "fixmem", "clean", str(workspace), "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertTrue(json.loads(dry.stdout)["dry_run"])
            self.assertTrue((project / "work" / "job").exists())
            applied = subprocess.run(
                [sys.executable, "-m", "fixmem", "clean", str(workspace), "--apply", "--yes", "--json"],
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
            self.assertTrue(cachefile.validate_path(root)["passed"])
            after = audit.audit_project(root)
            self.assertTrue(after["cacheFile"]["valid"])
            self.assertEqual(after["summary"]["undeclared"], 0)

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


if __name__ == "__main__":
    unittest.main()
