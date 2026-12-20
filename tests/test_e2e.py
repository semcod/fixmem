import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class CliWorkflowTests(unittest.TestCase):
    def run_cli(self, *arguments, env=None):
        environment = {"PYTHONPATH": str(ROOT / "src")}
        if env:
            environment.update(env)
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", *arguments],
            capture_output=True, text=True, check=False, env=environment,
        )
        return result

    def test_full_workflow_from_cache_to_observe_and_index(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            project = workspace / "demo"
            (project / "src").mkdir(parents=True)
            (project / "src" / "keep.py").write_text("x = 1\n")
            job = project / "work" / "job"
            job.mkdir(parents=True)
            (job / "result.json").write_text('{"passed": true}')
            cache = project / ".pytest_cache"
            cache.mkdir()
            (cache / "state").write_text("state")
            build = project / "build"
            build.mkdir()
            (build / "artifact").write_text("keep")
            (project / "writer.py").write_text(
                "from pathlib import Path\nPath('build').mkdir()\n"
            )
            (project / ".cache").write_text(json.dumps({
                "schema": "wellmanifest.cache/v1",
                "entries": [
                    {"pattern": ".pytest_cache", "kind": "directory", "disposition": "generated",
                     "cleanup": "after-success", "reason": "pytest cache"},
                    {"pattern": "work/job", "kind": "directory", "disposition": "temporary",
                     "cleanup": "after-success", "reason": "job workspace"},
                    {"pattern": "build", "kind": "directory", "disposition": "generated",
                     "cleanup": "manual", "reason": "build output"},
                ],
            }) + "\n")

            validated = self.run_cli("cache", "validate", str(project), "--json")
            self.assertEqual(validated.returncode, 0, validated.stdout + validated.stderr)
            self.assertTrue(json.loads(validated.stdout)["passed"])

            scan = self.run_cli("scan", str(workspace), "--json")
            self.assertEqual(scan.returncode, 0, scan.stdout + scan.stderr)
            self.assertEqual(json.loads(scan.stdout)["projectCount"], 1)

            dry = self.run_cli("clean", str(workspace), "--dry-run",
                               "--allow-unverified-open-files", "--json")
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            dry_payload = json.loads(dry.stdout)
            self.assertTrue((project / "work" / "job").exists())
            self.assertEqual(dry_payload["projects"][0]["projectRoot"], str(project))

            applied = self.run_cli("clean", str(workspace), "--apply", "--yes",
                                   "--expect-plan", dry_payload["planId"],
                                   "--allow-unverified-open-files", "--json")
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            applied_payload = json.loads(applied.stdout)
            self.assertTrue(applied_payload["passed"])
            self.assertEqual(applied_payload["removed"], 2)
            self.assertFalse(cache.exists())
            self.assertFalse(job.exists())
            self.assertTrue((project / "build" / "artifact").exists())
            self.assertTrue((project / "src" / "keep.py").exists())
            self.assertTrue((project / ".fixmem" / "receipts").is_dir())

            first_index = self.run_cli("index", str(project), "--json")
            self.assertEqual(first_index.returncode, 0, first_index.stdout + first_index.stderr)
            self.assertTrue(json.loads(first_index.stdout)["complete"])
            second_index = self.run_cli("index", str(project), "--json")
            self.assertGreater(json.loads(second_index.stdout)["reused"], 0)

            observed = self.run_cli(
                "observe", "--json", str(project), "--",
                sys.executable, "-c",
                "from pathlib import Path; Path('.pytest_cache').mkdir(); "
                "Path('.pytest_cache/state').write_text('x')",
            )
            self.assertEqual(observed.returncode, 0, observed.stdout + observed.stderr)
            observed_payload = json.loads(observed.stdout)
            self.assertEqual(observed_payload["candidates"][0]["path"], ".pytest_cache")

            analysis = self.run_cli("analyze", str(project), "--json")
            self.assertEqual(analysis.returncode, 0, analysis.stdout + analysis.stderr)
            self.assertIn("build", {item["name"] for item in json.loads(analysis.stdout)["findings"]})

            optimized = self.run_cli("optimize", str(project), "--target-free", "1B",
                                     "--allow-unverified-open-files", "--json")
            self.assertEqual(optimized.returncode, 0, optimized.stdout + optimized.stderr)
            self.assertTrue(json.loads(optimized.stdout)["dryRun"])

            xdg = self.run_cli("xdg", "--json")
            self.assertEqual(xdg.returncode, 0, xdg.stdout + xdg.stderr)
            self.assertEqual(json.loads(xdg.stdout)["schema"], "fixmem.xdg/v1")

            summary = self.run_cli("--jsonl", "integrations")
            self.assertEqual(summary.returncode, 0, summary.stdout + summary.stderr)
            self.assertEqual(len(summary.stdout.strip().splitlines()), 1)
            self.assertEqual(json.loads(summary.stdout)["schema"], "fixmem.integrations/v1")


if __name__ == "__main__":
    unittest.main()
