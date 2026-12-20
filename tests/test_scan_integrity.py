import json
import os
import subprocess
import sys
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fixmem import audit, cachefile, diagnostics, index, observe


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def test_read_error_and_resume_keep_previous_rows_even_on_reset(self):
        child = self.root / "child"
        child.mkdir()
        (child / "data").touch()
        first = index.build_index(self.root)
        scandir = os.scandir

        def denied(path):
            if path == child:
                raise PermissionError("test")
            return scandir(path)

        for reset in (False, True):
            with patch("os.scandir", denied):
                stopped = index.build_index(self.root, reset=reset)
                self.assertEqual(stopped["stoppedReason"], "unreadable")
                again = index.build_index(self.root, resume=True)
                self.assertFalse(again["complete"])
                self.assertEqual(again["rootEntries"], first["rootEntries"])
                with sqlite3.connect(first["database"]) as connection:
                    self.assertTrue(connection.execute(
                        "SELECT 1 FROM entries WHERE path='child/data'"
                    ).fetchone())
                connection.close()
            resumed = index.build_index(self.root, resume=True)
            self.assertTrue(resumed["resumed"] and resumed["complete"])
            self.assertEqual(resumed["removed"], 0)

    def test_interrupted_scan_retains_durable_queue(self):
        (self.root / "child").mkdir()
        (self.root / "child/file").touch()
        scan = index._scan_directory

        def interrupt(connection, root, relative, generation, reset, mounts, budget, stamp):
            if relative:
                raise KeyboardInterrupt
            return scan(connection, root, relative, generation, reset, mounts, budget, stamp)

        with patch.object(index, "_scan_directory", interrupt):
            with self.assertRaises(KeyboardInterrupt):
                index.build_index(self.root)
        resumed = index.build_index(self.root, resume=True)
        self.assertTrue(resumed["resumed"] and resumed["complete"])
        self.assertEqual(resumed["rootEntries"], 2)

    def test_reset_budget(self):
        (self.root / "data").touch()
        first = index.build_index(self.root)
        stopped = index.build_index(self.root, reset=True, max_seconds=0)
        self.assertEqual(stopped["rootEntries"], first["rootEntries"])
        self.assertEqual(index.build_index(self.root, resume=True)["added"], 1)

    def test_index_rejects_linked_directory_files_and_sidecars(self):
        for i, name in enumerate((".fixmem", ".fixmem/.gitignore", ".fixmem/index.sqlite3",
                                  ".fixmem/index.sqlite3-wal", ".fixmem/index.sqlite3-shm",
                                  ".fixmem/index.sqlite3-journal")):
            root = self.root / str(i)
            link = root / name
            link.parent.mkdir(parents=True)
            link.symlink_to(self.root if not i else self.root / "absent")
            with self.assertRaises(ValueError):
                index.build_index(root)
            if i:
                with self.assertRaises(ValueError):
                    index.build_index(root, db_path=root / index.INDEX_RELATIVE_PATH)
        self.assertFalse((self.root / "absent").exists())

    def test_links_including_broken(self):
        (self.root / "__pycache__").mkdir()
        for name in ("__pycache__", "absent"):
            link = self.root / ("link-" + name)
            link.symlink_to(name)
            self.assertEqual(diagnostics.classify_path(link)["kind"], "symlink")
            self.assertIn("symlink", diagnostics.explain_path(link)["safety"]["reasons"])

    def test_special_files_are_never_opened(self):
        fifo = self.root / "CACHEDIR.TAG"
        os.mkfifo(fifo)
        with socket.socket(socket.AF_UNIX) as sock:
            previous = os.getcwd()
            try:
                os.chdir(self.root)
                sock.bind("sock")
            finally:
                os.chdir(previous)
            with patch("os.open", side_effect=AssertionError):
                for path in (fifo, self.root / "sock", Path("/dev/null")):
                    self.assertEqual(diagnostics.classify_path(path)["kind"], "special")
                self.assertFalse(audit.has_cachedir_tag(self.root))

    def test_age_and_unverified_visibility(self):
        path = self.root / "data"
        path.touch()
        day = 86_400_000_000_000
        for offset in (-1, 10):
            with patch("time.time_ns", return_value=path.stat().st_mtime_ns + offset * day):
                result = diagnostics.classify_path(path)
            self.assertEqual(result["age_days"], max(0, offset))
            self.assertEqual(result["process_visibility"], "unverified")

    def test_partial_coverage_and_nested_project(self):
        cachefile.write_cache(self.root, [{
            "pattern": "build/search/*", "kind": "file", "disposition": "generated",
            "cleanup": "manual", "reason": "test",
        }])
        (self.root / "build/search").mkdir(parents=True)
        (self.root / "build/search/data").touch()
        child = self.root / "child"
        child.mkdir()
        (child / "pyproject.toml").touch()
        report = audit.audit_workspace(self.root, recursive=True, include_nested=True)
        self.assertEqual(report["projectCount"], 2)
        self.assertEqual(diagnostics.cache_coverage(
            self.root, recursive=True, include_nested=True
        )["projectCount"], 2)
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "audit", str(self.root),
             "--recursive", "--include-nested", "--json"],
            env={"PYTHONPATH": str(ROOT / "src")}, capture_output=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout)["projectCount"], 2)
        self.assertEqual(diagnostics.explain_path(self.root / "build")["coverage"], "partial")
        parent = next(item for item in report["projects"] if item["root"] == str(self.root))
        candidate = next(item for item in parent["undeclared"] if item["path"] == "build")
        self.assertEqual(candidate["coverage"], "partial")
        self.assertFalse(candidate["safeToWrite"])
        self.assertTrue(audit.dangerous_rules([{"pattern": "runtime/*"}]))

    def test_hidden_and_tag_signature(self):
        folder = self.root / ".custom-engine/index"
        folder.mkdir(parents=True)
        tag = folder / "CACHEDIR.TAG"
        relative = tag.relative_to(self.root).as_posix()
        tag.write_bytes(b"junk" + audit.CACHEDIR_TAG_SIGNATURE)
        self.assertIsNone(observe._candidate(relative, "file", self.root))
        tag.write_bytes(audit.CACHEDIR_TAG_SIGNATURE)
        self.assertIsNotNone(observe._candidate(relative, "file", self.root))
        self.assertTrue(audit.discover_cache_candidates(self.root))
        self.assertFalse(audit.discover_cache_candidates(self.root, include_hidden=False))
