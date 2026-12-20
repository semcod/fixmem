"""Marker-bound profile hints and the explicit hidden-directory audit boundary."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, cli, diagnostics


class TechnologyCatalogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        cachefile.write_cache(self.root, [])

    def invoke(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(["audit", str(self.root), *args, "--json"])
        self.assertEqual(result, status, output.getvalue())
        return json.loads(output.getvalue())

    def test_versioned_outputs_require_a_regular_project_marker(self):
        cases = {
            "pyproject.toml": (".hypothesis/examples", "python"),
            "package-lock.json": (".vite", "javascript"),
            "go.sum": (".gocache", "go"),
            "Cargo.lock": ("target", "rust"),
            "composer.lock": ("vendor", "php"),
            "build.gradle": (".gradle/buildOutputCleanup", "java"),
            "Dockerfile": (".buildx-cache", "docker"),
            "config.json": (".huggingface/hub", "model-tools"),
            "AGENTS.md": (".agent-cache", "agents"),
        }
        for directory, _ in cases.values():
            (self.root / directory).mkdir(parents=True)
        for marker in cases:
            (self.root / marker).symlink_to(self.top / "marker")
        (self.top / "marker").write_text("{}")
        self.assertEqual([row["path"] for row in audit.discover_cache_candidates(self.root)], ["target"])
        for marker in cases:
            (self.root / marker).unlink()
            (self.root / marker).write_text("{}")
        rows = {row["path"]: row for row in audit.audit_project(self.root)["undeclared"]}
        self.assertEqual(set(rows), {item[0] for item in cases.values()})
        for marker, (name, profile) in cases.items():
            with self.subTest(marker=marker):
                row = rows[name]
                evidence = next(item for item in row["evidence"] if item.get("profile") == profile)
                self.assertEqual(evidence["marker"], marker)
                self.assertEqual(evidence["version"], "1")
                self.assertTrue(row["reviewRequired"])
                self.assertFalse(row["safeToWrite"] or row["regenerationVerified"])
                self.assertEqual(diagnostics.classify_path(self.root / name)["evidence"], row["evidence"])
        self.assertEqual(audit.write_cache_suggestions(self.root)["added"], 0)

    def test_unknown_hidden_directories_opt_in_and_budgeted_resume(self):
        for parent in (".custom-engine", ".git", ".ssh", ".env.private", ".kube", ".azure"):
            base = self.root / parent
            (base / ".pytest_cache").mkdir(parents=True)
            (base / "index").mkdir()
            (base / "index/CACHEDIR.TAG").write_bytes(audit.CACHEDIR_TAG_SIGNATURE)
            (base / "build.py").write_text("Path('runtime/generated').mkdir()\n")
        (self.root / "runtime/generated").mkdir(parents=True)
        (self.top / ".pytest_cache").mkdir()
        (self.root / ".other").symlink_to(self.top, target_is_directory=True)
        self.assertFalse(self.invoke("--analyze")["discovered"])
        stopped = self.invoke("--include-hidden", "--analyze", "--incremental", "--max-files", "2", status=1)
        self.assertFalse(stopped["complete"])
        self.assertLessEqual(stopped["inventory"]["scanned"], 2)
        report = self.invoke("--include-hidden", "--analyze", "--resume", "--memory-budget", "256MiB")
        self.assertTrue(report["complete"])
        self.assertEqual({row["path"] for row in report["discovered"]},
                         {".custom-engine/.pytest_cache", ".custom-engine/index", "runtime/generated"})
        self.assertEqual(report["analysis"]["filesScanned"], 1)
        self.assertTrue((self.top / ".pytest_cache").is_dir())
        self.assertFalse(cachefile.load_cache(self.root)["entries"])

    def test_hidden_write_respects_the_preview_scope(self):
        (self.root / ".custom-engine/.pytest_cache").mkdir(parents=True)
        self.assertFalse(self.invoke("--write")["written"][0]["added"])
        self.assertEqual(self.invoke("--include-hidden", "--write")["written"][0]["added"], 1)
        self.assertEqual(cachefile.load_cache(self.root)["entries"][0]["pattern"], ".custom-engine/.pytest_cache")
