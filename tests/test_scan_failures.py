"""Operational failures must be resumable or machine-readable without false success."""

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cli, index, optimize
from fixmem.watch import InventoryWatch


class ScanFailureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "pyproject.toml").touch()
        self.pkg = self.root / "pkg"
        self.pkg.mkdir()
        (self.pkg / "old").write_bytes(b"important")

    def invoke(self, expected, *args):
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(cli.main(list(map(str, args))), expected)
        if "--jsonl" in args:
            self.assertEqual(len(stream.getvalue().splitlines()), 1)
        return json.loads(stream.getvalue().encode("utf-8"))

    @unittest.skipIf(os.name == "nt", "POSIX byte names")
    def test_bad_name_preserves_last_publication_reset_and_resume(self):
        for reset in (True, False):
            with self.subTest(reset=reset), InventoryWatch(self.root) as watch:
                first = watch.refresh()
                path = self.pkg / os.fsdecode(b"bad-\xff")
                (self.pkg / "old").rename(path)
                if reset:
                    failed = self.invoke(1, "index", self.root, "--reset", "--jsonl")
                else:
                    failed = watch.refresh()
                self.assertFalse(failed["complete"])
                self.assertEqual(failed["stoppedReason"], "unreadable")
                self.assertEqual(failed["removed"], 0)
                self.assertIn("non-UTF-8", failed["errors"][0])
                self.assertIn("pkg/bad-", failed["errors"][0])
                held = index.build_index(self.root, resume=True, max_seconds=0)
                self.assertEqual(held["errors"], failed["errors"])
                self.assertEqual(held["rootEntries"], first["rootEntries"])
                with closing(sqlite3.connect(first["database"])) as db:
                    self.assertIsNotNone(db.execute("SELECT 1 FROM entries WHERE path='pkg/old'").fetchone())
                path.rename(self.pkg / "old")
                recovered = index.build_index(self.root, resume=True)
                self.assertTrue(recovered["complete"])
                self.assertEqual(recovered["errors"], [])
                self.assertEqual(recovered["rootEntries"], first["rootEntries"])

    @unittest.skipIf(os.name == "nt", "POSIX byte names")
    def test_unsupported_root_or_database_does_not_create_state(self):
        unsafe = self.root / os.fsdecode(b"bad-\xff")
        unsafe.mkdir()
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            index.build_index(unsafe)
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            index.build_index(self.root, db_path=self.root / ".fixmem" / unsafe.name)
        self.assertFalse((unsafe / ".fixmem").exists())
        self.assertFalse((self.root / ".fixmem").exists())

    def test_metadata_outside_sqlite_integer_range_is_checkpointed(self):
        first = index.build_index(self.root)
        original = index._signature

        def overflow(info, mount_id):
            row = original(info, mount_id)
            return (*row[:4], 2**64 - 1, *row[5:])

        with patch.object(index, "_signature", overflow):
            scan = index.build_index(self.root, reset=True)
        self.assertFalse(scan["complete"])
        self.assertEqual(scan["rootEntries"], first["rootEntries"])
        self.assertIn("out of range", scan["errors"][0])
        self.assertTrue(index.build_index(self.root, resume=True)["complete"])

    def test_structured_runtime_and_confirmation_errors(self):
        cases = [
            (2, ["index", self.root, "--reset", "--resume"]),
            (2, ["audit", self.root, "--incremental", "--memory-budget", "9" * 1000]),
            (2, ["clean", self.root, "--dry-run", "--apply"]),
            (1, ["audit", self.root, "--incremental", "--write"]),
            (1, ["audit", self.root, "--inventory", self.root / "missing.json"]),
            (1, ["repro", self.root, "--bad-option", "--", "unused"]),
            (1, ["observe", self.root, "--timeout", "nan", "--", "unused"]),
            (2, ["clean", self.root, "--apply"]),
            (2, ["clean", self.root, "--optimization-plan", "missing", "--apply", "--yes"]),
            (2, ["cache", "reconcile", self.root, "--apply"]),
            (2, ["optimize", self.root, "--target-free", "9" * 1000]),
        ]
        for option in ("--json", "--jsonl"):
            for code, args in cases:
                with self.subTest(option=option, args=args), patch("subprocess.run", side_effect=AssertionError):
                    index_option = args.index("--") if "--" in args else len(args)
                    result = self.invoke(code, *args[:index_option], option, *args[index_option:])
                    self.assertEqual(result["schema"], "fixmem.error/v1")
                    self.assertFalse(result["complete"])
                    self.assertFalse(result["passed"])
                    self.assertEqual(result["exitCode"], code)
                    self.assertTrue(result["error"])
        self.assertFalse((self.root / ".cache").exists())
        self.assertFalse((self.root / ".fixmem").exists())

    def test_large_byte_targets_are_exact(self):
        self.assertEqual(optimize.parse_size("9007199254740993B"), 2**53 + 1)
        self.assertEqual(optimize.parse_size("0.000000000000000001EB"), 1)
        self.assertEqual(optimize.parse_size("1.000000000000000001EiB"), 2**60 + 1)
        self.assertEqual(optimize.parse_size("0.9B"), 0)
        with self.assertRaises(ValueError):
            optimize.parse_size("9" * 10_000)
