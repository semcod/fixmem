"""A discovered path is a name, never an operator-authored glob."""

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
from fixmem import audit, cachefile, cli, index, observe, open_inventory, patterns, safety, storage


class LiteralSuggestionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "pyproject.toml").touch()

    def reconcile(self, *flags):
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(cli.main(["cache", "reconcile", str(self.root), "--json", *flags]), 0)
        return json.loads(stream.getvalue().encode("utf-8"))

    def test_suggested_pattern_only_matches_the_original_name(self):
        for name, other in [("unit[1]", "unit1"), ("a?b", "axb"), ("a*b", "axb"),
                            ("[*]", "*"), ("**", "all"), ("ü-日本", "u")]:
            with self.subTest(name=name):
                escaped = patterns.suggestion(name)
                self.assertTrue(patterns.matches(escaped, name))
                self.assertFalse(patterns.matches(escaped, other))
                self.assertFalse(patterns.matches(escaped, name + "/child"))
                observed = observe.classify_created([name + "/.pytest_cache"],
                                                    {name + "/.pytest_cache": "directory"}, self.root)
                self.assertEqual(observed[0]["suggestedPattern"], escaped + "/.pytest_cache")

    @unittest.skipIf(os.name == "nt", "wildcard characters cannot be created on Windows")
    def test_live_and_indexed_matching_do_not_expand_discovered_paths(self):
        before = ["unit[1]/.pytest_cache", "dir?/__pycache__", "odd*path/.ruff_cache",
                  "literal[*]/.pytest_cache", "pkg/name?.pyc"]
        after = ["unit1/.pytest_cache", "dir0/__pycache__", "oddpath/.ruff_cache",
                 "literal*/.pytest_cache", "pkg/name2.pyc"]

        def create(relative):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix == ".pyc":
                path.touch()
            else:
                path.mkdir()

        for relative in before:
            create(relative)
        self.assertEqual(self.reconcile("--apply", "--yes")["changedProjects"], 1)
        original = (self.root / ".cache").stat()
        self.assertEqual(self.reconcile("--apply", "--yes")["changedProjects"], 0)
        self.assertTrue(os.path.samestat(original, (self.root / ".cache").stat()))
        for relative in after:
            create(relative)

        with open_inventory(index.build_index(self.root)) as inventory:
            for listing in (None, inventory):
                matches = cachefile.match_entries(self.root, inventory=listing)
                self.assertEqual({row["path"] for row in matches}, set(before))
                report = audit.audit_project(self.root, inventory=listing)
                self.assertEqual({row["path"] for row in report["undeclared"]}, set(after))
        with patch.object(safety, "open_paths", return_value=(set(), 0)):
            plan = storage.cleanup_plan(self.root)
        self.assertEqual({row["path"] for row in plan["candidates"]}, set(before))

    def test_reviewed_work_keeps_its_child_selector(self):
        for name in ("unit[1]", "unit1"):
            (self.root / name / "work" / "child").mkdir(parents=True)
        report = audit.audit_project(self.root)
        row = next(item for item in report["undeclared"] if item["path"] == "unit[1]/work")
        self.assertTrue(row["reviewRequired"])
        self.assertEqual(row["suggestedPattern"], "unit[[]1]/work/*")
        self.assertTrue(patterns.matches(row["suggestedPattern"], "unit[1]/work/child"))
        self.assertFalse(patterns.matches(row["suggestedPattern"], "unit1/work/child"))

    def test_escaped_descendant_still_prevents_automatic_widening(self):
        relative = "unit[1]/.pytest_cache"
        (self.root / relative).mkdir(parents=True)
        pattern = patterns.suggestion(relative) + "/pending"
        entry = dict(pattern=pattern, kind="file", disposition="protected", cleanup="never", reason="retain")
        cachefile.write_cache(self.root, [entry])
        row = audit.audit_project(self.root)["undeclared"][0]
        self.assertEqual(row["coverage"], "partial")
        self.assertEqual(row["protection"], "conflicting-descendant-policy")
        self.assertEqual(audit.write_cache_suggestions(self.root, include_review=True)["added"], 0)

    @unittest.skipIf(os.name == "nt", "POSIX-only names")
    def test_unrepresentable_names_do_not_interfere_with_safe_writes(self):
        names = ["w:drive", "invalid\\separator", "line\nbreak", "[" * 180, os.fsdecode(b"\xff")]
        for name in names + ["ordinary"]:
            (self.root / name / ".pytest_cache").mkdir(parents=True)
        preview = self.reconcile()["projects"][0]
        self.assertEqual(len(preview["undeclared"]), 1)
        self.assertEqual({item["path"] for item in preview["reviewRequired"]},
                         {name + "/.pytest_cache" for name in names})
        self.assertTrue(all(item["reason"] == "unrepresentable-path" for item in preview["reviewRequired"]))
        result = self.reconcile("--apply", "--yes", "--include-review")
        self.assertEqual(result["changedProjects"], 1)
        self.assertEqual([row["pattern"] for row in cachefile.load_cache(self.root)["entries"]],
                         ["ordinary/.pytest_cache"])
        self.assertEqual(self.reconcile("--apply", "--yes", "--include-review")["changedProjects"], 0)
