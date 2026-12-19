import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import cachefile, memory, storage, storage_rules  # noqa: E402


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
            cachefile.write_cache(root, cachefile.default_entries("generic"))
            scan = storage.scan_project(root)
            self.assertTrue(scan["passed"])
            self.assertEqual(scan["entries"][0]["path"], "work/mini-pc-lab-demo")
            plan = storage.cleanup_plan(root)
            self.assertTrue(plan["dry_run"])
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


if __name__ == "__main__":
    unittest.main()
