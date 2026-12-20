"""Check the exact published cache and Wellman revisions against Fixmem v1."""

import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fixmem import cachefile  # noqa: E402

SOURCES = json.loads((ROOT / "src/fixmem/contracts/cache-sources.json").read_bytes())
CONTRACT = SOURCES["sha256"]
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
    for pattern in ("../cache", "/absolute", "a//b", "foo\\bar", ".git/index", ".cache", ".cache.json", ".cache.json/child", ".worktrees"):
        yield dict(document, entries=[dict(ENTRY, pattern=pattern)]), False
    yield dict(document, entries=[dict(ENTRY, pattern="cache.json")]), True
    yield dict(document, entries=[dict(ENTRY, reason="line\rbreak")]), False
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


def location_fixtures(root):
    body = b'{"schema":"wellmanifest.cache/v1","entries":[]}\n'
    for name, primary, alternate, selected in (
        ("default", "file", None, ".cache"),
        ("alternate", "directory", "file", ".cache.json"),
        ("conflict", "directory", None, None),
        ("competing", "file", "file", None),
        ("orphan", None, "file", None),
        ("missing", None, None, None),
        ("special-location", "file", "directory", None),
    ):
        project = root / name
        project.mkdir()
        for filename, kind in ((".cache", primary), (".cache.json", alternate)):
            path = project / filename
            if kind == "file":
                path.write_bytes(body)
            elif kind == "directory":
                path.mkdir()
                (path / "keep").write_bytes(b"operator data")
        yield project, selected


class CacheContract(unittest.TestCase):
    def test_alternate_location_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            for project, selected in location_fixtures(Path(folder).resolve()):
                with self.subTest(case=project.name):
                    result = cachefile.validate_path(project)
                    self.assertEqual(result["passed"], selected is not None)
                    if selected:
                        self.assertEqual(Path(result["file"]).name, selected)
                    for directory in (project / ".cache", project / ".cache.json"):
                        if directory.is_dir():
                            self.assertEqual((directory / "keep").read_bytes(), b"operator data")

    def test_application_and_pack_refer_to_the_same_v1_schema(self):
        self.assertEqual(SOURCES["format"], V1)
        self.assertEqual(cachefile.SCHEMA, V1)
        self.assertEqual(CONTRACT["cache/schema/project-cache.schema.json"],
                         CONTRACT["wellman/src/wellman/schemas/project-cache.schema.json"])
        self.assertEqual(len(CONTRACT), 6)
        self.assertEqual(set(SOURCES["revisions"]), {"cache", "wellman"})
        for revision in SOURCES["revisions"].values():
            self.assertRegex(revision, r"^[0-9a-f]{40}$")
        adoption = json.loads((ROOT / ".wellmanifest/adoption.json").read_bytes())
        cache, = [item for item in adoption["adopt"] if item["id"] == "wellmanifest/cache"]
        self.assertEqual(cache["revision"], SOURCES["revisions"]["cache"])
        self.assertEqual(cache["status"], "verified")
        for digest in CONTRACT.values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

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
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        environment.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
        for repo, revision in SOURCES["revisions"].items():
            actual = subprocess.check_output(["git", "-C", str(root / repo), "rev-parse", "HEAD"],
                                             text=True, env=environment, timeout=15).strip()
            self.assertEqual(actual, revision, repo)
        sources = {}
        for name, digest in CONTRACT.items():
            body = (root / name).read_bytes()
            self.assertEqual(hashlib.sha256(body).hexdigest(), digest, name)
            sources[name] = body
        schema = json.loads(sources["cache/schema/project-cache.schema.json"])
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        checks = []
        reference_locations = []
        for name, method in (("cache/standard/cache_check.py", "validate_document"),
                             ("wellman/src/wellman/cache_pack_checker.py", "validate_cache_document")):
            namespace = {"__name__": "_cache_standard_check"}
            # Execute only the exact bytes that passed the independent hash check above.
            exec(compile(sources[name], name, "exec"), namespace)
            checks.append(namespace[method])
            reference_locations.append(namespace["_project_declaration"])
        with tempfile.TemporaryDirectory() as folder:
            for project, selected in location_fixtures(Path(folder).resolve()):
                with self.subTest(location=project.name):
                    for select in reference_locations:
                        path, issue = select(project)
                        self.assertEqual(path is not None and issue is None, selected is not None)
                        if selected:
                            self.assertEqual(path.name, selected)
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
