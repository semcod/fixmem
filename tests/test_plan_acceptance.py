"""Acceptance checks for approval, grouped preflight and crash receipts."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from fixmem import cachefile, cli, safety, storage


@unittest.skipUnless(storage._HAS_DIR_FD, "descriptor-relative cleanup required")
class PlanAcceptanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name).resolve()
        self.root = self.project("one")
        visible = patch.object(safety, "open_paths", return_value=(set(), 0))
        self.opened = visible.start()
        self.addCleanup(visible.stop)

    def project(self, name):
        root = self.workspace / name
        entries = []
        for output in ("first", "second"):
            (root / output).mkdir(parents=True)
            (root / output / "payload").write_text("fixture")
            entries.append({"pattern": output, "kind": "directory", "disposition": "generated",
                            "cleanup": "after-success", "reason": "disposable test output"})
        cachefile.write_cache(root, entries)
        return root

    def unchanged(self, *projects):
        for project in projects:
            for output in ("first", "second"):
                self.assertEqual((project / output / "payload").read_text(), "fixture")

    def intervene(self, action):
        write = storage._write_receipt

        def intervene_once(path, receipt):
            write(path, receipt)
            if receipt["status"] == "started" and receipt["root"] == str(self.root):
                action()

        return patch.object(storage, "_write_receipt", side_effect=intervene_once)

    def test_receipt_io_cannot_hide_a_new_open_file_in_a_later_project(self):
        other = self.project("two")
        planned = storage.cleanup_workspace_plan(self.workspace, allow_hidden_processes=True)

        def opened():
            self.opened.return_value = ({str(other / "second/payload")}, 1)

        with self.intervene(opened), patch("fixmem.event_commands.approved") as approved:
            result = storage.apply_workspace_cleanup(self.workspace, confirmed=True,
                                                     allow_hidden_processes=True, expected_plan_id=planned["planId"])
        self.assertEqual(result["removed"], 0)
        self.unchanged(self.root, other)
        approved.assert_not_called()
        self.assertEqual(result["projects"][-1]["failed"][0], {"path": "second", "error": "open-by-process"})

    def test_caller_supplied_snapshot_cannot_waive_process_visibility(self):
        expected = storage.cleanup_plan(self.root)["planId"]
        self.opened.return_value = (set(), 1)
        receipt = storage.apply_cleanup(self.root, confirmed=True, process_snapshot=(set(), 0),
                                        expected_plan_id=expected)
        self.assertEqual(receipt["removed"], [])
        self.assertEqual(receipt["failed"][0]["error"], "open-files-unverified")
        self.unchanged(self.root)

    def test_new_compose_bind_blocks_the_whole_group_before_removal(self):
        expected = storage.cleanup_plan(self.root)["planId"]

        def protect():
            (self.root / "compose.yaml").write_text("services:\n  web:\n    volumes:\n      - ./second:/data\n")

        with self.intervene(protect):
            result = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected)
        self.assertEqual(result["removed"], [])
        self.assertEqual(result["failed"][0], {"path": "second", "error": "compose-bind"})
        self.unchanged(self.root)

    @unittest.skipUnless(shutil.which("git"), "requires a disposable git repository")
    def test_git_tracking_changed_during_receipt_io_cannot_reuse_old_listing(self):
        env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "--quiet", "--template="], cwd=self.root, env=env, check=True)
        listing = safety.GitIndex()
        expected = storage.cleanup_plan(self.root, git_index=listing)["planId"]

        def track():
            subprocess.run(["git", "add", "-f", "second/payload"], cwd=self.root, env=env, check=True)

        with self.intervene(track):
            result = storage.apply_cleanup(self.root, confirmed=True, git_index=listing,
                                           expected_plan_id=expected)
        self.assertEqual(result["removed"], [])
        self.assertEqual(result["failed"][0], {"path": "second", "error": "git-tracked"})
        self.unchanged(self.root)

    def test_changed_later_tree_aborts_before_starting_first_target(self):
        expected = storage.cleanup_plan(self.root)["planId"]
        payload = self.root / "second/payload"
        with self.intervene(lambda: payload.write_text("changed")):
            result = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected)
        self.assertEqual(result["removed"], [])
        self.assertEqual(result["status"], "plan-mismatch")
        self.assertEqual(result["failed"][0]["path"], "second")
        self.assertEqual((self.root / "first/payload").read_text(), "fixture")
        self.assertEqual(payload.read_text(), "changed")

    def test_cli_requires_reviewed_id_even_with_yes(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli.main(["clean", str(self.root), "--apply", "--yes", "--json"])
        self.assertEqual(code, 2)
        self.assertIn("--expect-plan", stdout.getvalue())
        self.unchanged(self.root)

    def test_policy_is_bound_even_if_paths_are_identical(self):
        plan = storage.cleanup_plan(self.root)
        self.assertEqual(len(plan["candidates"]), 2)
        for policy in ({"allow_hidden_processes": True}, {"include_manual": True},
                       {"image_roots": [self.workspace]}):
            with self.subTest(policy=policy):
                self.assertNotEqual(storage.cleanup_plan(self.root, **policy)["planId"], plan["planId"])
        first = storage.cleanup_workspace_plan(self.workspace, max_depth=2)
        second = storage.cleanup_workspace_plan(self.workspace, max_depth=3)
        self.assertNotEqual(first["planId"], second["planId"])
        self.unchanged(self.root)

    def test_declared_bytes_are_bound_even_if_paths_are_identical(self):
        plan = storage.cleanup_plan(self.root)
        declaration = self.root / ".cache"
        declaration.write_text(declaration.read_text() + "\n")
        receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=plan["planId"])
        self.assertEqual(receipt["status"], "plan-mismatch")
        self.unchanged(self.root)

    def test_api_also_requires_an_exact_id(self):
        project = storage.apply_cleanup(self.root, confirmed=True)
        workspace = storage.apply_workspace_cleanup(self.workspace, confirmed=True)
        for result in (project, workspace):
            self.assertEqual(result["status"], "plan-mismatch")
            self.assertFalse(result["passed"])
        self.unchanged(self.root)

    def test_no_project_touched_when_last_one_locked_for_manifest_update(self):
        last = self.project("two")
        expected = storage.cleanup_workspace_plan(self.workspace)["planId"]
        with cachefile.declaration_lock(last):
            receipt = storage.apply_workspace_cleanup(self.workspace, confirmed=True, expected_plan_id=expected)
        self.assertEqual(receipt["status"], "locked")
        self.assertEqual(receipt["removed"], 0)
        self.unchanged(self.root, last)

    def test_group_preflights_every_initial_receipt(self):
        last = self.project("two")
        expected = storage.cleanup_workspace_plan(self.workspace)["planId"]
        write = storage._write_receipt

        def no_space(path, receipt):
            if path.is_relative_to(last):
                raise OSError(28, "fixture full")
            return write(path, receipt)

        with patch.dict(os.environ, {"FIXMEM_EMERGENCY_DIR": ""}), \
                patch.object(storage, "_write_receipt", side_effect=no_space):
            receipt = storage.apply_workspace_cleanup(self.workspace, confirmed=True, expected_plan_id=expected)
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["removed"], 0)
        self.unchanged(self.root, last)

    def test_sigkill_after_first_removal_leaves_a_durable_progress_record(self):
        child = """
import os, signal, sys
from pathlib import Path
from fixmem import storage
root = Path(sys.argv[1])
remove = storage._remove
def crash(root, item, updates):
    if item["path"] == "second":
        os.kill(os.getpid(), signal.SIGKILL)
    return remove(root, item, updates)
storage._remove = crash
storage.apply_cleanup(root, confirmed=True, expected_plan_id=sys.argv[2], allow_hidden_processes=True)
"""
        expected = storage.cleanup_plan(self.root, allow_hidden_processes=True)["planId"]
        result = subprocess.run([sys.executable, "-c", child, str(self.root), expected],
                                env={"PYTHONPATH": str(SRC)}, timeout=10)
        self.assertLess(result.returncode, 0)
        self.assertFalse((self.root / "first").exists())
        self.assertTrue((self.root / "second" / "payload").is_file())
        path, = (self.root / ".fixmem/receipts").glob("*.json")
        receipt = json.loads(path.read_text())
        self.assertEqual(receipt["status"], "started")
        self.assertTrue(receipt["receiptWritten"])
        progress = json.loads(Path(receipt["progressFile"]).read_text())
        self.assertEqual(progress["planId"], expected)
        self.assertEqual(receipt["planned"][:progress["completedCount"]], ["first"])
        self.assertEqual(progress["activePath"], "second")

    def test_progress_write_failure_stops_before_next_operation(self):
        from fixmem import receipts
        expected = storage.cleanup_plan(self.root)["planId"]
        write = receipts.atomic_write

        def no_space(path, text):
            if json.loads(text)["activePath"] == "second":
                raise OSError(28, "disk full")
            return write(path, text)

        with patch.object(receipts, "atomic_write", side_effect=no_space):
            result = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected)
        self.assertFalse(result["passed"])
        self.assertEqual([row["path"] for row in result["removed"]], ["first"])
        self.assertIn("progress not written", result["failed"][0]["error"])
        self.assertTrue((self.root / "second/payload").exists())
        self.assertEqual(json.loads(Path(result["receipt"]).read_text()), result)

    def test_manifest_replaced_by_editor_during_preflight(self):
        expected = storage.cleanup_plan(self.root)["planId"]
        write = storage._write_receipt

        def edit(path, receipt):
            if receipt["status"] == "started":
                target = self.root / ".cache"
                target.write_text(target.read_text() + "\n")
            return write(path, receipt)

        with patch.object(storage, "_write_receipt", side_effect=edit):
            result = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected)
        self.assertEqual(result["status"], "plan-mismatch")
        self.unchanged(self.root)

    def test_external_editor_protects_later_output_while_first_is_processed(self):
        expected = storage.cleanup_plan(self.root)["planId"]
        remove = storage._remove

        def editor(root, item, updates):
            problem = remove(root, item, updates)
            if item["path"] == "first":
                manifest = cachefile.load_cache(root)
                manifest["entries"][1].update(disposition="protected", cleanup="never")
                (root / ".cache").write_text(json.dumps(manifest) + "\n")
            return problem

        with patch.object(storage, "_remove", side_effect=editor):
            receipt = storage.apply_cleanup(self.root, confirmed=True, expected_plan_id=expected)
        self.assertFalse(receipt["passed"])
        self.assertEqual([row["path"] for row in receipt["removed"]], ["first"])
        self.assertIn("declaration changed", receipt["failed"][0]["error"])
        self.assertEqual((self.root / "second/payload").read_text(), "fixture")

    def test_real_free_change_is_separate_from_estimate(self):
        usage = type("Usage", (), {})
        before, after = usage(), usage()
        before.free, after.free = 8192, 4096
        with patch.object(storage.shutil, "disk_usage", side_effect=[before, after]):
            receipt = storage.apply_cleanup(self.root, confirmed=True,
                                            expected_plan_id=storage.cleanup_plan(self.root)["planId"])
        self.assertTrue(receipt["passed"])
        self.assertEqual(receipt["observedFreeDeltaBytes"], -4096)
        self.assertGreater(receipt["freed_owned_allocated_bytes"], 0)
        self.assertEqual(json.loads(Path(receipt["receipt"]).read_text()), receipt)
