import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import fixmem  # noqa: E402
from fixmem import cli  # noqa: E402


class ApiAndJsonlTests(unittest.TestCase):
    def test_large_reports_write_incrementally_with_identical_format_and_escaping(self):
        class Output:
            def __init__(self):
                self.chunks = []

            def write(self, text):
                self.chunks.append(text)
                return len(text)

        payload = {"paths": [{"name": "a\nb\udcff", "kind": "katalog-ł", "index": i} for i in range(4096)]}
        for compact in (True, False):
            output = Output()
            options = {"separators": (",", ":")} if compact else {"indent": 2}
            expected = json.dumps(payload, sort_keys=True, **options) + "\n"
            with patch.object(cli._emit, "jsonl", compact, create=True), patch.object(sys, "stdout", output):
                cli._emit(payload, as_json=True)
            self.assertEqual("".join(output.chunks), expected)
            self.assertLess(max(map(len, output.chunks)), 128 * 1024)

    def test_public_api_is_versioned_and_exports_modules(self):
        self.assertEqual(fixmem.API_VERSION, "1")
        info = fixmem.api_info()
        self.assertEqual(info["schema"], "fixmem.api/v1")
        self.assertEqual(info["apiVersion"], "1")
        self.assertEqual(info["exports"], sorted(fixmem.__all__))
        for name in (
            "analyze_project", "build_inventory_index", "benchmark_index",
            "run_observe", "optimize_plan", "xdg_report", "apply_workspace_cleanup",
            "decide_file", "file_kind", "scan_state_retention", "api_info",
        ):
            self.assertTrue(callable(getattr(fixmem, name)), name)
        self.assertTrue(all(getattr(fixmem, name) is not None for name in fixmem.__all__))

    def test_jsonl_output_is_compact_single_line(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "file.txt"
            target.write_text("x")
            env = {"PYTHONPATH": str(ROOT / "src")}
            for argv in (
                [sys.executable, "-m", "fixmem", "--jsonl", "classify", str(target)],
                [sys.executable, "-m", "fixmem", "classify", str(target), "--jsonl"],
                [sys.executable, "-m", "fixmem", "xdg", "--jsonl"],
            ):
                result = subprocess.run(argv, capture_output=True, text=True, check=False, env=env)
                self.assertEqual(result.returncode, 0, f"{argv}: {result.stdout}{result.stderr}")
                lines = result.stdout.strip().splitlines()
                self.assertEqual(len(lines), 1, result.stdout)
                payload = json.loads(lines[0])
                self.assertIn("schema", payload)
                self.assertNotIn("\n  ", result.stdout)

    def test_jsonl_observe_preserves_command_separator(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            env = {"PYTHONPATH": str(ROOT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "observe", str(root), "--jsonl", "--",
                 sys.executable, "-c", "from pathlib import Path; Path('x').write_text('x')"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            lines = result.stdout.strip().splitlines()
            self.assertEqual(len(lines), 1, result.stdout)
            payload = json.loads(lines[0])
            self.assertEqual(payload["schema"], "fixmem.observe/v1")
            self.assertIn("x", payload["created"])


if __name__ == "__main__":
    unittest.main()
