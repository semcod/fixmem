import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import cli, optimize, safety, storage  # noqa: E402


class OptimizeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        visible = mock.patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def project(self):
        (self.root / ".pytest_cache").mkdir()
        (self.root / ".pytest_cache" / "state").write_bytes(b"x" * 2048)
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "mod.pyc").write_bytes(b"x" * 2048)
        build = self.root / "build"
        build.mkdir()
        (build / "artifact").write_bytes(b"x" * 2048)
        (self.root / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1",
            "entries": [
                {"pattern": ".pytest_cache", "kind": "directory", "disposition": "generated",
                 "cleanup": "after-success", "reason": "pytest cache"},
                {"pattern": "**/__pycache__", "kind": "directory", "disposition": "generated",
                 "cleanup": "after-success", "reason": "bytecode"},
                {"pattern": "build", "kind": "directory", "disposition": "generated",
                 "cleanup": "manual", "reason": "build output"},
            ],
        }) + "\n")

    def test_hidden_processes_need_an_acknowledgement(self):
        self.project()
        target = shutil.disk_usage(self.root).free * 2
        with mock.patch.object(safety, "open_paths", return_value=(set(), 2)):
            blocked = optimize.optimize(self.root, target_free_bytes=target)
            allowed = optimize.optimize(self.root, target_free_bytes=target, allow_hidden_processes=True)
        self.assertEqual(blocked["candidatesConsidered"], 0)
        self.assertIn("cleanup is blocked", blocked["warnings"][0])
        self.assertEqual({item["path"] for item in allowed["selected"]}, {".pytest_cache", "__pycache__"})

    def test_command_passes_the_acknowledgement_and_image_roots(self):
        with mock.patch.object(storage, "discover_projects", return_value=[self.root]), \
                mock.patch.object(storage, "cleanup_plan", return_value={"passed": True}) as plan, \
                mock.patch("builtins.print"):
            cli.main(["optimize", str(self.root), "--target-free", "1", "--allow-unverified-open-files",
                      "--image-root", str(self.root)])
        plan.assert_called_once_with(self.root, include_manual=False, image_roots=[self.root],
                                     allow_hidden_processes=True)

    def test_parse_size(self):
        self.assertEqual(optimize.parse_size("30GiB"), 30 * 1024 ** 3)
        self.assertEqual(optimize.parse_size("1.5MiB"), int(1.5 * 1024 ** 2))
        self.assertEqual(optimize.parse_size("1000"), 1000)
        with self.assertRaises(ValueError):
            optimize.parse_size("many")

    def test_select_candidates_min_cost_and_largest(self):
        candidates = [
            {"path": "a", "absolutePath": "/a", "reclaimBytes": 10, "regenerationCostSeconds": 100},
            {"path": "b", "absolutePath": "/b", "reclaimBytes": 8, "regenerationCostSeconds": 1},
            {"path": "c", "absolutePath": "/c", "reclaimBytes": 100, "regenerationCostSeconds": 1000},
        ]
        selected, achieved = optimize.select_candidates(candidates, 8, "min-regeneration-cost")
        self.assertTrue(achieved)
        self.assertEqual([item["path"] for item in selected], ["b"])
        selected, _ = optimize.select_candidates(candidates, 10, "min-regeneration-cost")
        self.assertEqual([item["path"] for item in selected], ["a"])
        selected, _ = optimize.select_candidates(candidates, 10, "largest-first")
        self.assertEqual([item["path"] for item in selected], ["c"])

    def test_minimum_cost_keeps_submicrosecond_order_and_handles_repeated_costs(self):
        def candidate(path, size, seconds):
            return {"absolutePath": path, "reclaimBytes": size, "regenerationCostSeconds": seconds}
        rows = [candidate("expensive", 1, 0.1000004), candidate("cheap", 1, 0.1000001)]
        selected, achieved = optimize.select_candidates(rows, 1)
        self.assertTrue(achieved)
        self.assertEqual([item["absolutePath"] for item in selected], ["cheap"])
        rows = [candidate("a", 70, 3), candidate("b", 45, 2), candidate("c", 55, 2.6)]
        rows.extend(candidate(str(i), 1, 50) for i in range(220))
        selected, achieved = optimize.select_candidates(rows, 100)
        self.assertTrue(achieved)
        self.assertEqual([item["absolutePath"] for item in selected], ["b", "c"])

    def test_cost_frontier_agrees_with_an_exhaustive_small_search(self):
        rng = random.Random(308)
        for case in range(50):
            rows = [{"absolutePath": str(i), "reclaimBytes": rng.randint(1, 200),
                     "regenerationCostSeconds": rng.randint(1, 900) / 1000}
                    for i in range(9)]
            needed = rng.randint(1, sum(row["reclaimBytes"] for row in rows))
            chosen, achieved, method = optimize._choose(rows, needed, "min-regeneration-cost")
            self.assertTrue(achieved)
            self.assertEqual(method, "minimum-cost")
            self.assertGreaterEqual(sum(row["reclaimBytes"] for row in chosen), needed)
            subsets = ([row for i, row in enumerate(rows) if mask & (1 << i)] for mask in range(1 << len(rows)))
            minimum = min(sum(row["regenerationCostSeconds"] for row in group) for group in subsets
                          if sum(row["reclaimBytes"] for row in group) >= needed)
            self.assertAlmostEqual(sum(row["regenerationCostSeconds"] for row in chosen), minimum, msg=str(case))

    def test_large_fallback_is_identified_and_drops_unnecessary_selections(self):
        rows = [{"absolutePath": str(i), "reclaimBytes": 1, "regenerationCostSeconds": 1}
                for i in range(4097)]
        chosen, achieved, method = optimize._choose(rows, 1, "min-regeneration-cost")
        self.assertTrue(achieved)
        self.assertEqual(method, "bounded-greedy")
        self.assertEqual(len(chosen), 1)

    def test_optimize_is_dry_run_and_respects_manual(self):
        self.project()
        plan = storage.cleanup_plan(self.root)
        free = shutil.disk_usage(self.root).free
        target = free + 4096
        report = optimize.optimize(self.root, target_free_bytes=target)
        self.assertEqual(report["schema"], "fixmem.optimize-plan/v1")
        self.assertTrue(report["dryRun"])
        self.assertTrue(report["readOnly"])
        self.assertTrue(report["targetAchieved"])
        self.assertGreaterEqual(report["selectedReclaimBytes"], report["neededBytes"])
        self.assertNotIn("build", {item["path"] for item in report["selected"]})
        self.assertTrue((self.root / "build" / "artifact").exists())
        self.assertTrue((self.root / ".pytest_cache" / "state").exists())
        self.assertTrue((self.root / "__pycache__" / "mod.pyc").exists())
        all_paths = {item["path"] for item in optimize._candidates(self.root, max_depth=4, include_manual=True)[0]}
        self.assertIn("build", all_paths)
        self.assertGreater(plan["potential_owned_allocated_bytes"], 0)

    def test_cli_optimize(self):
        self.project()
        env = {"PYTHONPATH": str(ROOT / "src")}
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "optimize", str(self.root),
             "--target-free", "1GiB", "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "fixmem.optimize-plan/v1")
        self.assertTrue(payload["dryRun"])
        impossible = subprocess.run(
            [sys.executable, "-m", "fixmem", "optimize", str(self.root),
             "--target-free", "999TiB", "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(impossible.returncode, 1, impossible.stdout + impossible.stderr)
        self.assertFalse(json.loads(impossible.stdout)["targetAchieved"])


if __name__ == "__main__":
    unittest.main()
