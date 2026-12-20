import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import observe  # noqa: E402


class ObserveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "src" / "keep.py").write_text("keep")
        (self.root / "mod.txt").write_text("before")
        (self.root / "old.txt").write_text("remove")

    def test_observe_records_changes_and_classifies_known_caches(self):
        script = (
            "from pathlib import Path; "
            "Path('.pytest_cache').mkdir(); "
            "Path('.pytest_cache/state').write_text('x'); "
            "Path('__pycache__').mkdir(); "
            "Path('__pycache__/mod.pyc').write_bytes(b'pyc'); "
            "Path('src/new.py').write_text('new'); "
            "Path('mod.txt').write_text('after'); "
            "Path('old.txt').unlink()"
        )
        report = observe.run_observe(self.root, [sys.executable, "-c", script])
        self.assertEqual(report["schema"], "fixmem.observe/v1")
        self.assertEqual(report["exitCode"], 0)
        self.assertTrue(report["complete"])
        self.assertTrue(report["observerReadOnly"])
        self.assertIn(".pytest_cache", report["created"])
        self.assertIn(".pytest_cache/state", report["created"])
        self.assertIn("src/new.py", report["unknownCreated"])
        self.assertIn("mod.txt", report["modified"])
        self.assertIn("old.txt", report["deleted"])
        candidates = {item["path"]: item for item in report["candidates"]}
        self.assertEqual(set(candidates), {".pytest_cache", "__pycache__"})
        self.assertEqual(candidates[".pytest_cache"]["disposition"], "generated")
        self.assertEqual(candidates[".pytest_cache"]["cleanup"], "after-success")
        self.assertIn("__pycache__/mod.pyc", report["created"])

    def test_observe_recognizes_created_cachedir_tag(self):
        script = (
            "from pathlib import Path; "
            "p=Path('tool-cache'); p.mkdir(); "
            "(p/'CACHEDIR.TAG').write_text('Signature: 8a477f597d28d172789f06886806bc55\\n')"
        )
        report = observe.run_observe(self.root, [sys.executable, "-c", script])
        candidate = next(item for item in report["candidates"] if item["path"] == "tool-cache")
        self.assertEqual(candidate["source"], "observed-cachedir-tag")
        self.assertTrue(candidate["reviewRequired"])
        self.assertEqual(candidate["cleanup"], "manual")
        self.assertIn("tool-cache/CACHEDIR.TAG", report["created"])

    def test_observe_reports_incomplete_snapshot(self):
        report = observe.run_observe(self.root, [sys.executable, "-c", "pass"], max_files=1)
        self.assertFalse(report["complete"])
        self.assertTrue(report["truncated"])

    def test_cli_observe_and_exit_code(self):
        script = "from pathlib import Path; Path('.pytest_cache').mkdir()"
        env = {key: value for key, value in os.environ.items() if not key.startswith("FIXMEM_")}
        env["PYTHONPATH"] = str(ROOT / "src")
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "observe", "--json", str(self.root), "--",
             sys.executable, "-c", script],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["candidates"][0]["path"], ".pytest_cache")
        failed = subprocess.run(
            [sys.executable, "-m", "fixmem", "observe", "--json", str(self.root), "--",
             sys.executable, "-c", "import sys; sys.exit(3)"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(failed.returncode, 3, failed.stdout + failed.stderr)
        self.assertEqual(json.loads(failed.stdout)["exitCode"], 3)


if __name__ == "__main__":
    unittest.main()
