import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import audit, cachefile, diagnostics, storage  # noqa: E402

SIGNATURE = "Signature: 8a477f597d28d172789f06886806bc55\n"


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def project(self, path: Path, *, cache=True):
        path.mkdir(parents=True, exist_ok=True)
        (path / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
        if cache:
            cachefile.write_cache(path, [{
                "pattern": ".pytest_cache", "kind": "directory", "disposition": "generated",
                "cleanup": "after-success", "reason": "test",
            }])
        return path

    def test_cachedir_tag_is_discovered_classified_and_explained(self):
        self.project(self.root)
        tagged = self.root / "tool" / "cache"
        tagged.mkdir(parents=True)
        (tagged / "CACHEDIR.TAG").write_text(SIGNATURE + "Owned by demo tool\n")
        self.assertTrue(audit.has_cachedir_tag(tagged))
        report = audit.audit_project(self.root)
        candidate = next(item for item in report["undeclared"] if item["path"] == "tool/cache")
        self.assertEqual(candidate["source"], "cachedir-tag")
        self.assertTrue(candidate["reviewRequired"])
        self.assertEqual(candidate["suggestedEntry"]["cleanup"], "manual")
        classification = diagnostics.classify_path(tagged)
        self.assertEqual(classification["classification"], "generated")
        self.assertEqual(classification["cleanup"], "manual")
        self.assertTrue(classification["reviewRequired"])
        explanation = diagnostics.explain_path(tagged)
        self.assertTrue(any(item["path"] == "tool/cache" for item in explanation["discovered"]))
        safe = audit.write_cache_suggestions(self.root)
        self.assertIn("tool/cache", {item["pattern"] for item in safe["skippedReview"]})
        write_all = audit.write_cache_suggestions(self.root, include_review=True)
        self.assertIn("tool/cache", {item["pattern"] for item in write_all["addedEntries"]})
        self.assertEqual(audit.audit_project(self.root)["summary"]["undeclared"], 0)

    def test_invalid_cachedir_tag_is_ignored(self):
        self.project(self.root)
        tagged = self.root / "fake"
        tagged.mkdir()
        (tagged / "CACHEDIR.TAG").write_text("not a cache directory\n")
        self.assertFalse(audit.has_cachedir_tag(tagged))
        report = audit.audit_project(self.root)
        self.assertFalse(any(item["path"] == "fake" for item in report["undeclared"]))

    def test_nested_monorepo_discovery(self):
        outer = self.project(self.root)
        nested = self.project(self.root / "packages" / "app")
        self.assertEqual(storage.discover_projects(outer), [outer])
        found = storage.discover_projects(outer, include_nested=True)
        self.assertEqual(set(found), {outer, nested})

    def test_max_depth_is_exact(self):
        leaf = self.root / "a" / "b" / "c"
        self.project(leaf)
        self.assertEqual(storage.discover_projects(self.root, max_depth=2), [])
        self.assertEqual(storage.discover_projects(self.root, max_depth=3), [leaf])

    def test_cli_marker_project_and_nested_discovery(self):
        project = self.project(self.root, cache=False)
        env = {"PYTHONPATH": str(ROOT / "src")}
        audit_result = subprocess.run(
            [sys.executable, "-m", "fixmem", "audit", str(project), "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(audit_result.returncode, 0, audit_result.stdout + audit_result.stderr)
        self.assertEqual(json.loads(audit_result.stdout)["schema"], "fixmem.cache-audit/v1")
        nested = self.project(project / "packages" / "lib")
        discovered = subprocess.run(
            [sys.executable, "-m", "fixmem", "discover", str(project), "--recursive", "--include-nested", "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(discovered.returncode, 0, discovered.stdout + discovered.stderr)
        payload = json.loads(discovered.stdout)
        self.assertTrue(payload["includeNested"])
        self.assertEqual({Path(item["root"]) for item in payload["projects"]}, {project, nested})


if __name__ == "__main__":
    unittest.main()
