"""An explicit project path must not silently switch to a linked tree."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, cli, diagnostics, fileio, observe, storage


class ProjectRootTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.root = self.top / "workspace" / "project"
        self.root.mkdir(parents=True)
        self.cache = self.root / ".pytest_cache"
        self.cache.mkdir()
        (self.cache / "data").write_bytes(b"keep")
        cachefile.write_cache(self.root, [])
        self.alias = self.top / "alias"
        self.alias.symlink_to(self.root, target_is_directory=True)
        self.link = self.top / "linked-parent"
        self.link.symlink_to(self.root.parent, target_is_directory=True)

    @staticmethod
    def invoke(*args):
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(list(map(str, args)))
        return result, output.getvalue()

    def test_commands_refuse_linked_root_or_ancestor_before_any_write(self):
        before = (self.root / ".cache").read_bytes()
        for project in (self.alias, self.link / "project", self.alias / ".." / "project"):
            for args in (["audit", project, "--write"],
                         ["audit", project, "--incremental"],
                         ["audit", project, "--resume"],
                         ["cache", "init", project, "--force"],
                         ["cache", "add", project, "out", "--reason", "test"],
                         ["cache", "reconcile", project, "--apply"],
                         ["clean", project], ["clean", project, "--apply", "--yes"]):
                with self.subTest(args=args):
                    result, message = self.invoke(*args)
                    self.assertNotEqual(result, 0)
                    self.assertIn("linked", message)
                    self.assertEqual((self.root / ".cache").read_bytes(), before)
                    self.assertFalse((self.root / ".fixmem").exists())
                    self.assertEqual((self.cache / "data").read_bytes(), b"keep")

    def test_library_paths_are_checked_independently_of_cli(self):
        project = self.link / "project"
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")):
            for operation in (lambda: storage.apply_workspace_cleanup(self.link, confirmed=True),
                              lambda: storage.apply_cleanup(project, confirmed=True),
                              lambda: storage.cleanup_plan(project),
                              lambda: storage.cleanup_workspace_plan(self.link),
                              lambda: audit.write_cache_suggestions(project),
                              lambda: cachefile.load_cache(project),
                              lambda: observe.run_observe(project, [sys.executable, "-V"])):
                with self.subTest(operation=operation), self.assertRaisesRegex((OSError, ValueError), "linked"):
                    operation()
        self.assertFalse((self.root / ".fixmem").exists())
        self.assertFalse(cachefile.validate_path(project)["passed"])
        self.assertFalse(diagnostics.verify_cache(project)["passed"])

    def test_linked_declaration_cannot_validate_as_its_target(self):
        alias = self.top / ".cache"
        alias.symlink_to(self.root / ".cache")
        for action in ("validate", "verify"):
            with self.subTest(action=action):
                result, message = self.invoke("cache", action, alias, "--json")
                self.assertEqual(result, 1)
                report = json.loads(message)
                self.assertEqual(report["file"], str(alias))
                self.assertFalse(report["passed"])

    def test_directory_descriptor_walk_includes_all_root_components(self):
        with self.assertRaises(OSError):
            storage._open_parent_fd(self.link / "project", "out")
        self.assertEqual(fileio.regular_header(self.alias / ".pytest_cache/data", 4), b"")
        with fileio.pinned_directory(self.top) as directory:
            with self.assertRaises(OSError), fileio.open_regular(Path("alias/.cache"), dir_fd=directory):
                self.fail("unexpected linked read")
            with self.assertRaises(OSError), fileio.open_regular(self.root / ".cache", dir_fd=directory):
                self.fail("unexpected absolute read")

    def test_real_navigation_and_create_paths(self):
        path = self.root / ".." / "sibling" / "nested"
        result, output = self.invoke("cache", "init", path, "--json")
        self.assertEqual(result, 0, output)
        self.assertTrue(cachefile.validate_path(self.root.parent / "sibling/nested")["passed"])
        result, output = self.invoke("cache", "init", self.link / "created", "--json")
        self.assertEqual(result, 1, output)
        self.assertFalse((self.root.parent / "created").exists())
