import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class CliWorkflowTests(unittest.TestCase):
    def run_cli(self, *arguments, env=None):
        environment = {"PYTHONPATH": str(ROOT / "src")}
        if os.name == "nt":
            environment.update({key: os.environ[key] for key in ("SystemRoot", "TEMP", "TMP")
                                if key in os.environ})
        if env:
            environment.update(env)
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", *arguments],
            capture_output=True, text=True, check=False, env=environment, timeout=90,
        )
        return result

    @staticmethod
    def fleet(workspace, count, *, git=None):
        projects = []
        keep = {}
        for i in range(count):
            repo = workspace / f"group-{i % 4}" / f"repo-{i:03}"
            repo.mkdir(parents=True)
            projects.append(repo)
            if git:
                subprocess.run(["git", "init", "--quiet", "--template="], cwd=repo, env=git, check=True)
            else:
                (repo / "pyproject.toml").write_bytes(b"[tool.fixture]\n")
            (repo / ".pytest_cache").mkdir()
            (repo / ".pytest_cache/state").write_text(f"state-{i}")
            (repo / "runtime").mkdir()
            (repo / "runtime/unknown.bin").write_bytes(f"unknown-{i}".encode())
            (repo / ".env").write_text("protected")
            (repo / ".cache").write_text(json.dumps({
                "schema": "wellmanifest.cache/v1",
                "entries": [{"pattern": ".pytest_cache", "kind": "directory",
                             "disposition": "generated", "cleanup": "after-success",
                             "reason": "disposable test cache"}],
            }) + "\n", encoding="utf-8", newline="\n")
            for name in (".env", ".cache", "runtime/unknown.bin"):
                keep[repo / name] = (repo / name).read_bytes()
        return projects, keep

    @unittest.skipUnless(sys.platform in {"linux", "darwin"} and shutil.which("git")
                         and os.scandir in os.supports_fd and os.unlink in os.supports_dir_fd,
                         "requires Git, persistent indexing and descriptor-based apply")
    def test_inventory_and_approved_cleanup_of_a_git_fleet(self):
        count = 104
        phases = {}

        def run(label, *arguments, status=0):
            start = time.monotonic()
            result = self.run_cli(*map(str, arguments), "--jsonl")
            phases[label] = round(time.monotonic() - start, 6)
            self.assertEqual(result.returncode, status, result.stderr + result.stdout[:1000])
            self.assertEqual(len(result.stdout.splitlines()), 1)
            return json.loads(result.stdout)

        with tempfile.TemporaryDirectory() as temporary:
            top = Path(temporary).resolve()
            workspace = top / "fleet"
            # No global templates, hooks, user configuration, remotes or commits.
            env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            projects, keep = self.fleet(workspace, count, git=env)
            # One declared cache contains a protected file, another contains tracked data.
            protected = projects[0] / ".pytest_cache/.env"
            protected.write_bytes(b"protected nested content")
            keep[protected] = protected.read_bytes()
            subprocess.run(["git", "add", "-f", ".pytest_cache/state"], cwd=projects[1], env=env, check=True)
            for repo in projects[:2]:
                keep[repo / ".pytest_cache/state"] = (repo / ".pytest_cache/state").read_bytes()

            bench = run("bench", "bench", workspace, "--max-memory-mb", 64)
            self.assertTrue(bench["complete"] and bench["benchmarkDatabaseRemoved"])
            self.assertLessEqual(bench["peakRssBytes"], 64 << 20)
            self.assertEqual(bench["warmReused"], bench["entries"])
            common = ("audit", workspace, "--recursive", "--include-nested")
            if sys.platform == "linux":
                # Only the Linux helper can bound Git subprocess memory.
                common += ("--memory-budget", "64MiB")
            paused = run("pause", *common, "--incremental", "--max-entries", 313, status=1)
            self.assertFalse(paused["complete"])
            self.assertEqual(paused["inventory"]["scanned"], 313)
            resumed = run("resume", *common, "--resume")
            current = resumed["inventory"]
            self.assertTrue(resumed["complete"] and current["resumed"])
            self.assertEqual(current["generation"], paused["inventory"]["generation"])
            self.assertEqual(current["scanned"] + 313, bench["entries"])
            self.assertEqual(resumed["projectCount"], count)
            self.assertEqual({row["root"] for row in resumed["projects"]}, set(map(str, projects)))
            report = top / "inventory.json"
            report.write_text(json.dumps(current))
            reused = run("reuse", *common, "--inventory", report)
            self.assertEqual(reused["summary"], resumed["summary"])
            self.assertEqual(reused["projects"], resumed["projects"])
            clean = ("clean", workspace, "--allow-unverified-open-files")
            preview = run("plan", *clean, "--dry-run")
            self.assertEqual(preview["projectCount"], count)
            self.assertEqual(sum(len(row["candidates"]) for row in preview["projects"]), count - 2)
            rejected = run("reject", *clean, "--apply", "--yes", "--expect-plan", "wrong", status=1)
            self.assertEqual(rejected["removed"], 0)
            self.assertTrue(all((repo / ".pytest_cache/state").is_file() for repo in projects))
            applied = run("apply", *clean, "--apply", "--yes", "--expect-plan", preview["planId"])
            self.assertTrue(applied["passed"])
            self.assertEqual(applied["removed"], count - 2)
            self.assertEqual(applied["planId"], preview["planId"])
            self.assertTrue(all(not (repo / ".pytest_cache").exists() for repo in projects[2:]))
            self.assertTrue(all(any((repo / ".fixmem/receipts").glob("*.json")) for repo in projects))
            for path, contents in keep.items():
                self.assertEqual(path.read_bytes(), contents, str(path))
            if os.environ.get("FIXMEM_FLEET_METRICS") == "1":
                print(json.dumps({"schema": "fixmem.fleet-test/v1", "repositories": count,
                                  "phaseSeconds": phases, "protectedOrUnknownChecked": len(keep),
                                  "approvedRemovals": applied["removed"], "entries": bench["entries"],
                                  "cold": bench["cold"], "warm": bench["warm"],
                                  "paused": 313, "remaining": current["scanned"]}, sort_keys=True))

    def test_read_only_fleet_without_git_or_persistent_state(self):
        count = 104
        phases = {}

        def run(*arguments):
            start = time.monotonic()
            result = self.run_cli(*map(str, arguments), "--jsonl")
            phases[arguments[0]] = round(time.monotonic() - start, 6)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout[:1000])
            self.assertEqual(len(result.stdout.splitlines()), 1)
            return json.loads(result.stdout)

        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve() / "fleet"
            projects, keep = self.fleet(workspace, count)
            tagged = set()
            for number, repo in enumerate(projects):
                folder = repo / ".custom-engine/index"
                folder.mkdir(parents=True)
                marker = folder / "CACHEDIR.TAG"
                if number % 4:
                    marker.write_bytes(b"not a cache signature\n")
                else:
                    marker.write_bytes(b"Signature: 8a477f597d28d172789f06886806bc55\n")
                    tagged.add(str(repo))
                (folder / "dane-źródłowe").write_bytes(b"requires review")
                for path in (repo / ".pytest_cache/state", repo / "pyproject.toml", marker, folder / "dane-źródłowe"):
                    keep[path] = path.read_bytes()
            # A user cache on the grouping directory does not belong to any project.
            outside = workspace / ".cache/do-not-touch"
            outside.parent.mkdir()
            outside.write_bytes(b"preserve")
            keep[outside] = outside.read_bytes()
            flags = (workspace, "--recursive", "--include-nested")
            discovery = run("discover", *flags)
            self.assertEqual({row["root"] for row in discovery["projects"]}, set(map(str, projects)))
            audited = run("audit", *flags, "--include-hidden")
            self.assertTrue(audited["passed"])
            self.assertEqual(audited["projectCount"], count)
            self.assertEqual(audited["summary"]["undeclared"], len(tagged))
            found = set()
            for project in audited["projects"]:
                for row in project["undeclared"]:
                    self.assertEqual(row["path"], ".custom-engine/index")
                    self.assertEqual(row["source"], "cachedir-tag")
                    self.assertTrue(row["reviewRequired"])
                    self.assertFalse(row["safeToWrite"])
                    found.add(project["root"])
            self.assertEqual(found, tagged)
            preview = run("cache", "reconcile", *flags, "--include-hidden")
            self.assertEqual(len(preview["projects"]), count)
            self.assertTrue(preview["dry_run"] and preview["passed"])
            self.assertFalse(any(row["diff"]["added"] for row in preview["projects"]))
            self.assertFalse((workspace / ".fixmem").exists())
            self.assertFalse(any((repo / ".fixmem").exists() for repo in projects))
            for path, contents in keep.items():
                self.assertEqual(path.read_bytes(), contents, str(path))
            if os.environ.get("FIXMEM_FLEET_METRICS") == "1":
                print(json.dumps({"schema": "fixmem.read-only-fleet-test/v1", "projects": count,
                                  "phaseSeconds": phases, "checkedFiles": len(keep),
                                  "reviewRequired": len(found)}, sort_keys=True))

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
            }) + "\n", encoding="utf-8", newline="\n")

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
            if os.name == "nt":
                self.assertFalse(dry_payload["projects"][0]["applySupported"])
                self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
                refusal = json.loads(applied.stdout)
                self.assertEqual(refusal["status"], "cleanup-backend-unsupported")
                self.assertEqual(refusal["removed"], 0)
                for args in (("index", str(project)), ("bench", str(project)),
                             ("repro", str(project), "--remove", ".pytest_cache",
                              "--", sys.executable, "-c", "open('launched','w').close()")):
                    check = self.run_cli("--jsonl", *args)
                    self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
                    self.assertEqual(json.loads(check.stdout)["schema"], "fixmem.error/v1")
                for args in (("status", "--pressure", str(project)), ("cache", "coverage", str(project)),
                             ("audit", str(project)), ("explain", str(cache)), ("classify", str(cache)),
                             ("optimize", str(project), "--target-free", "1"), ("integrations",)):
                    check = self.run_cli("--jsonl", *args)
                    self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
                    self.assertIn("schema", json.loads(check.stdout))
                self.assertEqual((cache / "state").read_bytes(), b"state")
                self.assertEqual((job / "result.json").read_text(), '{"passed": true}')
                self.assertEqual((build / "artifact").read_text(), "keep")
                self.assertEqual((project / "src/keep.py").read_text(), "x = 1\n")
                self.assertFalse((project / "launched").exists())
                self.assertFalse((project / ".fixmem").exists())
                return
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
