import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import analysis  # noqa: E402


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "src" / "keep.py").write_text("x = 1\n")
        (self.root / "build_cache.py").write_text(
            "from pathlib import Path\n"
            "import shutil\n"
            "Path('.pytest_cache').mkdir()\n"
            "(Path('__pycache__') / 'mod.pyc').write_bytes(b'x')\n"
            "shutil.rmtree('build')\n"
            "with open('src/file.txt', 'w') as handle:\n"
            "    handle.write('x')\n"
            "def read_only():\n"
            "    return open('src/keep.py').read()\n"
        )
        (self.root / "tool.js").write_text(
            "const fs = require('fs');\n"
            "fs.mkdirSync('node_modules');\n"
            "fs.writeFileSync('.pytest_cache/state', 'x');\n"
        )

    def test_python_ast_finds_write_operations_with_evidence(self):
        report = analysis.analyze_project(self.root)
        self.assertEqual(report["schema"], "fixmem.analysis/v1")
        self.assertTrue(report["readOnly"])
        self.assertTrue(report["complete"])
        python_findings = [item for item in report["findings"] if item["evidence"]["language"] == "python"]
        names = {item["name"] for item in python_findings}
        self.assertIn(".pytest_cache", names)
        self.assertIn("__pycache__", names)
        self.assertIn("build", names)
        for item in python_findings:
            self.assertEqual(item["evidence"]["file"], "build_cache.py")
            self.assertGreaterEqual(item["evidence"]["line"], 1)
            self.assertEqual(item["source"], "static-analysis")

    def test_text_scan_finds_js_write_operations(self):
        report = analysis.analyze_project(self.root)
        js = [item for item in report["findings"] if item["evidence"]["file"] == "tool.js"]
        self.assertIn("node_modules", {item["name"] for item in js})
        self.assertIn(".pytest_cache", {item["name"] for item in js})
        self.assertTrue(all(item["evidence"]["line"] in {2, 3} for item in js))

    def test_analysis_budgets_and_cli(self):
        truncated = analysis.analyze_project(self.root, max_files=0)
        self.assertTrue(truncated["truncated"])
        self.assertEqual(truncated["stoppedReason"], "max-files")
        self.assertFalse(truncated["complete"])
        env = {"PYTHONPATH": str(ROOT / "src")}
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "analyze", str(self.root), "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "fixmem.analysis/v1")
        self.assertGreater(payload["summary"]["findings"], 0)
        self.assertGreater(payload["summary"]["candidates"], 0)


class DestinationTests(unittest.TestCase):
    def test_extract_destination_only(self):
        findings = analysis._analyze_python("write.py", """
base = Path("runtime")
out = base / "custom-index"
out.mkdir()
(out / "data.bin").write_text(".pytest_cache")
open(file="other/data.bin", mode="wb")
Path("read.txt").open("r")
Path("write.txt").open("w")
os.rename("input", "renamed")
Path("a").replace("b")
unknown.write_text("build")
open("../outside", "w")
""")
        self.assertEqual({row["path"] for row in findings}, {
            "runtime/custom-index", "runtime/custom-index/data.bin", "other/data.bin",
            "write.txt", "renamed", "b",
        })
        self.assertTrue(all(row["reviewRequired"] and row["cleanup"] == "never"
                            and row["disposition"] == "evidence" for row in findings))

    def test_unknown_text_destinations_and_payload(self):
        rows = analysis._analyze_text("x.ts", "fs.writeFileSync('custom/data', 'build')", "typescript")
        self.assertEqual([row["path"] for row in rows], ["custom/data"])
        rows = analysis._analyze_text("x.sh", "mkdir -p runtime/vectors # build", "shell")
        self.assertEqual([row["path"] for row in rows], ["runtime/vectors"])


if __name__ == "__main__":
    unittest.main()
