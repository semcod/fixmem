import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import cachefile, diagnostics, safety  # noqa: E402


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_explain_declared_and_undeclared_paths(self):
        (self.root / ".pytest_cache").mkdir()
        (self.root / ".pytest_cache" / "state").write_text("x")
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "mod.pyc").write_bytes(b"pyc")
        cachefile.write_cache(self.root, [{
            "pattern": "**/__pycache__", "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "bytecode",
        }])
        with patch.object(safety, "open_paths", return_value=(set(), 0)):
            declared = diagnostics.explain_path(self.root / "__pycache__")
        self.assertTrue(declared["declared"])
        self.assertEqual(declared["classification"]["classification"], "generated")
        self.assertTrue(declared["removableByClean"])
        undeclared = diagnostics.explain_path(self.root / ".pytest_cache")
        self.assertFalse(undeclared["declared"])
        self.assertTrue(any(item["path"] == ".pytest_cache" for item in undeclared["discovered"]))
        self.assertFalse(undeclared["removableByClean"])

    def test_explain_protects_git_tracked_and_database(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / "tracked-cache").mkdir()
        (self.root / "tracked-cache" / "keep.txt").write_text("x")
        subprocess.run(["git", "-C", str(self.root), "add", "tracked-cache/keep.txt"], check=True)
        cachefile.write_cache(self.root, [{
            "pattern": "tracked-cache", "kind": "directory", "disposition": "temporary",
            "cleanup": "manual", "reason": "test",
        }])
        report = diagnostics.explain_path(self.root / "tracked-cache")
        self.assertIn("git-tracked", report["safety"]["reasons"])
        self.assertFalse(report["removableByClean"])

    def test_classify_file_and_directory(self):
        (self.root / "disk.qcow2").write_bytes(b"QFI\xfb" + b"\0" * 600)
        image = diagnostics.classify_path(self.root / "disk.qcow2")
        self.assertEqual(image["kind"], "disk-image")
        self.assertEqual(image["classification"], "manager-review")
        (self.root / "__pycache__").mkdir()
        cache = diagnostics.classify_path(self.root / "__pycache__")
        self.assertEqual(cache["classification"], "generated")
        self.assertTrue(cache["regenerable"])

    def test_cache_coverage_reports_declared_and_undeclared(self):
        (self.root / ".pytest_cache").mkdir()
        (self.root / "__pycache__").mkdir()
        cachefile.write_cache(self.root, [{
            "pattern": "**/__pycache__", "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "bytecode",
        }])
        report = diagnostics.cache_coverage(self.root)
        project = report["projects"][0]
        self.assertEqual(project["declared"], 1)
        self.assertEqual(project["undeclared"], 1)
        self.assertEqual(project["coveragePercent"], 50.0)

    def test_verify_rejects_dangerous_semantic_rule(self):
        cachefile.write_cache(self.root, [{
            "pattern": "work/*", "kind": "directory", "disposition": "temporary",
            "cleanup": "after-success", "reason": "unsafe",
        }])
        report = diagnostics.verify_cache(self.root)
        self.assertFalse(report["passed"])
        self.assertEqual(report["findings"][-1]["code"], "CACHE-SEMANTIC-001")

    def test_cli_diagnostics_commands(self):
        (self.root / ".pytest_cache").mkdir()
        cachefile.write_cache(self.root, cachefile.default_entries("generic"))
        env = {"PYTHONPATH": str(ROOT / "src")}
        for args in (
            ["classify", str(self.root / ".pytest_cache"), "--json"],
            ["explain", str(self.root / ".pytest_cache"), "--json"],
            ["cache", "coverage", str(self.root), "--json"],
            ["cache", "verify", str(self.root), "--json"],
        ):
            result = subprocess.run([sys.executable, "-m", "fixmem", *args],
                                    capture_output=True, text=True, check=False, env=env)
            self.assertEqual(result.returncode, 0, f"{args}: {result.stdout}{result.stderr}")
            json.loads(result.stdout)


if __name__ == "__main__":
    unittest.main()
