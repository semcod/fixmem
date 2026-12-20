import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cachefile, cli, storage


class NestedWrites(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        cachefile.write_cache(self.root, [])
        self.package = self.root / "packages" / "app"
        (self.package / ".pytest_cache").mkdir(parents=True)
        (self.package / "pyproject.toml").touch()
        self.library = self.package / "lib"
        (self.library / "__pycache__").mkdir(parents=True)
        (self.library / "package.json").write_text("{}")
        (self.root / ".mypy_cache").mkdir()

    def invoke(self, *args):
        with redirect_stdout(io.StringIO()) as result:
            status = cli.main([*args, str(self.root), "--recursive", "--include-nested", "--json"])
        self.assertEqual(status, 0, result.getvalue())
        return json.loads(result.getvalue())

    def declarations(self):
        for project, expected in ((self.root, ".mypy_cache"), (self.package, ".pytest_cache"),
                                  (self.library, "__pycache__")):
            entries = cachefile.load_cache(project)["entries"]
            self.assertEqual([entry["pattern"] for entry in entries], [expected])

    def test_write_preserves_boundaries_of_manifest_only_projects(self):
        result = self.invoke("audit", "--write")
        self.assertEqual(len(result["written"]), 3)
        self.assertEqual([item["added"] for item in result["written"]], [1, 1, 1])
        self.declarations()
        again = self.invoke("cache", "audit", "--write")
        self.assertFalse(any(item["added"] for item in again["written"]))
        self.declarations()

    def test_reconcile_reuses_nested_boundaries_and_is_idempotent(self):
        preview = self.invoke("cache", "reconcile")
        self.assertEqual([len(item["undeclared"]) for item in preview["projects"]], [1, 1, 1])
        self.assertFalse((self.package / ".cache").exists())
        result = self.invoke("cache", "reconcile", "--apply", "--yes")
        self.assertEqual(result["changedProjects"], 3)
        self.declarations()
        stamps = [(folder / ".cache").stat() for folder in (self.root, self.package, self.library)]
        self.assertEqual(self.invoke("cache", "reconcile", "--apply", "--yes")["changedProjects"], 0)
        self.assertEqual(stamps, [(folder / ".cache").stat() for folder in (self.root, self.package, self.library)])

    def test_explicit_nested_discovery_continues_inside_repository_without_declaration(self):
        (self.package / ".git").mkdir()
        (self.package / ".git/HEAD").write_text("ref: refs/heads/main")
        cachefile.write_cache(self.library, [])
        self.assertEqual(storage.discover_projects(self.root), [self.root])
        self.assertEqual(storage.discover_projects(self.root, include_nested=True), [self.root, self.library])
