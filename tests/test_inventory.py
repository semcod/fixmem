import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, diagnostics, index, optimize, safety, storage
from fixmem.inventory import open_inventory


class InventoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.cache = self.root / ".pytest_cache"
        self.cache.mkdir()
        (self.cache / "state").write_bytes(b"sample")

    def test_shared_measurements(self):
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__/x.pyc").write_bytes(b"bytecode")
        cachefile.write_cache(self.root, [{
            "pattern": "__pycache__", "kind": "directory", "disposition": "generated",
            "cleanup": "after-success", "reason": "test",
        }])
        report = index.build_index(self.root)
        with open_inventory(report) as inventory, patch.object(
            storage, "measure_path", side_effect=AssertionError("unexpected live size scan")
        ), patch.object(safety, "open_paths", return_value=(set(), 0)):
            candidate = audit.audit_project(self.root, inventory=inventory)["undeclared"][0]
            self.assertEqual(candidate["logical_bytes"], 6)
            classified = diagnostics.classify_path(self.cache, inventory=inventory)
            self.assertEqual(classified["inventoryGeneration"], report["generation"])
            coverage = diagnostics.cache_coverage(self.root, inventory=inventory)
            self.assertEqual(coverage["projects"][0]["declared"], 1)
            plan = optimize.optimize(self.root, target_free_bytes=10**18, inventory=inventory)
            self.assertEqual(plan["selected"][0]["inventoryGeneration"], report["generation"])

    def test_superseded_incomplete_and_modified(self):
        report = index.build_index(self.root)
        (self.cache / "more").touch()
        with open_inventory(report) as inventory:
            self.assertIsNone(inventory.measure(self.cache))
        stopped = index.build_index(self.root, max_files=0)
        for invalid in (report, stopped, dict(stopped, complete=True)):
            with self.assertRaises(ValueError), open_inventory(invalid):
                self.fail("unexpected inventory")

    def test_cross_project_inode_deduplication(self):
        other = self.root / "other"
        other.mkdir()
        os.link(self.cache / "state", other / "copy")
        with open_inventory(index.build_index(self.root)) as inventory:
            self.assertEqual(inventory.unique_usage(), {
                "unique_files": 1, "logical_bytes": 6,
                "allocated_bytes": (other / "copy").stat().st_blocks * 512,
            })
            self.assertEqual(inventory.measure(self.cache)["owned_allocated_bytes"], 0)
