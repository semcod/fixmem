import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import accounting, audit, cachefile, cli, index, mounts, open_inventory, optimize, safety, storage


def rule(pattern, kind="directory", cleanup="after-success"):
    return {"pattern": pattern, "kind": kind, "disposition": "generated",
            "cleanup": cleanup, "reason": "Output of a trusted test"}


class AccountingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.a, self.b = self.root / "a", self.root / "b"
        self.outer = self.a / "__pycache__"
        self.inner = self.outer / "sub"
        self.inner.mkdir(parents=True)
        self.b_cache = self.b / "__pycache__"
        self.b_cache.mkdir(parents=True)
        self.shared = self.inner / "shared.pyc"
        self.shared.write_bytes(b"shared")
        os.link(self.shared, self.b_cache / "second.pyc")
        self.single = self.outer / "single.pyc"
        self.single.write_bytes(b"one")
        self.external = self.b_cache / "external.pyc"
        self.external.write_bytes(b"outside")
        os.link(self.external, self.root / "outside")
        cachefile.write_cache(self.a, [rule("__pycache__"), rule("__pycache__/sub"), rule("**/*.pyc", "file")])
        cachefile.write_cache(self.b, [rule("__pycache__"), rule("**/*.pyc", "file")])
        self.usage = {
            "files": 3, "logical_bytes": 16,
            "allocated_bytes": sum(x.stat().st_blocks * 512 for x in (self.shared, self.single, self.external)),
            "owned_allocated_bytes": self.single.stat().st_blocks * 512,
        }
        visible = patch.object(safety, "open_paths", return_value=(set(), 0))
        self.opened = visible.start()
        self.addCleanup(visible.stop)

    def test_workspace_measurement_and_plan_visit_each_outer_root_once(self):
        for action in (storage.scan_workspace, storage.cleanup_workspace_plan):
            with patch.object(accounting, "live_files", wraps=accounting.live_files) as visit:
                result = action(self.root)
            self.assertTrue(result["passed"], result)
            self.assertEqual(visit.call_count, 2)
            self.assertEqual({call.args[0] for call in visit.call_args_list}, {self.outer, self.b_cache})
            self.assertEqual({key: result["totals"][key] for key in self.usage}, self.usage)
            projects = {Path(p["root"]).name: p for p in result["projects"]}
            self.assertEqual(projects["a"]["totals"]["logical_bytes"], 9)
            self.assertEqual(projects["b"]["totals"]["logical_bytes"], 13)
            if "planId" in result:
                self.assertEqual(result["totals"]["matches"], 2)
                self.assertEqual(result["potential_owned_allocated_bytes"], self.usage["owned_allocated_bytes"])
            else:
                self.assertEqual(result["totals"]["matches"], 7)
                sizes = {item["path"]: item["logical_bytes"] for item in projects["a"]["entries"]}
                self.assertEqual(sizes["__pycache__/sub"], 6)
                self.assertEqual(sizes["__pycache__/sub/shared.pyc"], 6)
                self.assertEqual(sizes["__pycache__"], 9)

    def test_shared_inodes_inside_one_target_and_outside_links(self):
        os.link(self.shared, self.inner / "alias.pyc")
        scan = storage.scan_project(self.a)
        self.assertEqual(scan["totals"]["logical_bytes"], 9)
        self.assertEqual(scan["totals"]["files"], 2)
        self.assertEqual(scan["totals"]["owned_allocated_bytes"], self.usage["owned_allocated_bytes"])
        self.assertEqual(storage.measure_path(self.outer)["logical_bytes"], 15)
        self.assertEqual(storage.measure_path(self.inner)["owned_allocated_bytes"], 0)

    def test_manual_entries_keep_sizes_but_do_not_inflate_selected_totals(self):
        cachefile.write_cache(self.a, [rule("__pycache__", cleanup="manual")], force=True)
        report = storage.cleanup_plan(self.a)
        self.assertEqual(report["skipped"][0]["logical_bytes"], 9)
        self.assertEqual(report["totals"]["files"], 0)
        self.assertEqual(report["potential_owned_allocated_bytes"], 0)

    def test_nested_projects_share_one_range_and_keep_local_subtotals(self):
        cachefile.write_cache(self.root, [rule("a/__pycache__")])
        with patch.object(accounting, "live_files", wraps=accounting.live_files) as visit:
            report = storage.scan_workspace(self.root, include_nested=True)
        self.assertEqual(visit.call_count, 2)
        self.assertEqual(report["projectCount"], 3)
        self.assertEqual(report["totals"]["logical_bytes"], 16)
        self.assertEqual(report["projects"][0]["totals"]["logical_bytes"], 9)
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(cli.main(["scan", str(self.root), "--include-nested", "--json"]), 0)
        self.assertEqual(json.loads(stream.getvalue()), report)

    def test_live_and_indexed_usage_and_plan_id_agree(self):
        scan = index.build_index(self.root)
        live = storage.cleanup_workspace_plan(self.root)
        measured = storage.scan_workspace(self.root)
        with open_inventory(scan) as inventory, patch.object(accounting, "live_files", side_effect=AssertionError):
            cached = storage.cleanup_workspace_plan(self.root, inventory=inventory)
            indexed = storage.scan_workspace(self.root, inventory=inventory)
        self.assertEqual(live["planId"], cached["planId"])
        self.assertEqual(live["totals"], cached["totals"])
        self.assertEqual(measured["totals"], indexed["totals"])
        for left, right in zip(live["projects"], cached["projects"]):
            self.assertEqual(left["planId"], right["planId"])
            self.assertTrue(all(c["inventoryGeneration"] == scan["generation"] for c in right["candidates"]))

    def test_workspace_audit_deduplicates_project_overlaps(self):
        for path in (self.root, self.a, self.b):
            cachefile.write_cache(path, [], force=True)
        with patch.object(accounting, "live_files", wraps=accounting.live_files) as visit:
            report = audit.audit_workspace(self.root, recursive=True, include_nested=True)
        self.assertEqual(visit.call_count, 2)
        self.assertEqual(report["summary"]["undeclaredUsage"], self.usage)
        self.assertEqual(report["summary"]["undeclaredOwnedAllocatedBytes"], self.usage["owned_allocated_bytes"])

    def test_optimizer_shares_snapshot_and_accounts_per_mount(self):
        table = {"/": 1, str(self.a): 99}
        with patch.object(mounts, "snapshot", return_value=table):
            report = optimize.optimize(self.root, target_free_bytes=10**18)
        self.assertEqual(self.opened.call_count, 1)
        self.assertEqual(report["targetFilesystem"]["mountId"], 1)
        self.assertEqual(report["selectedReclaimBytes"], 0)
        self.assertEqual(report["otherFilesystems"], [{
            "device": self.a.stat().st_dev, "mountId": 99,
            "candidates": 1, "reclaimBytes": self.usage["owned_allocated_bytes"],
        }])
        self.assertFalse(report["targetAchieved"])
        self.assertIn("other mounts", report["warnings"][-1])

    def test_file_measurement_does_not_follow_links_or_read_their_destinations(self):
        folder = self.a / "outputs"
        folder.mkdir()
        (folder / "link").symlink_to(self.b_cache, target_is_directory=True)
        self.assertEqual(storage.measure_path(folder)["files"], 0)
        self.assertEqual(storage.measure_path(folder / "link/external.pyc")["files"], 0)

    def test_synthetic_bind_aliases_deduplicate_single_link_inodes(self):
        stat = self.single.stat()
        def bind_view(path):
            yield str(path / "single.pyc"), 3, stat.st_blocks * 512, 1, stat.st_dev, stat.st_ino
        with patch.object(mounts, "snapshot", return_value={"/": 1, str(self.b): 2}), \
                patch.object(accounting, "live_files", side_effect=bind_view):
            report = accounting.measure({self.a: [self.outer], self.b: [self.b_cache]})
        self.assertEqual(report.total.files, 1)
        self.assertEqual(report.total.owned_allocated_bytes, stat.st_blocks * 512)
        self.assertEqual(report.projects[self.b].files, 1)

    def test_same_device_bind_inside_tree_blocks_plan_and_both_removal_paths(self):
        cachefile.write_cache(self.a, [rule("__pycache__")], force=True)
        planned = storage.cleanup_plan(self.a)["candidates"][0]
        table = {"/": 1, str(self.inner): 42}
        with patch.object(mounts, "snapshot", return_value=table):
            plan = storage.cleanup_plan(self.a)
            self.assertFalse(plan["candidates"])
            self.assertEqual(plan["skipped"][0]["reason"], "foreign-mount")
            for capable in (True, False):
                with patch.object(storage, "_HAS_DIR_FD", capable):
                    self.assertEqual(storage._remove(self.a, planned), "foreign-mount")
        self.assertTrue(self.single.is_file())
        self.assertTrue(self.shared.is_file())

    def test_workspace_measurement_failure_blocks_all_removals(self):
        def inaccessible(path):
            raise PermissionError("test measurement unavailable")
        with patch.object(accounting, "live_files", side_effect=inaccessible):
            scan = storage.scan_workspace(self.root)
            plan = storage.cleanup_workspace_plan(self.root)
            with patch.object(storage, "apply_cleanup", side_effect=AssertionError):
                result = storage.apply_workspace_cleanup(self.root, confirmed=True)
        self.assertFalse(scan["passed"])
        self.assertFalse(plan["passed"])
        self.assertFalse(any(item["candidates"] for item in plan["projects"]))
        self.assertEqual(result["status"], "incomplete-plan")
        self.assertEqual(result["removed"], 0)
        self.assertEqual(self.single.read_bytes(), b"one")

    def test_parent_rules_cannot_override_nested_declarations(self):
        cachefile.write_cache(self.root, [rule("a/__pycache__")])
        cachefile.write_cache(self.a, [dict(rule("__pycache__"), disposition="protected", cleanup="never")],
                              force=True)
        report = storage.cleanup_plan(self.root, include_manual=True)
        self.assertFalse(report["candidates"])
        self.assertEqual(report["skipped"][0]["reason"], "nested-declaration")
        self.assertEqual(self.single.read_bytes(), b"one")
