import io
import json
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cachefile, cli, correlation, diagnostics, optimize, regeneration, repro, safety


class RegenerationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        entries = []
        for name in (".pytest_cache", "__pycache__"):
            directory = self.project / name
            directory.mkdir()
            (directory / "state").write_text("data")
            entries.append({"pattern": name, "kind": "directory", "disposition": "generated",
                            "cleanup": "after-success", "reason": "test"})
        cachefile.write_cache(self.project, entries)
        self.command = [sys.executable, "-c", (
            "from pathlib import Path; p=Path('.pytest_cache'); p.mkdir(); "
            "(p/'state').write_text('data')"
        )]
        visible = patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def verify(self):
        return repro.run_repro(self.project, [".pytest_cache"], self.command)

    def plan(self, *reports):
        with patch.object(optimize.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            return optimize.optimize(self.project, target_free_bytes=1, repro_reports=reports)

    def test_cli_measures_single_path_without_rerunning_command(self):
        self.assertEqual(self.plan()["selected"][0]["path"], "__pycache__")
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(["repro", "--remove", ".pytest_cache", "--json",
                               str(self.project), "--", *self.command])
        self.assertEqual(result, 0)
        sample = json.loads(output.getvalue())
        self.assertTrue(sample["contentVerified"])
        self.assertGreater(sample["durationSeconds"], 0)
        report = self.root / "report.json"
        report.write_text(output.getvalue())
        with patch.object(optimize.shutil, "disk_usage", return_value=SimpleNamespace(free=0)), \
                patch.object(repro, "run_repro", side_effect=AssertionError), \
                redirect_stdout(io.StringIO()) as output:
            result = cli.main(["optimize", str(self.project), "--target-free", "1",
                               "--repro-report", str(report), "--json"])
        self.assertEqual(result, 0)
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["measuredCandidates"], 1)
        self.assertEqual(plan["estimatedRegenerationSeconds"], sample["durationSeconds"])
        self.assertEqual(plan["selected"][0]["path"], ".pytest_cache")
        self.assertEqual(plan["selected"][0]["regenerationCostSource"], "measured")
        self.assertNotIn("command", plan["selected"][0])
        self.assertEqual((self.project / ".pytest_cache/state").read_text(), "data")

    def test_time_cpu_io_and_uncertainty_are_bound_to_matching_reports(self):
        sample = self.verify()
        self.assertRegex(sample["verifiedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        usage = sample["workerUsage"]
        self.assertGreater(usage["cpuSeconds"], 0)
        self.assertGreaterEqual(usage["inputBlocks"], 0)
        self.assertGreaterEqual(usage["outputBlocks"], 0)
        plan = self.plan(*(dict(sample, durationSeconds=t) for t in (0.25, 0.125, 0.75)))
        measured = plan["selected"][0]
        self.assertEqual(measured["regenerationVerifiedAt"], sample["verifiedAt"])
        self.assertEqual(measured["regenerationCpuSeconds"], usage["cpuSeconds"])
        self.assertEqual(measured["regenerationIoBlocks"],
                         {"input": usage["inputBlocks"], "output": usage["outputBlocks"]})
        self.assertEqual(measured["regenerationCostRangeSeconds"], {"min": 0.125, "max": 0.75})
        self.assertTrue(measured["regenerationSourceAvailable"])
        self.assertEqual(plan["selectionMethod"], "minimum-cost")
        self.assertFalse(plan["automaticCleanup"])

    def test_invalid_optional_resource_metadata_is_ignored(self):
        report = self.verify()
        report["verifiedAt"] = "invalid"
        report["workerUsage"] = {"cpuSeconds": float("inf"), "inputBlocks": -1, "outputBlocks": False}
        timing = self.plan(report)["selected"][0]
        self.assertIsNone(timing["regenerationCpuSeconds"])
        self.assertIsNone(timing["regenerationIoBlocks"])
        self.assertIsNone(timing["regenerationVerifiedAt"])

    def test_median_and_subsecond_order(self):
        report = self.verify()
        plan = self.plan(*(dict(report, durationSeconds=t) for t in (0.25, 50.0, 0.125)))
        self.assertEqual(plan["estimatedRegenerationSeconds"], 0.25)
        self.assertEqual(plan["selected"][0]["regenerationSamples"], 3)
        rows = [{"absolutePath": name, "regenerationCostSeconds": cost, "reclaimBytes": 1}
                for name, cost in (("slow", 0.9), ("fast", 0.1))]
        selected, achieved = optimize.select_candidates(rows, 1)
        self.assertTrue(achieved)
        self.assertEqual(selected[0]["absolutePath"], "fast")

    def test_changed_bytes_and_invalid_reports_never_override_heuristics(self):
        report = self.verify()
        for fields in ({"root": str(self.root)}, {"contentVerified": False}, {"timedOut": True},
                       {"exitCode": 1}, {"removePaths": [".pytest_cache", "other"]},
                       {"removed": []}, {"durationSeconds": float("nan")}, {"durationSeconds": -1},
                       {"durationSeconds": True}, {"durationSeconds": 10**400}, {"passed": False}):
            with self.subTest(fields=fields):
                plan = self.plan(dict(report, **fields))
                self.assertEqual(plan["measuredCandidates"], 0)
                self.assertTrue(plan["warnings"])
        (self.project / ".pytest_cache/state").write_text("edit")
        self.assertEqual(self.plan(report)["measuredCandidates"], 0)

    def test_empty_directory_and_wrong_content_are_not_verified(self):
        for source in ("from pathlib import Path; Path('.pytest_cache').mkdir()",
                       self.command[-1].replace("'data'", "'edit'")):
            report = repro.run_repro(self.project, [".pytest_cache"], [sys.executable, "-c", source])
            self.assertTrue(report["allRegenerated"])
            self.assertEqual(report["outputChecks"], [
                {"path": ".pytest_cache", "status": "different", "contentSha256": None}
            ])
            self.assertFalse(report["passed"])
            self.assertFalse(report["contentVerified"])
            self.assertIsNone(report["contentSha256"])
            self.assertEqual(self.plan(report)["measuredCandidates"], 0)

    def test_identical_empty_outputs_are_not_proof_even_in_a_group(self):
        for path, code in (("blank", "p.touch()"), ("folder", "p.mkdir()"),
                           ("tree", "p.mkdir(); (p / 'marker').touch()")):
            with self.subTest(path=path):
                p = self.project / path
                if path == "blank":
                    p.touch()
                else:
                    p.mkdir()
                    if path == "tree":
                        (p / "marker").touch()
                for targets in ([path], [".pytest_cache", path]):
                    script = self.command[-1] if len(targets) > 1 else "from pathlib import Path"
                    command = [*self.command[:-1], script + f"; p=Path({path!r}); {code}"]
                    result = repro.run_repro(self.project, targets, command)
                    self.assertEqual(result["exitCode"], 0, result["stderr"])
                    self.assertTrue(result["allRegenerated"])
                    self.assertFalse(result["contentVerified"])
                    self.assertFalse(result["passed"])
                    self.assertEqual(result["outputChecks"][-1]["status"], "empty")
                    self.assertFalse(correlation.correlate(self.project, [result]).paths)
                with self.assertRaisesRegex(ValueError, "empty"):
                    regeneration.project_fingerprint(self.project, path)

    def test_legacy_empty_digest_cannot_verify_a_current_empty_output(self):
        (self.project / ".pytest_cache/state").write_bytes(b"")
        command = [*self.command[:-1], self.command[-1].replace("'data'", "''")]
        legacy = repro.run_repro(self.project, [".pytest_cache"], command)
        digest = regeneration.fingerprint(self.project / ".pytest_cache")
        legacy.update(passed=True, contentVerified=True, contentSha256=digest)
        legacy.pop("outputChecks")
        self.assertFalse(correlation.correlate(self.project, [legacy]).paths)
        self.assertEqual(self.plan(legacy)["measuredCandidates"], 0)

    def test_host_canary_and_host_loopback_stay_outside_the_worker(self):
        sentinel = self.root / "host-control"
        sentinel.write_text("unchanged")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            code = self.command[-1] + f"""
import socket
host = Path({str(sentinel)!r})
for action in (host.read_bytes, lambda: host.write_text('change')):
    try:
        action()
    except OSError:
        continue
    raise SystemExit('worker reached host control file')
with socket.socket() as client:
    client.settimeout(1)
    assert client.connect_ex({listener.getsockname()!r}) != 0
"""
            result = repro.run_repro(self.project, [".pytest_cache"], [sys.executable, "-c", code])
        self.assertEqual(sentinel.read_text(), "unchanged")
        self.assertTrue(result["passed"], result["stderr"])

    def test_missing_target_and_multiple_outputs_are_not_measurements(self):
        report = repro.run_repro(self.project, ["new"], [sys.executable, "-c",
                                 "from pathlib import Path; Path('new').touch()"])
        self.assertFalse(report["contentVerified"])
        self.assertEqual(report["outputChecks"][0]["status"], "no-original")
        report = repro.run_repro(self.project, [".pytest_cache", "__pycache__"],
                                 [*self.command[:-1], self.command[-1] + "; Path('__pycache__').mkdir()"])
        self.assertTrue(report["allRegenerated"])
        self.assertFalse(report["contentVerified"])
        self.assertEqual([item["status"] for item in report["outputChecks"]], ["matched", "different"])
        self.assertTrue(all(item["contentSha256"] is None for item in report["outputChecks"]))
        self.assertFalse(correlation.correlate(self.project, [report]).paths)

    def test_multi_output_verification_is_atomic_and_never_charged_per_path(self):
        names = [".pytest_cache", "__pycache__"]
        build = self.command[-1] + "; " + self.command[-1].replace(".pytest_cache", "__pycache__")
        report = repro.run_repro(self.project, names, [sys.executable, "-c", build])
        self.assertTrue(report["contentVerified"], report["stderr"])
        self.assertEqual([item["status"] for item in report["outputChecks"]], ["matched", "matched"])
        self.assertTrue(all(len(item["contentSha256"]) == 64 for item in report["outputChecks"]))
        self.assertIsNone(report["contentSha256"])
        self.assertIsNone(regeneration.sample(report))
        self.assertEqual(self.plan(report)["measuredCandidates"], 0)
        with patch("fixmem.provenance.git_states", return_value={}), \
                patch("subprocess.Popen", side_effect=AssertionError("producer rerun")):
            result = audit.audit_project(self.project, evidence_reports=[report])
            self.assertEqual({row["path"] for row in result["discovered"] if row["regenerationVerified"]},
                             set(names))
            for name in names:
                row = diagnostics.classify_path(self.project / name, evidence_reports=[report])
                self.assertTrue(row["regenerationVerified"])
                self.assertFalse(row["automatic_delete"])
                marker = next(item for item in row["evidence"] if item["source"] == "repro")
                self.assertEqual(marker["timingScope"], "command")
                self.assertEqual(marker["outputCount"], 2)
        checks = report["outputChecks"]
        for invalid in (None, [], list(reversed(checks)), checks[:1],
                        [checks[0], dict(checks[1], status="different")],
                        [dict(checks[0], contentSha256=None), checks[1]]):
            with self.subTest(checks=invalid):
                self.assertFalse(correlation.correlate(self.project, [dict(report, outputChecks=invalid)]).paths)
        with patch.object(regeneration, "DigestBudget", return_value=regeneration.DigestBudget(bytes_left=4)):
            self.assertFalse(correlation.correlate(self.project, [report]).paths)
        (self.project / "__pycache__" / "state").write_text("stale")
        row = diagnostics.classify_path(self.project / ".pytest_cache", evidence_reports=[report])
        self.assertFalse(row["regenerationVerified"])
        self.assertEqual(row["evidenceSummary"]["ignored"]["stale-reproduction"], 1)

    def test_single_output_legacy_digest_and_contradictory_checks(self):
        report = self.verify()
        checks = report.pop("outputChecks")
        self.assertIsNotNone(regeneration.sample(report))
        for rows in ([dict(checks[0], contentSha256="0" * 64)], [], None, [dict(checks[0], status="missing")]):
            self.assertIsNone(regeneration.sample(dict(report, outputChecks=rows)))

    def test_equal_bytes_without_executable_status_do_not_verify_a_program(self):
        state = self.project / ".pytest_cache" / "state"
        state.chmod(0o700)
        missing_mode = self.verify()
        self.assertTrue(missing_mode["allRegenerated"])
        self.assertFalse(missing_mode["contentVerified"])
        self.assertEqual(missing_mode["outputChecks"][0]["status"], "different")
        command = [*self.command[:-1], self.command[-1] + "; (p/'state').chmod(0o755)"]
        report = repro.run_repro(self.project, [".pytest_cache"], command)
        self.assertTrue(report["contentVerified"])
        self.assertEqual(self.plan(report)["measuredCandidates"], 1)
        state.chmod(0o600)
        self.assertEqual(self.plan(report)["measuredCandidates"], 0)
        self.assertFalse(correlation.correlate(self.project, [report]).paths)

    def test_symlink_parents_cannot_redirect_removal(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("safe")
        (self.project / "link").symlink_to(outside)
        with self.assertRaises(ValueError):
            repro.run_repro(self.project, ["link/keep"], self.command)
        self.assertEqual((outside / "keep").read_text(), "safe")
        (self.project / ".fixmem").symlink_to(outside)
        with self.assertRaises(ValueError):
            self.verify()
        self.assertEqual(list(outside.iterdir()), [outside / "keep"])

    def test_measurement_never_bypasses_cleanup_checks(self):
        report = self.verify()
        with patch.object(safety, "open_paths", return_value=(set(), 1)):
            plan = self.plan(report)
        self.assertEqual(plan["measuredCandidates"], 0)
        self.assertFalse(plan["selected"])

    def test_inapplicable_report_inputs(self):
        path = self.root / "sample"
        for text in ("not json", "{}", "x" * (regeneration.REPORT_LIMIT + 1)):
            path.write_text(text)
            with self.assertRaises(ValueError):
                regeneration.read_report(path)
        path.write_text(json.dumps(self.verify()))
        link = self.root / "link"
        link.symlink_to(path)
        with self.assertRaises(ValueError):
            regeneration.read_report(link)

    def test_recreated_symlink_and_fifo_are_not_evidence(self):
        for code in ("from pathlib import Path; Path('.pytest_cache').symlink_to('__pycache__')",
                     "import os; os.mkfifo('.pytest_cache')"):
            report = repro.run_repro(self.project, [".pytest_cache"], [sys.executable, "-c", code])
            self.assertFalse(report["passed"])
            self.assertFalse(report["contentVerified"])
        fifo = self.root / "report"
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            regeneration.read_report(fifo)

    def test_isolated_worker_sees_no_host_project_environment_or_network(self):
        (self.project / ".env.local").write_text("private")
        source = self.command[-1] + (
            "; import socket, os; assert 'HOST_SECRET' not in os.environ"
            "; assert not Path('.env.local').exists()"
            f"; assert not Path({str(self.project)!r}).exists()"
            "; assert all(name == 'lo' for _, name in socket.if_nameindex())"
            "; print('a'*100000); import sys; print('b'*100000, file=sys.stderr)"
        )
        with patch.dict(os.environ, HOST_SECRET="hidden"):
            report = repro.run_repro(self.project, [".pytest_cache"], [sys.executable, "-c", source])
        self.assertTrue(report["passed"], report["stderr"])
        for key in ("stdout", "stderr"):
            self.assertTrue(report[key + "Truncated"])
            self.assertEqual(len(report[key]), 4000)

    def test_no_fallback_or_linked_roots(self):
        with patch("os.geteuid", return_value=0), self.assertRaises(ValueError):
            self.verify()
        with patch("fixmem.isolation.BWRAP", "/missing"), self.assertRaises(ValueError):
            self.verify()
        alias = self.root / "alias"
        alias.symlink_to(self.root)
        with self.assertRaises(ValueError):
            repro.run_repro(alias / "project", [".pytest_cache"], self.command)
        with self.assertRaises(ValueError):
            repro.run_repro(self.project, [".pytest_cache"], self.command,
                            sandbox_root=alias / "export", keep_sandbox=True)
        self.assertFalse((self.root / "export").exists())

    def test_copy_and_command_limits(self):
        for limit in ({"max_copy_bytes": 1}, {"max_entries": 1}):
            with self.assertRaisesRegex(ValueError, "limit exceeded"):
                repro.run_repro(self.project, [".pytest_cache"], self.command, **limit)
        report = repro.run_repro(self.project, [".pytest_cache"], [sys.executable, "-c",
                                 "import os,time; os.fork(); time.sleep(20)"], timeout=0.15)
        self.assertTrue(report["timedOut"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["exitCode"], 124)
