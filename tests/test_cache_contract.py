"""Pin the candidate schema bytes while upstream revision publication is pending."""

import hashlib
import itertools
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fixmem import cachefile  # noqa: E402

SCHEMA_HASH = "f56619506d20ed1703b5409e8b7675e56798388393dbd09bb4ab546481928d2f"
CONTRACT = {
    "cache/schema/project-cache.schema.json": SCHEMA_HASH,
    "wellman/src/wellman/schemas/project-cache.schema.json": SCHEMA_HASH,
    "cache/spec/CACHE.md": "1b2d6a5e1af45bf6a517ace79b38552114e5144a2d80c100c03dd14d911faf4e",
    "cache/standard/cache_check.py": "6509fdf9a83cb999e6c35fcae846f46146a044268a54e923374094a2f9b58abb",
    "wellman/src/wellman/cache_pack_checker.py": "dbb8e03bd5614e43533edc11985a338f34f4df3f07776ba80366dd3494c0100d",
    "cache/examples/artifacts.cache": "335ad60dd7d3b83157d534592b36f9810adb391ef0a7d3a6dbeffc59676a4722",
}
V1 = "wellmanifest.cache/v1"
ENTRY = {"pattern": "runtime/worker", "kind": "directory", "disposition": "generated",
         "cleanup": "manual", "reason": "reviewed derived data"}
ALLOWED = {
    "generated": {"after-success", "manual"}, "temporary": {"after-success", "manual"},
    "evidence": {"manual", "never"}, "protected": {"never"}, "durable": {"never"},
}


def fixtures():
    document = {"schema": V1, "entries": [ENTRY]}
    for kind, disposition, cleanup in itertools.product(("file", "directory", "any"), ALLOWED,
                                                        ("after-success", "manual", "never")):
        row = dict(ENTRY, kind=kind, disposition=disposition, cleanup=cleanup)
        yield dict(document, entries=[row]), cleanup in ALLOWED[disposition]
    for pattern in ("../cache", "/absolute", "a//b", "foo\\bar", ".git/index", ".cache", ".worktrees"):
        yield dict(document, entries=[dict(ENTRY, pattern=pattern)]), False
    for field in ENTRY:
        yield dict(document, entries=[{k: v for k, v in ENTRY.items() if k != field}]), False
    yield dict(document, entries=[ENTRY, ENTRY]), False
    yield dict(document, schema="wellmanifest.cache/v2"), False
    yield dict(document, project="semcod/fixmem:demo-1.0"), True
    yield dict(document, project="a" * 129), False
    yield dict(document, extra="x"), False
    yield dict(document, entries=[]), True
    for profile in ("generic", "artifacts"):
        yield dict(document, entries=cachefile.default_entries(profile)), True


class CacheContract(unittest.TestCase):
    def test_closed_v1_matrix(self):
        for doc, expected in fixtures():
            with self.subTest(case=doc):
                self.assertEqual(not cachefile.validate_document(doc), expected)

    def test_project_identifier_obeys_schema_even_when_the_checker_is_more_permissive(self):
        for project in ("@handle", "żółć", "", "a|b", "a%00", "a\u0000b", "bad\n", "a" * 129):
            with self.subTest(project=project), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                findings = cachefile.validate_document({"schema": V1, "entries": [], "project": project})
                self.assertEqual([item["code"] for item in findings], ["CACHE-SCHEMA-004"])
                with self.assertRaises(ValueError):
                    cachefile.write_cache(root, [], project=project)
                self.assertFalse((root / ".cache").exists())

    def test_existing_format_is_preserved_and_unknown_version_never_migrates_silently(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / ".cache"
            # Reuse the repository declaration shared by v0.2.6 and 617e311.
            legacy = ((ROOT / ".cache").read_bytes() if (ROOT / ".cache").is_file() else
                      b'{"schema":"wellmanifest.cache/v1","entries":[]}\n')
            path.write_bytes(legacy)
            before = path.stat()
            document = cachefile.write_cache(root, [], merge=True)
            self.assertEqual(document, json.loads(legacy))
            self.assertEqual(path.read_bytes(), legacy)
            self.assertEqual(path.stat().st_ino, before.st_ino)
            updated = cachefile.add_entry(root, ENTRY)
            self.assertEqual(updated["schema"], V1)
            self.assertEqual(updated["entries"][:-1], document["entries"])
            self.assertTrue(path.read_bytes().endswith(b"\n"))
            self.assertNotIn(b"\r", path.read_bytes())
            future = json.dumps(dict(updated, schema="wellmanifest.cache/v2")).encode() + b"\n"
            path.write_bytes(future)
            with self.assertRaises(ValueError):
                cachefile.write_cache(root, [], merge=True)
            self.assertEqual(path.read_bytes(), future)

    @unittest.skipUnless(os.environ.get("FIXMEM_STANDARDS_ROOT"), "requires explicit local standard sources")
    def test_pinned_local_schema_and_two_reference_validators(self):
        # Optional acceptance run with jsonschema. No runtime network lookup or
        # implicit code loading from the audited project.
        import jsonschema

        root = Path(os.environ["FIXMEM_STANDARDS_ROOT"]).resolve(strict=True)
        sources = {}
        for name, digest in CONTRACT.items():
            body = (root / name).read_bytes()
            self.assertEqual(hashlib.sha256(body).hexdigest(), digest, name)
            sources[name] = body
        schema = json.loads(sources["cache/schema/project-cache.schema.json"])
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        checks = []
        for name, method in (("cache/standard/cache_check.py", "validate_document"),
                             ("wellman/src/wellman/cache_pack_checker.py", "validate_cache_document")):
            namespace = {"__name__": "_cache_standard_check"}
            # Execute only the exact bytes that passed the independent hash check above.
            exec(compile(sources[name], name, "exec"), namespace)
            checks.append(namespace[method])
        cases = list(fixtures()) + [(json.loads(sources["cache/examples/artifacts.cache"]), True),
                                    (json.loads((ROOT / ".cache").read_bytes()), True)]
        for doc, expected in cases:
            with self.subTest(case=doc):
                for check in checks:
                    self.assertEqual(validator.is_valid(doc) and not check(doc, ".cache"), expected)
                self.assertEqual(not cachefile.validate_document(doc), expected)
        for project in ("name@host", "non-ascii-ą", "group|owner"):
            doc = {"schema": V1, "entries": [ENTRY], "project": project}
            self.assertFalse(validator.is_valid(doc))
            self.assertTrue(cachefile.validate_document(doc))
