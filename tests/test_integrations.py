import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import integrations  # noqa: E402


class IntegrationReportTests(unittest.TestCase):
    def test_report_marks_tools_and_capabilities(self):
        def which(name):
            return f"/usr/bin/{name}" if name in {"fixos", "hostguard"} else None

        with mock.patch.object(integrations.shutil, "which", side_effect=which):
            report = integrations.report()
        self.assertEqual(report["schema"], "fixmem.integrations/v1")
        self.assertTrue(report["readOnly"])
        tools = {item["name"]: item for item in report["tools"]}
        self.assertEqual(set(tools), {"fixos", "fixswap", "hostguard", "wellman"})
        self.assertTrue(tools["fixos"]["available"])
        self.assertFalse(tools["fixswap"]["available"])
        self.assertEqual(report["capabilities"]["cacheSchema"], "wellmanifest.cache/v1")
        self.assertFalse(report["capabilities"]["llmRequired"])
        self.assertFalse(report["capabilities"]["networkRequired"])
        self.assertTrue(report["capabilities"]["jsonl"])

    def test_cli_integrations_with_fake_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            bin_dir = Path(temporary) / "bin"
            bin_dir.mkdir()
            for name in ("fixos", "hostguard"):
                tool = bin_dir / name
                tool.write_text("#!/bin/sh\nexit 0\n")
                tool.chmod(0o755)
            env = {"PYTHONPATH": str(ROOT / "src"), "PATH": str(bin_dir)}
            result = subprocess.run(
                [sys.executable, "-m", "fixmem", "integrations", "--json"],
                capture_output=True, text=True, check=False, env=env,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        tools = {item["name"]: item for item in payload["tools"]}
        self.assertTrue(tools["fixos"]["available"])
        self.assertFalse(tools["fixswap"]["available"])


if __name__ == "__main__":
    unittest.main()
