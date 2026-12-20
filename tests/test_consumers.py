"""Independent consumer expectations from v0.2.6 and the public v1 API at 617e311."""

import inspect
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import fixmem  # noqa: E402

# Minimum positional arity, previously accepted positional and named arguments,
# then keyword-only options. All 26 v0.2.6 exports are included in this set.
CALLS = {
    "add_entry": (2, "root entry", "project"),
    "analyze_project": (1, "root", "max_files max_file_bytes max_seconds"),
    "api_info": (0, "", ""),
    "apply_cleanup": (1, "root", "confirmed include_manual expected_plan_id allow_hidden_processes allow_unreceipted image_roots process_snapshot git_index"),
    "apply_workspace_cleanup": (1, "root", "confirmed max_depth include_manual expected_plan_id allow_hidden_processes allow_unreceipted image_roots"),
    "audit_project": (1, "root", ""),
    "audit_workspace": (1, "root", "max_depth recursive include_nested"),
    "benchmark_index": (1, "root", "max_files max_seconds"),
    "build_inventory_index": (1, "root", "db_path max_files reset resume max_seconds max_memory_mb"),
    "cache_coverage": (1, "path", "recursive max_depth include_nested"),
    "capture_memory_snapshot": (0, "", ""),
    "classify_path": (1, "path", ""),
    "classify_xdg_path": (1, "path env", ""),
    "cleanup_plan": (1, "root", "include_manual allow_hidden_processes image_roots process_snapshot git_index"),
    "cleanup_workspace_plan": (1, "root", "max_depth include_manual allow_hidden_processes image_roots process_snapshot git_index"),
    "decide_file": (1, "row", ""),
    "default_entries": (0, "profile", ""),
    "discover_cache_candidates": (1, "root", ""),
    "discover_projects": (1, "root", "max_depth require_cache include_nested"),
    "explain_path": (1, "path", ""),
    "file_kind": (1, "path header", ""),
    "fixswap_policy": (1, "snapshot reserve current low high hysteresis", ""),
    "load_cache": (1, "root", ""),
    "match_entries": (1, "root document", ""),
    "measure_path": (1, "path", ""),
    "memory_status": (0, "limit", ""),
    "observe_snapshot": (1, "root", "max_files max_seconds max_memory_mb"),
    "optimize_plan": (1, "root", "target_free_bytes strategy include_manual max_depth allow_hidden_processes image_roots"),
    "parse_size": (1, "value", ""),
    "run_observe": (2, "root command", "max_files timeout max_seconds max_memory_mb"),
    "scan_process_memory": (0, "limit", ""),
    "scan_project": (1, "root", ""),
    "scan_state_retention": (1, "days roots today now", ""),
    "scan_workspace": (1, "root", "max_depth"),
    "select_candidates": (2, "candidates needed_bytes strategy", ""),
    "storage_status": (1, "root", ""),
    "validate_document": (1, "document source", ""),
    "validate_path": (1, "path", ""),
    "verify_cache": (1, "path", "recursive max_depth"),
    "write_cache": (2, "root entries", "project merge force"),
    "write_cache_suggestions": (1, "root", "project include_review"),
    "xdg_report": (0, "env", ""),
    "xdg_roots": (0, "env", ""),
}
CONSTANTS = {"__version__", "SCHEMA", "INDEX_RELATIVE_PATH"}


class Consumers(unittest.TestCase):
    def test_published_calls_still_bind_without_new_required_parameters(self):
        required = set(CALLS) | CONSTANTS
        self.assertEqual(len(required), 46)
        self.assertTrue(required.issubset(fixmem.__all__))
        self.assertEqual(fixmem.API_VERSION, "1")
        self.assertEqual(fixmem.SCHEMA, "wellmanifest.cache/v1")
        self.assertEqual(Path(fixmem.INDEX_RELATIVE_PATH).as_posix(), ".fixmem/index.sqlite3")
        for name, (arity, ordered, options) in CALLS.items():
            with self.subTest(name=name):
                signature = inspect.signature(getattr(fixmem, name))
                positional = ordered.split()
                self.assertEqual(list(signature.parameters)[:len(positional)], positional)
                required_keys = {"target_free_bytes": 1} if name == "optimize_plan" else {}
                signature.bind(*([None] * arity), **required_keys)
                signature.bind(*([None] * len(positional)), **dict.fromkeys(options.split()))
                signature.bind(**dict.fromkeys(positional + options.split()))

    def test_import_and_basic_consumer_in_isolated_interpreter_without_site_packages(self):
        script = """
import json, sys
sys.path.insert(0, sys.argv[1])
import fixmem
from pathlib import Path
assert not any(mod in sys.modules for mod in ('yaml', 'litellm', 'psutil', 'fixos', 'fixswap'))
root = Path(sys.argv[2])
output = fixmem.classify_path(root / 'sample')
print(json.dumps([fixmem.api_info(), output, fixmem.parse_size('2MiB')]))
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve()
            (path / "sample").write_text("data")
            result = subprocess.run([sys.executable, "-ISB", "-c", script, str(ROOT / "src"), str(path)],
                                    cwd=path, text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            info, item, size = json.loads(result.stdout)
            self.assertEqual(info, fixmem.api_info())
            self.assertEqual(item["schema"], "fixmem.classification/v1")
            self.assertTrue(item["exists"])
            self.assertEqual(size, 2 << 20)
            self.assertEqual(list(path.iterdir()), [path / "sample"])

    def test_read_only_schemas_and_machine_exit_statuses(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / ".pytest_cache").mkdir()
            (root / ".pytest_cache/state").write_text("state")
            fixmem.write_cache(root, [{"pattern": ".pytest_cache", "kind": "directory",
                                      "disposition": "generated", "cleanup": "after-success", "reason": "cache"}])
            rows = (
                ("project-scan", ("scan", root), 0, {"entries": list, "totals": dict, "passed": bool}),
                ("cache-audit", ("audit", root), 0, {"discovered": list, "summary": dict}),
                ("analysis", ("analyze", root), 0, {"findings": list, "filesScanned": int}),
                ("cleanup-plan", ("clean", root), 0, {"candidates": list, "planId": str, "dry_run": bool}),
                ("optimize-plan", ("optimize", root, "--target-free", "0"), 0,
                 {"selected": list, "planId": str, "dryRun": bool, "targetAchieved": bool}),
                ("incomplete-audit", ("audit", root, "--timeout", "0"), 1,
                 {"complete": bool, "stoppedReason": str, "phase": str, "passed": bool}),
                ("error", ("audit", root, "--no-such-option"), 2, {"error": str, "exitCode": int}),
                ("error", ("optimize", root, "--target-free", "bad"), 2, {"error": str, "exitCode": int}),
                ("error", ("clean", root, "--apply", "--yes"), 2, {"error": str, "exitCode": int}),
                ("error", ("audit", root, "--inventory", root / "missing.json"), 1,
                 {"error": str, "exitCode": int}),
            )
            for schema, args, expected, fields in rows:
                with self.subTest(args=args):
                    data, stderr = self.consume(args, expected)
                    self.assertEqual(stderr, "")
                    self.assertEqual(data["schema"], f"fixmem.{schema}/v1")
                    for field, kind in fields.items():
                        self.assertIs(type(data[field]), kind, field)
                    if expected:
                        self.assertFalse(data["complete"] or data["passed"])
                        self.assertEqual(data["exitCode"], expected)
            self.assertEqual((root / ".pytest_cache/state").read_text(), "state")
            self.assertFalse((root / ".fixmem").exists())

    def test_observed_output_and_child_errors_do_not_break_jsonl(self):
        with tempfile.TemporaryDirectory() as temp:
            program = ("import sys\nprint('standard' + '-out')\n"
                       "print('standard' + '-err', file=sys.stderr)\nraise SystemExit(17)")
            data, stderr = self.consume(("observe", temp, "--", sys.executable, "-ISB", "-c", program), 17)
            self.assertEqual(data["schema"], "fixmem.observe/v1")
            self.assertEqual(data["exitCode"], 17)
            self.assertCountEqual(stderr.splitlines(), ["standard-out", "standard-err"])
            self.assertNotIn("standard-out", json.dumps(data))

    def test_command_error_codes_and_private_child_arguments(self):
        for name in ("observe", "repro"):
            for output in ("--json", "--jsonl"):
                with self.subTest(command=name, output=output):
                    for arguments, expected in (((".", "--timeout", "nan"), 1),
                                                (("--timeout", "nan", "."), 2),
                                                ((".", "--unknown-option"), 1)):
                        result = subprocess.run(
                            [sys.executable, "-B", "-m", "fixmem", output, name,
                             *arguments, "--", "private-child", "--token", "do-not-copy"],
                            env={"PYTHONPATH": str(ROOT / "src"), "PATH": os.defpath},
                            capture_output=True, timeout=30)
                        self.assertEqual(result.returncode, expected, result.stdout)
                        self.assertEqual(json.loads(result.stdout)["exitCode"], expected)
                        self.assertNotIn(b"private-child", result.stdout + result.stderr)
                        self.assertNotIn(b"do-not-copy", result.stdout + result.stderr)

    def consume(self, arguments, status):
        environment = {"PYTHONPATH": str(ROOT / "src"), "PATH": os.defpath}
        result = subprocess.run([sys.executable, "-B", "-m", "fixmem", "--jsonl", *map(str, arguments)],
                                env=environment, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout[:500] + result.stderr[:500])
        self.assertEqual(result.stdout.count(b"\n"), 1)
        self.assertTrue(result.stdout.endswith(b"\n"))
        return json.loads(result.stdout), result.stderr.decode()
