import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fixmem import safety, storage  # noqa: E402


class WorkspaceSnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name in ("one", "two", "three"):
            project = self.root / name
            job = project / "work" / "job"
            job.mkdir(parents=True)
            (job / "result.json").write_text('{"passed": true}')
            (project / ".cache").write_text(json.dumps({
                "schema": "wellmanifest.cache/v1",
                "entries": [{
                    "pattern": "work/job", "kind": "directory", "disposition": "temporary",
                    "cleanup": "after-success", "reason": "test",
                }],
            }) + "\n")

    def test_workspace_plan_takes_one_process_snapshot(self):
        with mock.patch.object(safety, "open_paths", return_value=(set(), 0)) as opened:
            plan = storage.cleanup_workspace_plan(self.root)
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(plan["projectCount"], 3)
        self.assertTrue(plan["passed"])

    def test_workspace_apply_shares_one_process_snapshot_per_phase(self):
        expected = storage.cleanup_workspace_plan(self.root, process_snapshot=(set(), 0))["planId"]
        counts = []

        def snapshot():
            counts.append(len(list(self.root.glob("*/.fixmem/receipts/*.json"))))
            return set(), 0

        with mock.patch.object(safety, "open_paths", side_effect=snapshot):
            receipt = storage.apply_workspace_cleanup(self.root, confirmed=True, expected_plan_id=expected)
        self.assertEqual(counts, [0, 3])
        self.assertTrue(receipt["passed"])
        self.assertEqual(receipt["removed"], 3)
        for name in ("one", "two", "three"):
            self.assertFalse((self.root / name / "work" / "job").exists())

    def test_workspace_plan_shares_git_index(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        outer = self.root.parent
        repositories = {self.root, outer, self.root / "one", self.root / "two", self.root / "three"}
        with mock.patch.object(safety, "open_paths", return_value=(set(), 0)), \
                mock.patch.object(safety, "has_git_repository_marker",
                                  side_effect=lambda path: path in repositories), \
                mock.patch.object(safety, "git_tracked_paths", return_value=set()) as tracked:
            plan = storage.cleanup_workspace_plan(self.root)
        self.assertEqual(plan["projectCount"], 3)
        self.assertEqual(tracked.call_count, len(repositories))
        self.assertEqual({call.args[0] for call in tracked.call_args_list}, repositories)
        self.assertTrue(all(call.kwargs["names"] == () for call in tracked.call_args_list))


if __name__ == "__main__":
    unittest.main()
