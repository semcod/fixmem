"""Read local literal settings as evidence, without importing a project."""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, correlation, index, open_inventory
from fixmem.budget import ScanBudget


class ProjectSettingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.writer = self.root / "build_index.py"
        self.settings = self.root / "settings.py"
        self.writer.write_text(
            "from settings import INDEX_DIR as dest\n"
            "from pathlib import Path\n"
            "def produce():\n"
            "    output = Path(dest) / 'vectors'\n"
            "    output.mkdir()\n"
            "Path('never-executed').touch()\n"
        )
        self.settings.write_text(
            "from pathlib import Path\n"
            "import os\n"
            "CACHE_ROOT = Path(os.getenv('OUTPUT_ROOT', 'runtime'))\n"
            "INDEX_DIR = CACHE_ROOT / 'custom-index'\n"
            "API_TOKEN = 'not-a-destination'\n"
        )
        self.path = "runtime/custom-index/vectors"
        (self.root / self.path).mkdir(parents=True)

    def test_imported_destination_is_review_only_and_evidence_binds_both_files(self):
        with patch.dict(os.environ, OUTPUT_ROOT="not-read"):
            report = analysis.analyze_project(self.root)
        self.assertTrue(report["complete"])
        self.assertEqual(report["filesScanned"], 2)
        parsed = {row["path"]: row for row in report["findings"]}
        self.assertEqual(set(parsed), {self.path, "never-executed"})
        self.assertNotIn("settings", parsed["never-executed"]["evidence"])
        self.assertNotIn("not-a-destination", json.dumps(report))
        self.assertFalse((self.root / "never-executed").exists())
        row = parsed[self.path]
        self.assertEqual(row["cleanup"], "never")
        self.assertTrue(row["reviewRequired"])
        self.assertTrue(row["evidence"]["usesEnvironmentDefault"])
        self.assertEqual(set(row["evidence"]["settings"]), {"settings.py"})
        joined = correlation.correlate(self.root, [report], only=self.path)
        self.assertEqual(joined.paths[self.path][0]["settingsFiles"], ["settings.py"])
        discovered = audit.audit_project(self.root, analyze=True)["discovered"]
        self.assertTrue(next(item for item in discovered if item["path"] == self.path)["evidenceOnly"])
        self.assertFalse((self.root / ".cache").exists())

        for file in (self.settings, self.writer):
            original = file.read_bytes()
            file.write_bytes(original + b"\n")
            stale = correlation.correlate(self.root, [report], only=self.path)
            self.assertFalse(stale.paths)
            self.assertEqual(stale.ignored["stale-source"], 1)
            file.write_bytes(original)

    def test_explicit_path_expressions_do_not_require_a_known_constant_suffix(self):
        self.settings.write_text(
            "from pathlib import Path as P\n"
            "import os\n"
            "RUNTIME = P('runtime') / 'indexes'\n"
            "ENGINE = P(os.getenv('ENGINE_OUTPUT', '.custom-engine'))\n"
            "PRODUCTS = ENGINE.joinpath('generated')\n"
            "OPAQUE = 'unrelated-value'\n"
            "CREDENTIALS = P('private-value')\n"
            "API_TOKEN = P('another-private-value')\n"
            "UNSUPPORTED = unknown.Path('unverified')\n"
        )
        self.writer.write_text(
            "import settings as cfg\n"
            "from settings import RUNTIME\n"
            "(RUNTIME / 'custom-vectors').mkdir()\n"
            "cfg.PRODUCTS.mkdir()\n"
            "open(cfg.OPAQUE, 'wb')\n"
            "cfg.CREDENTIALS.touch()\n"
            "cfg.API_TOKEN.touch()\n"
            "cfg.UNSUPPORTED.mkdir()\n"
        )
        with patch.dict(os.environ, ENGINE_OUTPUT="not-read"):
            live = analysis.analyze_project(self.root)
            with open_inventory(index.build_index(self.root)) as inventory:
                indexed = analysis.analyze_project(self.root, inventory=inventory)
        self.assertEqual(live, indexed)
        found = {row["path"]: row for row in live["findings"]}
        self.assertEqual(set(found), {"runtime/indexes/custom-vectors", ".custom-engine/generated"})
        self.assertTrue(found[".custom-engine/generated"]["evidence"]["usesEnvironmentDefault"])
        for row in found.values():
            self.assertEqual(list(row["evidence"]["settings"]), ["settings.py"])
            self.assertEqual(row["cleanup"], "never")
            self.assertTrue(row["reviewRequired"])

    def test_relative_import_and_unrelated_settings_in_another_package(self):
        self.writer.write_text("import settings as cfg\nopen(cfg.INDEX_DIR / 'data', 'wb')\n")
        package = self.root / "pkg"
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "settings.py").write_text("INDEX_DIR = 'local'\n")
        (package / "generate.py").write_text(
            "from .settings import INDEX_DIR\n"
            "open(f'{INDEX_DIR}/values', 'wb')\n"
            "def different(INDEX_DIR):\n"
            "    open(INDEX_DIR, 'wb')\n"
        )
        report = index.build_index(self.root)
        with open_inventory(report) as inv:
            indexed = analysis.analyze_project(self.root, inventory=inv)
        self.assertEqual(indexed, analysis.analyze_project(self.root))
        self.assertEqual({row["path"]: list(row["evidence"]["settings"]) for row in indexed["findings"]},
                         {"local/values": ["pkg/settings.py"], "runtime/custom-index/data": ["settings.py"]})

    def test_no_following_links_or_loading_dynamic_modules_or_reassigned_names(self):
        self.writer.write_text(
            "from settings import INDEX_DIR, API_TOKEN\n"
            "open(INDEX_DIR, 'wb')\n"
            "open(API_TOKEN, 'wb')\n"
        )
        for source in (
            "INDEX_DIR = fetch_path()\n",
            "INDEX_DIR = 'initial'\nif condition: INDEX_DIR = 'maybe'\n",
            "INDEX_DIR = 'first'\nINDEX_DIR = 'second'\n",
            "INDEX_DIR = '../outside'\n",
            "API_TOKEN = 'secret'\n",
            "INDEX_DIR = 'unbounded'\n#" + "x" * 8192,
        ):
            with self.subTest(source=source[:30]):
                self.settings.write_text(source)
                self.assertEqual(analysis.analyze_project(self.root)["findings"], [])
        self.settings.rename(self.root / "target.txt")
        (self.root / "target.txt").write_text("INDEX_DIR = 'forbidden'\n")
        self.settings.symlink_to("target.txt")
        self.assertEqual(analysis.analyze_project(self.root)["findings"], [])

    def test_explicit_sibling_propagates_through_cwd_and_combined_settings(self):
        package = self.root / "pkg"
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "config.py").write_text("OUTPUT_DIR = 'datasets'\n")
        (package / "settings.py").write_text("INDEX_DIR = 'local'\n")
        (package / "writer.py").write_text(
            "from settings import INDEX_DIR as ambiguous\n"
            "from . import settings as cfg\n"
            "from .config import OUTPUT_DIR\n"
            "import os\n"
            "open(ambiguous, 'wb')\n"
            "os.chdir(OUTPUT_DIR)\n"
            "open(cfg.INDEX_DIR, 'wb')\n"
            "cfg.INDEX_DIR = runtime_path()\n"
            "open(cfg.INDEX_DIR, 'wb')\n"
        )
        entries = [row for row in analysis.analyze_project(self.root)["findings"]
                   if row["evidence"]["file"] == "pkg/writer.py"]
        self.assertEqual([row["path"] for row in entries], ["datasets/local"])
        self.assertEqual(set(entries[0]["evidence"]["settings"]), {"pkg/config.py", "pkg/settings.py"})

    def test_settings_never_override_file_or_memory_limits(self):
        short = analysis.analyze_project(self.root, max_files=1)
        self.assertFalse(short["complete"])
        self.assertEqual(short["filesScanned"], 1)
        self.assertEqual(short["stoppedReason"], "max-files")
        self.assertNotIn(self.path, {item["path"] for item in short["findings"]})
        for i in range(3):
            (self.root / f"worker{i}.py").write_text(
                "from settings import INDEX_DIR\nopen(INDEX_DIR, 'wb')\n#" + "x" * 400000
            )
        larger = analysis.analyze_project(self.root)
        self.assertTrue(larger["complete"])
        self.assertEqual(larger["filesScanned"], 5)
        self.assertEqual(len([x for x in larger["findings"] if x["path"] == "runtime/custom-index"]), 3)
        with patch.object(analysis, "_MAX_PENDING_NAMES", 2):
            capped = analysis.analyze_project(self.root)
        self.assertTrue(capped["truncated"])
        self.assertEqual(capped["stoppedReason"], "max-settings-sources")
        self.assertFalse(correlation.correlate(self.root, [capped]).paths)

    def test_change_during_a_deferred_read_invalidates_analysis(self):
        read = analysis.regular_header
        def read_twice(path, size):
            if path == self.writer:
                return b"open('other', 'wb')"
            return read(path, size)

        self.writer.write_text(self.writer.read_text() + "#" + "x" * 2048)
        with patch.object(analysis, "_MAX_PENDING_BYTES", 1024), \
                patch.object(analysis, "regular_header", side_effect=read_twice) as reread:
            report = analysis.analyze_project(self.root)
        reread.assert_called_once()
        self.assertFalse(report["complete"])
        self.assertEqual(report["findings"], [])
        self.assertIn("changed source", report["errors"][0])

    def test_import_of_known_cache_name_cannot_grant_cleanup(self):
        self.settings.write_text("INDEX_DIR = '.pytest_cache'\n")
        self.writer.write_text("from settings import INDEX_DIR\nPath(INDEX_DIR).mkdir()\n")
        result = analysis.analyze_project(self.root)
        self.assertEqual(result["summary"]["candidates"], 0)
        self.assertEqual(result["findings"][0]["cleanup"], "never")
        self.assertTrue(result["findings"][0]["reviewRequired"])
        self.writer.write_text("from settings import INDEX_DIR\nfrom unknown import *\nPath(INDEX_DIR).mkdir()\n")
        self.assertFalse(analysis.analyze_project(self.root)["findings"])

    def test_reports_never_trigger_unbounded_or_escaping_settings_reads(self):
        original = analysis.analyze_project(self.root)
        for settings in (None, {}, [], {"../other.py": "anything"}, {"settings.py": []},
                         {f"foo{i}.py": "a" * 64 for i in range(20)}):
            with self.subTest(settings=str(settings)[:48]):
                report = copy.deepcopy(original)
                item = next(row for row in report["findings"] if row["path"] == self.path)
                item["evidence"]["settings"] = settings
                with patch.object(correlation, "_source_digest", wraps=correlation._source_digest) as digest:
                    result = correlation.correlate(self.root, [report], only=self.path)
                self.assertFalse(result.paths)
                self.assertTrue(all(call.args[1] == self.writer.name for call in digest.call_args_list))

    @unittest.skipUnless(sys.platform == "linux", "limited parser requires Linux")
    def test_memory_limited_parser_has_the_same_provenance(self):
        self.writer.write_text(self.writer.read_text() + "#" + "x" * 80000)
        expected = analysis.analyze_project(self.root)
        snapshot = index.build_index(self.root)
        with open_inventory(snapshot, budget=ScanBudget(max_memory_mb=120)) as inv, \
                patch.object(analysis, "_limited_python", wraps=analysis._limited_python) as parser:
            actual = analysis.analyze_project(self.root, inventory=inv)
        self.assertTrue(parser.called)
        self.assertEqual(expected, actual)
        self.assertIn(self.path, {r["path"] for r in actual["findings"]})
