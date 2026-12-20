"""Live traversal and indexed traversal must agree without broad listings."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, cachefile, fileio, index, open_inventory, safety, storage


class LiveDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "z"
        self.other = self.root / "a"
        for project in (self.project, self.other):
            project.mkdir()
            (project / "pyproject.toml").touch()
            (project / ".pytest_cache").mkdir()
            (project / "producer.py").write_text("open('unknown', 'w').close()\n")

    def test_discovery_only_sorts_the_discovered_projects(self):
        for number in range(520):
            (self.root / str(number)).touch()
        (self.root / "alias").symlink_to(self.project, target_is_directory=True)
        for pinned in (True, False):
            with self.subTest(pinned=pinned), patch.object(fileio, "PINNED_READS", pinned), \
                    patch.object(Path, "iterdir", side_effect=AssertionError), \
                    patch.object(os, "walk", side_effect=AssertionError):
                self.assertEqual(storage.discover_projects(self.root, require_cache=False), [self.other, self.project])
                self.assertEqual(safety.DiskImages(self.root).unreadable, [])
                result = audit.audit_workspace(self.root, recursive=True, analyze=True)
                self.assertEqual(result["projectCount"], 2)
                for project in result["projects"]:
                    self.assertTrue(project["analysis"]["complete"])
                    self.assertEqual(project["analysis"]["filesScanned"], 1)

    def test_scandir_failure_is_not_an_empty_directory(self):
        inaccessible = self.project / "inaccessible"
        inaccessible.mkdir()
        original = os.scandir
        blocked = inaccessible.lstat()

        def guarded(path):
            if os.path.samestat(os.fstat(path) if isinstance(path, int) else os.lstat(path), blocked):
                raise PermissionError("test read error")
            return original(path)

        cachefile.write_cache(self.other, cachefile.default_entries())
        with patch.object(os, "scandir", guarded):
            for operation in (lambda: storage.discover_projects(self.root, require_cache=False),
                              lambda: storage.apply_workspace_cleanup(self.root, confirmed=True),
                              lambda: audit.write_cache_suggestions(self.project)):
                with self.subTest(operation=operation), self.assertRaisesRegex(OSError, "test read error"):
                    operation()
            result = analysis.analyze_project(self.project)
            self.assertTrue(safety.DiskImages(self.root).unreadable)
        self.assertFalse(result["complete"])
        self.assertTrue(any("test read error" in error for error in result["errors"]))
        self.assertFalse((self.project / ".cache").exists())
        self.assertTrue((self.other / ".pytest_cache").exists())
        self.assertFalse((self.other / ".fixmem").exists())

    def test_files_are_chunked_and_subtrees_are_prunable(self):
        for number in range(1100):
            (self.project / str(number)).touch()
        hidden = self.project / ".pytest_cache" / "ignored.py"
        hidden.touch()
        files = []
        for directory, subdirs, names in fileio.walk_live(self.project):
            self.assertEqual(directory, self.project)
            subdirs[:] = []
            self.assertLessEqual(len(names), 512)
            files.extend(names)
        self.assertEqual(len(files), 1102)
        self.assertNotIn(hidden.name, files)
        live = audit.audit_project(self.project, analyze=True)
        scan = index.build_index(self.project)
        with open_inventory(scan) as inventory:
            indexed = audit.audit_project(self.project, inventory=inventory, analyze=True)
        self.assertEqual(live["analysis"], indexed["analysis"])
        self.assertEqual(live["summary"], indexed["summary"])
