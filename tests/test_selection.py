import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cachefile, cli, index, open_inventory, optimize, safety, selection, storage


class SelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name).resolve()
        self.root = self.top / "workspace"
        self.root.mkdir()
        self.plan_file = self.top / "selection.json"
        visible = patch.object(safety, "open_paths", return_value=(set(), 0))
        self.snapshot = visible.start()
        self.addCleanup(visible.stop)
        space = patch.object(optimize.shutil, "disk_usage", return_value=SimpleNamespace(free=0))
        self.space = space.start()
        self.addCleanup(space.stop)

    def project(self, name=".", *, manual=False):
        root = self.root / name
        entries = []
        for cache in ("__pycache__", ".pytest_cache"):
            directory = root / cache
            directory.mkdir(parents=True)
            (directory / "state").write_text("disposable")
            entries.append({"pattern": cache, "kind": "directory", "disposition": "generated",
                            "cleanup": "manual" if manual else "after-success", "reason": "tests only"})
        cachefile.write_cache(root, entries)
        return root

    def invoke(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            code = cli.main(list(map(str, (*args, "--json"))))
        self.assertEqual(code, status, output.getvalue())
        return output.getvalue() if status else json.loads(output.getvalue())

    def plan(self, **kwargs):
        return optimize.optimize(self.root, target_free_bytes=1, **kwargs)

    def apply(self, report, **kwargs):
        return selection.reviewed_cleanup(self.root, report, apply=True, confirmed=True,
                                           expected_plan_id=report["planId"], **kwargs)

    def test_cli_preview_then_exact_apply_never_reoptimizes(self):
        self.project()
        report = self.invoke("optimize", self.root, "--target-free", "1")
        self.assertRegex(report["planId"], "^[0-9a-f]{64}$")
        self.plan_file.write_text(json.dumps(report))
        args = ["clean", self.root, "--optimization-plan", self.plan_file]
        preview = self.invoke(*args)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["planned"], [str(self.root / "__pycache__")])
        self.assertFalse((self.root / ".fixmem").exists())
        self.assertIn("--expect-plan", self.invoke(*args, "--apply", "--yes", status=2))
        self.assertIn("--yes", self.invoke(*args, "--apply", "--expect-plan", report["planId"], status=2))
        self.assertIn("mismatch", self.invoke(*args, "--apply", "--yes", "--expect-plan", "wrong", status=1))
        self.assertTrue((self.root / "__pycache__/state").exists())
        self.space.reset_mock()
        with patch.object(optimize, "select_candidates", side_effect=AssertionError):
            applied = self.invoke(*args, "--apply", "--yes", "--expect-plan", report["planId"])
        self.assertFalse(self.space.called)
        self.assertTrue(applied["passed"])
        self.assertEqual(applied["removed"], 1)
        self.assertEqual(applied["planId"], report["planId"])
        self.assertFalse((self.root / "__pycache__").exists())
        self.assertTrue((self.root / ".pytest_cache/state").is_file())
        receipt = json.loads(Path(applied["projects"][0]["receipt"]).read_text())
        self.assertEqual(receipt["planned"], ["__pycache__"])
        self.assertEqual(receipt["status"], "finished")
        self.assertEqual(receipt["planId"], report["planId"])
        self.assertIn("no longer eligible", self.invoke(*args, "--apply", "--yes",
                                                        "--expect-plan", report["planId"], status=1))

    def test_all_projects_are_checked_before_the_first_removal(self):
        first, second = self.project("a"), self.project("b")
        size = (first / "__pycache__/state").stat().st_blocks * 512
        report = optimize.optimize(self.root, target_free_bytes=size + 1)
        self.assertEqual({row["projectRoot"] for row in report["selected"]}, {str(first), str(second)})
        held = storage._CleanupLock(second)
        self.assertIsNone(held.acquire())
        try:
            with self.assertRaisesRegex(ValueError, "lock-held"):
                self.apply(report)
        finally:
            held.release()
        self.assertFalse((first / ".fixmem").exists())
        self.snapshot.return_value = ({str(second / "__pycache__/state")}, 0)
        with patch.object(storage, "_remove", side_effect=AssertionError), self.assertRaisesRegex(
                ValueError, "no longer eligible"):
            self.apply(report)
        self.snapshot.return_value = (set(), 0)
        (second / "__pycache__/state").write_text("modified!!")
        with patch.object(storage, "_remove", side_effect=AssertionError), self.assertRaisesRegex(
                ValueError, "selected operation changed"):
            self.apply(report)
        for folder in (first, second):
            self.assertTrue((folder / "__pycache__/state").exists())
            self.assertFalse((folder / ".fixmem").exists())

    def test_multiple_project_receipts_and_no_substitutions(self):
        one, two = self.project("one"), self.project("two")
        size = (one / "__pycache__/state").stat().st_blocks * 512
        report = optimize.optimize(self.root, target_free_bytes=2 * size)
        (one / ".pytest_cache/extra").write_text("new")
        self.project("three")
        self.snapshot.reset_mock()
        result = self.apply(report)
        self.assertEqual(result["removed"], 2)
        self.assertEqual(len(result["projects"]), 2)
        self.assertEqual(result["freed_owned_allocated_bytes"], 2 * size)
        self.assertEqual(self.snapshot.call_count, 1)
        self.assertTrue((self.root / "three/__pycache__").is_dir())
        for project in (one, two):
            self.assertFalse((project / "__pycache__").exists())
            self.assertTrue((project / ".pytest_cache").is_dir())

    def test_modified_manually_constructed_and_outside_rows_do_not_bypass_checks(self):
        self.project()
        plan = self.plan()
        for key, value in (("path", "../external"), ("absolutePath", str(self.top)),
                           ("projectRoot", str(self.top)), ("path", "unknown"), ("observation", None),
                           ("owned_allocated_bytes", -1), ("path", [])):
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(plan)
                changed["selected"][0][key] = value
                with self.assertRaisesRegex(ValueError, "mismatch"):
                    self.apply(changed)
                changed["planId"] = optimize.plan_id(changed)
                with self.assertRaises(ValueError):
                    self.apply(changed)
        duplicate = copy.deepcopy(plan)
        duplicate["selected"] *= 2
        duplicate["selectedCount"] = 2
        duplicate["planId"] = optimize.plan_id(duplicate)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.apply(duplicate)
        self.assertTrue((self.root / "__pycache__/state").is_file())

    def test_operator_options_and_image_roots_must_match(self):
        self.project(manual=True)
        images = self.top / "images"
        images.mkdir()
        options = dict(include_manual=True, allow_hidden_processes=True, max_depth=3, image_roots=[images])
        report = self.plan(**options)
        for key in options:
            with self.subTest(option=key), self.assertRaisesRegex(ValueError, "options changed"):
                self.apply(report, **{k: v for k, v in options.items() if k != key})
        self.assertTrue((self.root / "__pycache__").is_dir())
        self.assertTrue(self.apply(report, **options)["passed"])

    def test_incomplete_or_unachievable_plans_never_apply(self):
        self.project()
        with self.assertRaisesRegex(ValueError, "cannot achieve"):
            self.apply(optimize.optimize(self.root, target_free_bytes=10**14))
        with patch.object(storage, "cleanup_plan", return_value={"passed": False, "error": "failed"}):
            report = self.plan()
        self.assertFalse(report["complete"])
        with self.assertRaisesRegex(ValueError, "complete read-only"):
            self.apply(report)
        empty = optimize.optimize(self.root, target_free_bytes=0)
        self.assertEqual(self.apply(empty)["removed"], 0)
        self.assertFalse((self.root / ".fixmem").exists())

    def test_changed_mount_and_unverified_processes_fail_closed(self):
        self.project()
        plan = self.plan()
        previous = plan["targetFilesystem"]["mountId"]
        with patch.object(selection.mounts, "identity", return_value=(previous or 0) + 1), \
                self.assertRaisesRegex(ValueError, "filesystem changed"):
            self.apply(plan)
        self.snapshot.return_value = (set(), 1)
        with self.assertRaisesRegex(ValueError, "no longer eligible"):
            self.apply(plan)
        self.assertTrue((self.root / "__pycache__").exists())

    def test_inventory_costs_never_replace_live_verification(self):
        self.project()
        with open_inventory(index.build_index(self.root)) as snapshot:
            report = self.plan(inventory=snapshot)
        self.assertIn("inventoryGeneration", report["selected"][0])
        (self.root / "__pycache__/state").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.apply(report)
        self.assertTrue((self.root / "__pycache__/state").is_file())

    def test_nonregular_report_and_receipt_failure(self):
        self.project()
        plan = self.plan()
        args = ["clean", self.root, "--optimization-plan", self.plan_file,
                "--apply", "--yes", "--expect-plan", plan["planId"]]
        os.mkfifo(self.plan_file)
        self.assertIn("regular report", self.invoke(*args, status=1))
        with patch.object(storage, "_write_receipt", side_effect=OSError("disk full")):
            result = self.apply(plan)
        self.assertFalse(result["passed"])
        self.assertEqual(result["projects"][0]["status"], "receipt-failed")
        self.assertTrue((self.root / "__pycache__/state").exists())
