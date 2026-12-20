import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, cachefile, cli, correlation, diagnostics, index, observe, open_inventory, repro


class CorrelationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        (self.root / "pyproject.toml").write_text("")
        self.relative = "runtime/custom-index"
        self.output = self.root / self.relative
        self.source = self.root / "producer.py"
        self.source.write_text(
            "from pathlib import Path\n"
            "import os\n"
            "base = Path(os.getenv('FIXMEM_EXAMPLE_OUTPUT', 'runtime'))\n"
            "name: str = 'custom'\n"
            "out = base / f'{name}-index'\n"
            "out.mkdir(parents=True, exist_ok=True)\n"
            "(out / 'state').write_bytes(b'current')\n"
        )
        self.command = [sys.executable, self.source.name, "example-private-argument"]

    def invoke(self, *args, status=0):
        stream = io.StringIO()
        with redirect_stdout(stream):
            code = cli.main(list(map(str, (*args, "--json"))))
        self.assertEqual(code, status, stream.getvalue())
        return stream.getvalue() if status else json.loads(stream.getvalue())

    def reports(self):
        source = analysis.analyze_project(self.root)
        with patch.dict(os.environ, FIXMEM_EXAMPLE_OUTPUT="runtime"):
            changes = observe.run_observe(self.root, self.command)
        self.assertEqual(changes["exitCode"], 0)
        self.assertTrue(changes["complete"])
        verified = repro.run_repro(self.root, [self.relative], self.command)
        self.assertTrue(verified["passed"], verified)
        return source, changes, verified

    def test_end_to_end_and_stale_output(self):
        reports = self.reports()
        args = []
        for i, report in enumerate(reports):
            path = self.top / f"{i}.json"
            path.write_text(json.dumps(report))
            args.extend(["--evidence", path])
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected command")), \
                patch("fixmem.provenance.git_states", return_value={}):
            report = self.invoke("audit", self.root, *args)
            classified = self.invoke("classify", self.output, *args)["results"][0]
        record = next(item for item in report["discovered"] if item["path"] == self.relative)
        self.assertEqual([item["source"] for item in record["evidence"]], ["static-analysis", "observe", "repro"])
        self.assertTrue(record["evidence"][0]["usesEnvironmentDefault"])
        self.assertEqual(record["evidence"][0]["line"], 6)
        self.assertTrue(record["evidenceOnly"])
        self.assertTrue(record["regenerationVerified"])
        self.assertEqual(record["category"], "generated")
        self.assertFalse(record["safeToWrite"])
        self.assertIsNone(record["suggestedEntry"])
        self.assertEqual(record["cleanup"], "never")
        self.assertEqual(record["evidence"], classified["evidence"])
        self.assertTrue(classified["regenerable"])
        self.assertFalse(classified["automatic_delete"])
        self.assertNotIn("example-private-argument", json.dumps(report))
        explained = self.invoke("explain", self.output, *args)
        self.assertTrue(explained["classification"]["regenerationVerified"])
        self.assertFalse(explained["removableByClean"])
        self.assertIn("report-only", self.invoke("audit", self.root, *args, "--write", "--include-review", status=1))
        self.assertFalse((self.root / ".cache").exists())
        (self.output / "state").write_bytes(b"changed")
        stale = self.invoke("classify", self.output, *args)["results"][0]
        self.assertFalse(stale["regenerationVerified"])
        self.assertFalse(stale["regenerable"])
        self.assertEqual(stale["evidenceSummary"]["ignored"]["stale-reproduction"], 1)

    def test_static_only_does_not_promote_unknown_data(self):
        self.output.mkdir(parents=True)
        with patch.dict(os.environ, FIXMEM_EXAMPLE_OUTPUT="should-not-be-read"):
            report = self.invoke("audit", self.root, "--analyze")
        row = report["undeclared"][0]
        self.assertEqual(row["path"], self.relative)
        self.assertEqual(row["category"], "unknown")
        self.assertEqual(row["cleanup"], "never")
        self.assertFalse(row["regenerationVerified"])
        self.assertFalse(row["safeToWrite"])
        self.assertTrue(row["reviewRequired"])
        self.assertEqual(audit.write_cache_suggestions(self.root, include_review=True)["added"], 0)
        self.assertEqual(cachefile.load_cache(self.root)["entries"], [])

    def test_stale_source_failed_observation_and_nonisolated_report(self):
        source, changes, verified = self.reports()
        self.source.write_text("pass\n")
        for invalid in (
            source, dict(changes, timedOut=True), dict(changes, exitCode=False),
            dict(changes, complete=False), dict(changes, truncated=True),
            dict(changes, error="permission denied"), dict(changes, outputIdentities={}),
            dict(verified, isolation=None), dict(verified, root=str(self.top)),
            dict(verified, contentVerified=False), dict(verified, exitCode=False),
        ):
            with self.subTest(schema=invalid["schema"]):
                result = correlation.correlate(self.root, [invalid])
                self.assertFalse(result.paths)
                self.assertTrue(result.ignored)
        (self.output / "state").write_text("different")
        stale = correlation.correlate(self.root, [changes], only=self.relative + "/state")
        self.assertFalse(stale.paths)

    def test_never_follow_or_trust_arbitrary_paths(self):
        self.output.mkdir(parents=True)
        (self.root / "link").symlink_to(self.output.parent, target_is_directory=True)
        (self.root / ".env.secret").touch()
        os.mkfifo(self.root / "fifo")
        report = analysis.analyze_project(self.root)
        for relative in ("../project/runtime", str(self.output), "link/custom-index",
                         ".env.secret", "fifo", "", ".", "\x00", [], {}):
            changed = copy.deepcopy(report)
            item = changed["findings"][0]
            changed["findings"] = [item]
            item["path"] = item["evidence"]["literal"] = relative
            result = correlation.correlate(self.root, [changed])
            self.assertFalse(result.paths)
        self.assertFalse(correlation.correlate(self.root, [dict(report, complete=False)]).paths)

    def test_retention_and_git_beat_content_verification(self):
        reports = self.reports()
        with patch("fixmem.provenance.git_states", return_value={self.output: "tracked"}):
            result = diagnostics.classify_path(self.output, evidence_reports=reports)
            self.assertEqual(result["classification"], "protected")
            self.assertFalse(result["regenerable"])
        cachefile.write_cache(self.root, [{"pattern": "runtime", "kind": "directory",
                                           "disposition": "durable", "cleanup": "never", "reason": "retain"}])
        result = diagnostics.classify_path(self.output, evidence_reports=reports)
        self.assertEqual(result["reason"], "retained-declaration")
        self.assertFalse(result["regenerationVerified"])

    def test_indexed_analysis_and_workspace_keep_project_boundaries(self):
        self.output.mkdir(parents=True)
        (self.top / "package.json").write_text("{}")
        other = self.top / "second"
        (other / self.relative).mkdir(parents=True)
        (other / "pyproject.toml").touch()
        report = analysis.analyze_project(self.root)
        scan = index.build_index(self.top)
        with open_inventory(scan) as inventory, patch.object(os, "walk", side_effect=AssertionError):
            indexed = analysis.analyze_project(self.root, inventory=inventory)
            project = audit.audit_project(self.root, inventory=inventory, analyze=True)
            workspace = audit.audit_workspace(self.top, recursive=True, include_nested=True,
                                               inventory=inventory, evidence_reports=[report])
        self.assertEqual(report, indexed)
        self.assertEqual(project["discovered"][0]["path"], self.relative)
        found = {item["root"] for item in workspace["projects"] if item["discovered"]}
        self.assertEqual(found, {str(self.root)})
        self.assertEqual(diagnostics.find_project_root(self.output), self.root)

    def test_deletion_is_not_a_producer_and_workspace_globs_are_scoped(self):
        self.source.write_text("import shutil\nshutil.rmtree('old')\nshutil.copyfile('in', 'pkg/work/result')\n")
        (self.root / "old").mkdir()
        (self.root / "pkg/work").mkdir(parents=True)
        (self.root / "pkg/work/result").touch()
        normal = audit.audit_project(self.root)
        self.assertEqual(normal["discovered"][0]["suggestedPattern"], "pkg/work/*")
        report = self.invoke("cache", "suggest", self.root, "--analyze")
        self.assertEqual([r["path"] for r in report["discovered"]], ["pkg/work/result"])
        self.assertEqual(report["discovered"][0]["evidence"][0]["operation"], "copyfile")

    def test_report_input_validation_and_limits(self):
        path = self.top / "bad.json"
        for raw in ('{"schema": "fixmem.observe/v1", "schema": "fixmem.observe/v1"}',
                    '{"schema": "unrecognized"}', '[]', 'x' * (1024 * 1024 + 1)):
            path.write_text(raw)
            with self.assertRaises(ValueError):
                correlation.read_reports([path])
        with self.assertRaisesRegex(ValueError, "at most"):
            correlation.read_reports([path] * (correlation.MAX_REPORTS + 1))
        skipped = analysis.analyze_project(self.root, max_findings=1)
        self.assertEqual(skipped["stoppedReason"], "max-findings")
        self.assertFalse(skipped["complete"])

    def test_cli_json_pipeline_survives_noisy_command(self):
        self.source.write_text(self.source.read_text() + "print('producer output')\n")
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
               "FIXMEM_EXAMPLE_OUTPUT": "runtime"}
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "observe", "--json", str(self.root), "--", *self.command],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("producer output", result.stderr)
        self.assertTrue(json.loads(result.stdout)["complete"])
        sample = self.top / "observed.json"
        sample.write_text(result.stdout)
        found = self.invoke("audit", self.root, "--evidence", sample, "--analyze", "--incremental")
        self.assertTrue(found["complete"])
        self.assertTrue(found["analysis"]["complete"])
        match = next(row for row in found["discovered"] if row["path"] == self.relative)
        self.assertEqual([e["source"] for e in match["evidence"]], ["static-analysis", "observe"])

    def test_verification_bounds_also_apply_to_removed_inputs(self):
        from fixmem.regeneration import fingerprint
        self.output.mkdir(parents=True)
        for i in range(10):
            (self.output / str(i)).write_bytes(b"content")
        with self.assertRaisesRegex(ValueError, "entry limit"):
            fingerprint(self.output, max_entries=3)
        with self.assertRaisesRegex(ValueError, "byte limit"):
            fingerprint(self.output, max_bytes=8)
        for paths in ([self.relative, self.relative], ["runtime", self.relative]):
            with self.assertRaisesRegex(ValueError, "overlapping"):
                repro.run_repro(self.root, paths, self.command)
