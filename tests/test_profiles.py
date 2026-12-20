import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, cachefile, cli, diagnostics, index, observe, open_inventory, profiles


class ProfileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        (self.root / "pyproject.toml").write_text("")
        self.path = self.top / "profile.json"
        self.rules = [
            {"pattern": ".custom-engine/index", "kind": "directory", "category": "cache", "producer": "engine"},
            {"pattern": "runtime/*/vectors", "kind": "directory", "category": "generated", "producer": "vectors"},
            {"pattern": "**/data.bin", "kind": "file", "category": "artifact", "producer": "writer"},
            {"pattern": "work/results", "kind": "directory", "category": "evidence", "producer": "tester"},
        ]
        self.profile = {"schema": profiles.CUSTOM_SCHEMA, "name": "local-tools", "version": "1.1",
                        "outputs": self.rules}
        self.path.write_text(json.dumps(self.profile))

    def invoke(self, *args, status=0):
        stream = io.StringIO()
        with redirect_stdout(stream):
            code = cli.main(list(map(str, (*args, "--profile-file", self.path, "--json"))))
        self.assertEqual(code, status, stream.getvalue())
        return stream.getvalue() if status else json.loads(stream.getvalue())

    def test_explicit_profiles_are_read_only_and_shared(self):
        for relative in (".custom-engine/index", "runtime/one/vectors", "storage", "work/results"):
            (self.root / relative).mkdir(parents=True)
        (self.root / "storage/data.bin").write_bytes(b"unknown")
        items = {item["path"]: item for item in self.invoke("audit", self.root)["discovered"]}
        self.assertEqual(set(items), {
            ".custom-engine/index", "runtime/one/vectors", "storage/data.bin", "work/results",
        })
        for row in items.values():
            self.assertEqual(row["cleanup"], "never")
            self.assertTrue(row["evidenceOnly"])
            self.assertTrue(row["reviewRequired"])
            self.assertIsNone(row["suggestedEntry"])
            self.assertFalse(row["safeToWrite"] or row["regenerationVerified"])
            hint = row["evidence"][0]
            self.assertEqual((hint["profile"], hint["version"]), ("local-tools", "1.1"))
            self.assertEqual(hint["source"], "technology-profile")
            classified = self.invoke("classify", self.root / row["path"])["results"][0]
            self.assertEqual(classified["evidence"], row["evidence"])
            self.assertFalse(classified["regenerable"])
            self.assertEqual(classified["cleanup"], "never")
        explained = self.invoke("explain", self.root / "work/results")
        self.assertEqual(explained["classification"]["classification"], "protected")
        self.assertFalse(explained["removableByClean"])
        self.assertIn("report-only", self.invoke("audit", self.root, "--write", "--include-review", status=1))
        self.assertFalse((self.root / ".cache").exists())

    def test_indexed_profiles_use_the_same_rules_and_hidden_policy(self):
        for relative in (".custom-engine/index", "runtime/one/vectors"):
            (self.root / relative).mkdir(parents=True)
        (self.root / "runtime/two").mkdir()
        (self.root / "runtime/two/vectors").touch()  # Wrong kind for the supplied profile.
        rules = profiles.parse_profile(self.profile)
        with open_inventory(index.build_index(self.root)) as inventory, \
                patch.object(os, "walk", side_effect=AssertionError):
            records = audit.discover_cache_candidates(self.root, profile_rules=rules, inventory=inventory)
        self.assertEqual({row["path"] for row in records}, {".custom-engine/index", "runtime/one/vectors"})
        visible = self.invoke("audit", self.root, "--exclude-hidden")
        self.assertEqual([row["path"] for row in visible["discovered"]], ["runtime/one/vectors"])

    def test_profiles_cannot_supply_a_cleanup_policy_or_command(self):
        for invalid in (
            dict(self.rules[0], command="bad"), dict(self.rules[0], cleanup="after-success"),
            dict(self.rules[0], category="unrecognized"), dict(self.rules[0], version=[]),
            dict(self.rules[0], producer="; invalid"), dict(self.rules[0], kind=[]),
            *(dict(self.rules[0], pattern=pattern) for pattern in (
                "/*", "**/*", ".ssh/private", "work/../data", "c:/data", "x/**x", ".env.dev", "data\\file",
            )),
        ):
            with self.subTest(rule=invalid), self.assertRaises(ValueError):
                profiles.parse_profile(dict(self.profile, outputs=[invalid]))
        for changes in ({"schema": "unknown"}, {"outputs": []}, {"extra": "invalid"}, {"name": []},
                        {"outputs": [self.rules[0]] * (profiles.MAX_RULES + 1)}):
            with self.assertRaises(ValueError):
                profiles.parse_profile(dict(self.profile, **changes))

    def test_no_sensitive_paths_links_or_special_files(self):
        for name in (".ssh", ".aws", ".env.dev", "credentials", "backups"):
            (self.root / name / "__pycache__").mkdir(parents=True)
            (self.root / name / "data.bin").touch()
        (self.root / "data.bin").symlink_to(self.path)
        (self.root / "other").mkdir()
        os.mkfifo(self.root / "other/data.bin")
        self.assertEqual(self.invoke("audit", self.root)["discovered"], [])
        self.assertEqual(self.invoke("classify", self.root / ".aws/data.bin")["results"][0]["classification"],
                         "protected")

    def test_one_policy_for_coverage_evidence_and_known_signatures(self):
        (self.root / ".coverage").write_bytes(b"report")
        (self.root / "coverage").mkdir()
        (self.root / "coverage/CACHEDIR.TAG").write_bytes(audit.CACHEDIR_TAG_SIGNATURE)
        (self.root / "cache/libguestfs").mkdir(parents=True)
        (self.root / "pkg.egg-info").touch()
        found = {row["path"]: row for row in audit.audit_project(self.root)["undeclared"]}
        for name in (".coverage", "coverage", "cache/libguestfs", "pkg.egg-info"):
            compared = diagnostics.classify_path(self.root / name)
            created = observe._candidate(name, found[name]["kind"], self.root)
            self.assertEqual(compared["category"], found[name]["category"])
            self.assertEqual(created["category"], found[name]["category"])
            self.assertEqual(created["cleanup"], found[name]["cleanup"])
            if name in {".coverage", "coverage"}:
                self.assertEqual(compared["classification"], "protected")
                self.assertFalse(found[name]["safeToWrite"])
                self.assertEqual(created["cleanup"], "never")
                self.assertTrue(created["reviewRequired"])
        self.assertEqual(found["pkg.egg-info"]["kind"], "file")
        self.assertEqual(audit.write_cache_suggestions(self.root)["added"], 0)

    def test_deleted_known_names_are_not_promoted_by_static_analysis(self):
        rows = analysis._analyze_python("ops.py", "shutil.rmtree('__pycache__')\nos.remove('.coverage')")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["reviewRequired"] and row["cleanup"] == "never" for row in rows))

    def test_parent_never_proposes_a_child_declaration_or_interprets_its_script(self):
        cachefile.write_cache(self.root, [])
        child = self.root / "sub"
        (child / ".pytest_cache").mkdir(parents=True)
        cachefile.write_cache(child, [])
        (child / "build.py").write_text("open('important', 'w')\n")
        (self.root / "important").touch()
        report = audit.audit_workspace(self.root, recursive=True, include_nested=True, analyze=True)
        projects = {Path(row["root"]): row for row in report["projects"]}
        self.assertEqual(projects[self.root]["discovered"], [])
        self.assertEqual([row["path"] for row in projects[child]["discovered"]], [".pytest_cache"])
        self.assertEqual(audit.write_cache_suggestions(self.root)["added"], 0)

    def test_secret_inside_a_known_cache_blocks_even_reviewed_write(self):
        cache = self.root / "__pycache__"
        cache.mkdir()
        (cache / ".env.production").write_bytes(b"fixture")
        written = audit.write_cache_suggestions(self.root, include_review=True)
        self.assertEqual(written["added"], 0)
        self.assertEqual(written["skippedReview"][0]["reason"], "protected-path")

    def test_file_named_like_a_cache_directory_does_not_inherit_the_profile(self):
        path = self.root / ".pytest_cache"
        path.write_bytes(b"unique")
        self.assertEqual(audit.audit_project(self.root)["discovered"], [])
        self.assertEqual(diagnostics.classify_path(path)["category"], "unknown")
        self.assertIsNone(observe._candidate(path.name, "file", self.root))
