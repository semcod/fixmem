"""Plan integrity and fail-closed cleanup tests."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import safety, storage  # noqa: E402


def rule(pattern, **overrides):
    entry = {
        "pattern": pattern, "kind": "directory", "disposition": "generated",
        "cleanup": "after-success", "reason": "test",
    }
    entry.update(overrides)
    return entry


class CleanupIntegrityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        visible = mock.patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def declare(self, *entries):
        (self.root / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1", "entries": list(entries),
        }) + "\n")

    def test_unreadable_processes_block_all_candidates(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        with mock.patch.object(safety, "open_paths", return_value=(set(), 2)):
            plan = storage.cleanup_plan(self.root)
            receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=plan["planId"])
        self.assertEqual(plan["candidates"], [])
        self.assertEqual(plan["skipped"][0]["reason"], "open-files-unverified")
        self.assertIn("2 processes", plan["warnings"][0])
        self.assertTrue((self.root / "out").exists())
        self.assertEqual(receipt["removed"], [])
        self.assertTrue(receipt["passed"])

    def test_plan_id_detects_changes_before_removal(self):
        (self.root / "out").mkdir()
        (self.root / "out/one").write_text("one")
        self.declare(rule("out"))
        plan = storage.cleanup_plan(self.root)
        self.assertRegex(plan["planId"], r"^[0-9a-f]{64}$")
        (self.root / "out/two").write_text("two")
        stale = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=plan["planId"])
        self.assertEqual(stale["status"], "plan-mismatch")
        self.assertFalse(stale["passed"])
        self.assertEqual(stale["removed"], [])
        self.assertTrue((self.root / "out").exists())
        current = storage.cleanup_plan(self.root)
        self.assertNotEqual(current["planId"], plan["planId"])
        applied = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=current["planId"])
        self.assertTrue(applied["passed"])
        self.assertEqual(applied["removed"][0]["path"], "out")
        self.assertFalse((self.root / "out").exists())

    def test_content_is_revalidated_immediately_before_removal(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        plan = storage.cleanup_plan(self.root)
        calls = []

        def problem(path, *, allow_databases=False, manifest=None, protected_inodes=frozenset()):
            calls.append(path)
            return "database-file" if approval.called else None

        with mock.patch.object(safety, "open_paths", return_value=(set(), 0)), \
                mock.patch("fixmem.event_commands.approved") as approval, \
                mock.patch.object(safety, "content_problem", side_effect=problem):
            receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=plan["planId"])
        approval.assert_called_once_with(plan["planId"])
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["status"], "completed-with-errors")
        self.assertEqual(receipt["failed"][0]["error"], "database-file")
        self.assertTrue((self.root / "out").exists())
        self.assertGreaterEqual(len(calls), 3)

    def test_allow_hidden_processes_is_explicit(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        with mock.patch.object(safety, "open_paths", return_value=(set(), 2)):
            blocked = storage.cleanup_plan(self.root)
            allowed = storage.cleanup_plan(self.root, allow_hidden_processes=True)
        self.assertEqual(blocked["candidates"], [])
        self.assertEqual(allowed["candidates"][0]["path"], "out")

    def test_cli_returns_nonzero_for_plan_mismatch(self):
        (self.root / "out").mkdir()
        self.declare(rule("out"))
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "clean", str(self.root), "--apply", "--yes",
             "--expect-plan", "not-the-plan", "--json"],
            capture_output=True, text=True, check=False,
            env={"PYTHONPATH": str(ROOT / "src")},
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "plan-mismatch")
        self.assertTrue((self.root / "out").exists())

    def test_workspace_plan_id_blocks_stale_apply(self):
        project = self.root / "project"
        project.mkdir()
        (project / "out").mkdir()
        self.declare(rule("out"))
        (project / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1", "entries": [rule("out")],
        }) + "\n")
        with mock.patch.object(safety, "open_paths", return_value=(set(), 0)):
            plan = storage.cleanup_workspace_plan(self.root)
            receipt = storage.apply_workspace_cleanup(
                self.root, confirmed=True, expected_plan_id="not-the-plan")
        self.assertEqual(plan["projectCount"], 1)
        self.assertRegex(plan["planId"], r"^[0-9a-f]{64}$")
        self.assertEqual(receipt["status"], "plan-mismatch")
        self.assertTrue((project / "out").exists())


if __name__ == "__main__":
    unittest.main()
