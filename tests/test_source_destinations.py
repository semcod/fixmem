"""Static operations are evidence, never authority to remove unknown files."""

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, cachefile, correlation, diagnostics


class SourceDestinationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        cachefile.write_cache(self.root, [])
        self.source = self.root / "writer.py"

    def test_exact_unknown_names_and_environment_defaults_remain_advisory(self):
        self.source.write_text("""
import os
from pathlib import Path
base = Path('runtime') / 'indexes'
out = base.joinpath('custom-vectors')
out.mkdir(parents=True)
engine = Path(os.getenv('OUTPUT_DIR', '.custom-engine'))
(engine / 'generated.idx').write_text('build')
""")
        paths = {"runtime/indexes/custom-vectors": "directory", ".custom-engine/generated.idx": "file"}
        (self.root / "runtime/indexes/custom-vectors").mkdir(parents=True)
        (self.root / ".custom-engine").mkdir()
        (self.root / ".custom-engine/generated.idx").write_text("control")
        with patch.dict(os.environ, {"OUTPUT_DIR": "do-not-read-host-values"}):
            report = analysis.analyze_project(self.root)
        self.assertEqual({row["path"]: row["kind"] for row in report["findings"]}, paths)
        self.assertTrue(report["findings"][1]["evidence"]["usesEnvironmentDefault"])
        candidates = audit.audit_project(self.root, evidence_reports=[report])["undeclared"]
        self.assertEqual({row["path"] for row in candidates}, set(paths))
        for row in candidates:
            self.assertTrue(row["reviewRequired"])
            self.assertFalse(row["safeToWrite"])
            self.assertIsNone(row["suggestedEntry"])
            landing = diagnostics.explain_path(self.root / row["path"], evidence_reports=[report])
            self.assertFalse(landing["removableByClean"])
        self.assertFalse(audit.write_cache_suggestions(self.root, include_review=True)["added"])

    def test_separate_reads_removals_writes_and_ignore_payload(self):
        self.source.write_text("""
from pathlib import Path
import os, shutil
p = Path("state")
(p / "result").write_text(".pytest_cache")
open("state/written", "wb").write(b"node_modules")
open("build", "rb").read()
Path("state/input").read_bytes()
Path("state/old").unlink()
shutil.rmtree("target")
os.rmdir("state/old-dir")
shutil.copyfile("dist", "state/destination")
open("state/invalid", "ww")
Path(".pytest_cache/log").write_text("other")
""")
        report = analysis.analyze_project(self.root)
        self.assertEqual({item["path"] for item in report["readReferences"]}, {"build", "state/input"})
        self.assertTrue(all(item["evidence"]["access"] == "read" for item in report["readReferences"]))
        by_path = {row["path"]: (row["kind"], row["evidence"]["access"]) for row in report["findings"]}
        self.assertEqual(by_path, {
            "state/result": ("file", "write"), "state/written": ("file", "write"),
            "state/old": ("file", "remove"), "target": ("directory", "remove"),
            "state/old-dir": ("directory", "remove"), "state/destination": ("file", "write"),
            ".pytest_cache/log": ("file", "write"),
        })
        (self.root / "build").mkdir()
        (self.root / "target").mkdir()
        self.assertFalse(correlation.correlate(self.root, [report]).paths)

    def test_mismatch_between_actual_and_inferred_kind_is_reviewed(self):
        self.source.write_text("from pathlib import Path\nPath('.pytest_cache').write_text('payload')\n")
        (self.root / ".pytest_cache").mkdir()
        report = analysis.analyze_project(self.root)
        self.assertEqual(report["findings"][0]["kind"], "file")
        self.assertEqual(report["findings"][0]["cleanup"], "never")
        row, = audit.audit_project(self.root, evidence_reports=[report])["undeclared"]
        self.assertFalse(row["safeToWrite"])
        self.assertIn("kind-mismatch", row["evidenceConflicts"])
        self.assertFalse(row["regenerationVerified"])
        inspected = diagnostics.classify_path(self.root / ".pytest_cache", evidence_reports=[report])
        self.assertEqual(inspected["evidence"], row["evidence"])
        self.assertEqual(inspected["evidenceBlockers"], ["kind-mismatch"])
        self.assertEqual(inspected["classification"], "protected")
        self.assertEqual(row["evidence"][-1]["sourceSha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())

    def test_conflicting_manifests_are_review_only(self):
        manifest = self.root / "package.json"
        manifest.write_text('{"jest":{"cacheDirectory":"unit","coverageDirectory":"unit"}}')
        (self.root / "unit").mkdir()
        row, = audit.audit_project(self.root)["undeclared"]
        self.assertIsNone(row["suggestedEntry"])
        self.assertIn("category-mismatch", row["evidenceBlockers"])
        self.assertIn("retain-evidence", row["evidenceBlockers"])
        self.assertEqual({e["sourceSha256"] for e in row["evidence"]}, {hashlib.sha256(manifest.read_bytes()).hexdigest()})
        self.assertFalse(audit.write_cache_suggestions(self.root, include_review=True)["added"])

    def test_mode_cannot_equate_a_payload_or_unknown_expression_with_a_write(self):
        self.source.write_text("""
from pathlib import Path
import os
open("state/unknown", mode)
open(file="state/readonly")
os.open("state/input", os.O_RDONLY)
os.open("state/output", os.O_CREAT | os.O_WRONLY)
Path("runtime/data").write_bytes(b"dist")
""")
        report = analysis.analyze_project(self.root)
        self.assertEqual({row["path"] for row in report["findings"]}, {"state/output", "runtime/data"})
        self.assertEqual({row["path"] for row in report["readReferences"]}, {"state/readonly", "state/input"})
