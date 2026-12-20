import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import repro  # noqa: E402


class ReproTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / ".pytest_cache").mkdir()
        (self.root / ".pytest_cache" / "state").write_text("old")
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "mod.pyc").write_bytes(b"old")
        (self.root / "stale").mkdir()
        (self.root / "stale" / "file").write_text("old")
        (self.root / "build.py").write_text(
            "from pathlib import Path\n"
            "Path('.pytest_cache').mkdir(exist_ok=True)\n"
            "Path('.pytest_cache/state').write_text('old')\n"
            "Path('__pycache__').mkdir(exist_ok=True)\n"
            "Path('__pycache__/mod.pyc').write_bytes(b'old')\n"
            "Path('output.txt').write_text('built')\n"
        )

    def test_successful_regeneration_in_sandbox_leaves_project_untouched(self):
        report = repro.run_repro(
            self.root, [".pytest_cache", "__pycache__"],
            [sys.executable, "build.py"],
        )
        self.assertEqual(report["schema"], "fixmem.reproduce/v1")
        self.assertTrue(report["passed"])
        self.assertTrue(report["allRegenerated"])
        self.assertEqual(report["exitCode"], 0)
        self.assertTrue(report["projectReadOnly"])
        self.assertFalse(report["sandboxKept"])
        self.assertIsNone(report["sandboxPath"])
        self.assertTrue((self.root / "output.txt").exists() is False)
        self.assertEqual((self.root / ".pytest_cache" / "state").read_text(), "old")

    def test_missing_regeneration_fails(self):
        report = repro.run_repro(
            self.root, ["stale"], [sys.executable, "-c", "pass"],
        )
        self.assertFalse(report["passed"])
        self.assertFalse(report["allRegenerated"])
        self.assertEqual(report["regenerated"], [{"path": "stale", "regenerated": False}])

    def test_command_failure_is_not_success(self):
        report = repro.run_repro(
            self.root, [".pytest_cache"],
            [sys.executable, "-c",
             "from pathlib import Path; Path('.pytest_cache').mkdir(); import sys; sys.exit(3)"],
        )
        self.assertFalse(report["passed"])
        self.assertEqual(report["exitCode"], 3)
        self.assertTrue(report["allRegenerated"])

    def test_keep_sandbox_under_fixmem_and_cleanup(self):
        report = repro.run_repro(
            self.root, [".pytest_cache"], [sys.executable, "build.py"],
            sandbox_root=self.root / ".fixmem" / "sandboxes", keep_sandbox=True,
        )
        sandbox = Path(report["sandboxPath"])
        self.addCleanup(lambda: shutil.rmtree(sandbox, ignore_errors=True))
        self.assertTrue(report["sandboxKept"])
        self.assertTrue((sandbox / ".pytest_cache" / "state").is_file())
        self.assertTrue((sandbox / "output.txt").is_file())
        self.assertFalse((self.root / "output.txt").exists())

    def test_sandbox_root_outside_project_and_unsafe_paths(self):
        with self.assertRaises(ValueError):
            repro.run_repro(self.root, ["../escape"], [sys.executable, "-c", "pass"])
        with self.assertRaises(ValueError):
            repro.run_repro(self.root, [".pytest_cache"], [sys.executable, "-c", "pass"],
                            sandbox_root=self.root / "not-fixmem")

    def test_empty_git_marker_is_ignored_by_git_index(self):
        from fixmem import safety
        (self.root / ".git").mkdir()
        self.assertFalse(safety.GitIndex().tracks(self.root / ".pytest_cache"))
        self.assertEqual(safety.git_tracked_paths(self.root), set())

    def test_cli_repro_json(self):
        env = {"PYTHONPATH": str(ROOT / "src")}
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "repro", "--json",
             "--remove", ".pytest_cache", str(self.root), "--",
             sys.executable, "build.py"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "fixmem.reproduce/v1")
        self.assertTrue(payload["passed"])
        self.assertTrue(payload["allRegenerated"])


if __name__ == "__main__":
    unittest.main()
