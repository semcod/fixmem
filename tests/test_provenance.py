import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, diagnostics, provenance


def entry(name):
    return {"pattern": name, "kind": "directory", "disposition": "generated",
            "cleanup": "manual", "reason": "test"}


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True)

    def test_static_producers_and_git(self):
        root = self.root
        (root / ".gitignore").write_text(".custom-engine/\nprivate/\n")
        (root / "pyproject.toml").write_text('[tool.ruff]\ncache-dir = ".custom-engine/index"\n')
        (root / "package.json").write_text(json.dumps({
            "jest": {"cacheDirectory": "<rootDir>/unit", "coverageDirectory": "reports"}
        }))
        (root / "Makefile").write_text("runtime/generated_vectors: input\n\ttouch DONT_RUN\n"
                                      "storage/data.bin: input\n\ttouch DONT_RUN\n"
                                      ".PHONY: private\nprivate:\n\ttouch DONT_RUN\n")
        for name in (".custom-engine/index", "unit", "reports", "runtime/generated_vectors",
                     "storage", "private", "__pycache__", "node_modules", "dist"):
            (root / name).mkdir(parents=True)
        (root / "storage/data.bin").touch()
        (root / "__pycache__/unique").touch()
        self.git("add", "-f", "__pycache__/unique")
        found = {row["path"]: row for row in audit.audit_project(root)["undeclared"]}
        self.assertNotIn("private", found)
        self.assertEqual(found[".custom-engine/index"]["gitStatus"], "ignored")
        self.assertEqual(found["unit"]["gitStatus"], "untracked")
        self.assertEqual(found["__pycache__"]["gitStatus"], "tracked")
        self.assertEqual(found["node_modules"]["category"], "dependency")
        self.assertEqual(found["dist"]["category"], "artifact")
        self.assertEqual(found["reports"]["category"], "evidence")
        self.assertEqual(found["reports"]["cleanup"], "never")
        self.assertEqual(found["runtime/generated_vectors"]["category"], "generated")
        self.assertEqual(found["storage/data.bin"]["evidence"][0]["producer"], "make")
        self.assertFalse(any(item["safeToWrite"] for item in found.values()))
        self.assertEqual(audit.write_cache_suggestions(root)["added"], 0)
        audit.write_cache_suggestions(root, include_review=True)
        self.assertNotIn("__pycache__", {e["pattern"] for e in cachefile.load_cache(root)["entries"]})
        result = diagnostics.classify_path(root / ".custom-engine/index")
        self.assertFalse(result["regenerable"])
        self.assertEqual(result["evidence"], found[".custom-engine/index"]["evidence"])
        self.assertEqual(diagnostics.classify_path(root / "__pycache__")["classification"], "protected")
        self.assertFalse((root / "DONT_RUN").exists())

    def test_ignore_untrusted_config(self):
        (self.root / "pyproject.toml").write_text('[tool.ruff]\ncache-dir = "../outside"')
        (self.root / "package.json").write_text('{"jest":false}')
        (self.root / "Makefile").symlink_to("pyproject.toml")
        self.assertEqual(provenance.producers(self.root), {})

    def test_mismatch_and_absent_patterns(self):
        (self.root / ".pytest_cache").mkdir()
        cachefile.write_cache(self.root, [dict(entry(".pytest_cache"), kind="file"), entry("absent")])
        report = audit.audit_project(self.root)
        self.assertFalse(report["semantic"]["passed"])
        self.assertEqual(report["declarationChecks"][0]["invalid"], [".pytest_cache"])
        self.assertEqual(report["declarationChecks"][1]["matches"], 0)
        self.assertFalse(report["discovered"][0]["declared"])
        explained = diagnostics.explain_path(self.root / ".pytest_cache")
        self.assertFalse(explained["declared"])
        self.assertFalse(explained["removableByClean"])
        self.assertFalse(diagnostics.verify_cache(self.root)["passed"])
        self.assertEqual(audit.write_cache_suggestions(self.root, include_review=True)["added"], 0)

    def test_concurrent_merges(self):
        names = [f"output-{i}" for i in range(24)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda name: cachefile.add_entry(self.root, entry(name)), names))
        saved = cachefile.load_cache(self.root)
        self.assertCountEqual([row["pattern"] for row in saved["entries"]], names)
