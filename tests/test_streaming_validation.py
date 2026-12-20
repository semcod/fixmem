import os
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, index, open_inventory, patterns


def rule(pattern, kind="any", *, protected=False):
    return {"pattern": pattern, "kind": kind, "disposition": "evidence" if protected else "generated",
            "cleanup": "never" if protected else "after-success", "reason": "validation fixture"}


class StreamingValidationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        for folder in ("out", "out/a", "out/b", "sub/out/a", "sub/__pycache__"):
            target = self.root / folder
            target.mkdir(parents=True, exist_ok=True)
            for name in ("one", "two", "three", "four"):
                (target / name).write_bytes(b"fixture")

    def test_grouped_and_expanded_overlaps_agree_with_explicit_reference(self):
        declarations = [
            rule("out/a/one", "file"), rule("out/a", "directory"), rule("out/*"),
            rule("**/a/one"), rule("**/a/*", "file"), rule("sub/out/**", "directory"),
            rule("out/*/*", "file", protected=True), rule("out/b/two", protected=True),
            rule("sub/*/a/two", "file"), rule("**/missing"),
        ]
        cachefile.write_cache(self.root, declarations)
        names = [entry["pattern"] for entry in declarations]
        expected = defaultdict(set)
        for entry in declarations:
            name = entry["pattern"]
            for file in self.root.glob(name):
                # Terminal ** covers directories here. Python 3.13 also yields
                # files from Path.glob("dir/**"), unlike earlier versions.
                if entry["kind"] == "directory" and not file.is_dir():
                    continue
                expected[file.relative_to(self.root).as_posix()].add(name)
        groups = list(patterns.grouped(self.root, names))
        self.assertEqual(len(groups), len(expected))
        self.assertEqual({relative: {names[i] for i in hits} for relative, _, _, hits in groups}, expected)
        counts = Counter(name for hits in expected.values() for name in hits)
        overlaps = defaultdict(set)
        for path, hits in expected.items():
            parents = {name for p in Path(path).parents for name in expected.get(p.as_posix(), ())}
            for hit in hits:
                for other in (parents | hits) - {hit}:
                    overlaps[hit, other].add(path)
        with patch.object(cachefile, "match_entries", side_effect=AssertionError("materialized listing")):
            live = audit.audit_project(self.root)
            with open_inventory(index.build_index(self.root)) as snapshot:
                cached = audit.audit_project(self.root, inventory=snapshot)
        for key in ("declarationChecks", "declarationIssues", "unmatchedPatterns"):
            self.assertEqual(live[key], cached[key])
        self.assertEqual(live["unmatchedPatterns"], ["**/missing"])
        self.assertEqual([item["matches"] for item in live["declarationChecks"]], [counts[k] for k in names])
        self.assertEqual({frozenset(pair) for pair in overlaps},
                         {frozenset((item["pattern"], item["otherPattern"])) for item in live["declarationIssues"]})
        for item in live["declarationIssues"]:
            examples = sorted(overlaps[item["pattern"], item["otherPattern"]])
            self.assertEqual(item["examples"], examples[:3])
            self.assertEqual(item["count"], len(examples))

    def test_bad_match_count_is_exact_with_bounded_deterministic_examples(self):
        for n in reversed(range(400)):
            (self.root / "out" / f"bad-{n:03}").touch()
        cachefile.write_cache(self.root, [rule("out/bad-*", "directory")])
        live = audit.audit_project(self.root)
        with open_inventory(index.build_index(self.root)) as snapshot:
            cached = audit.audit_project(self.root, inventory=snapshot)
        self.assertFalse(live["semantic"]["passed"])
        self.assertEqual(live["declarationChecks"], cached["declarationChecks"])
        check, = live["declarationChecks"]
        self.assertEqual((check["matches"], check["invalidCount"]), (400, 400))
        self.assertEqual(check["invalid"], [f"out/bad-{n:03}" for n in range(64)])

    def test_retained_descendant_stays_partial_even_with_include_review(self):
        for pattern in ("**/__pycache__/one", "sub/__pycache__/later", "sub/__pycache__/*"):
            with self.subTest(pattern=pattern):
                cachefile.write_cache(self.root, [rule(pattern, "file", protected=True)], force=True)
                row, = audit.audit_project(self.root)["undeclared"]
                self.assertEqual(row["coverage"], "partial")
                self.assertEqual(row["protection"], "conflicting-descendant-policy")
                self.assertFalse(row["safeToWrite"])
                changed = audit.write_cache_suggestions(self.root, include_review=True)
                self.assertEqual(changed["added"], 0)
                self.assertEqual(cachefile.load_cache(self.root)["entries"], [rule(pattern, "file", protected=True)])

    def test_linked_or_special_hit_never_counts_as_valid_coverage(self):
        (self.root / "out/link").symlink_to(self.root / "sub")
        os.mkfifo(self.root / "out/fifo")
        cachefile.write_cache(self.root, [rule("out/*"), rule("out/link/__pycache__")])
        report = audit.audit_project(self.root)
        glob, literal = report["declarationChecks"]
        self.assertEqual(glob["invalid"], ["out/fifo", "out/link"])
        self.assertEqual(literal["invalid"], ["out/link/__pycache__"])
        self.assertEqual(report["discovered"][0]["coverage"], "none")
