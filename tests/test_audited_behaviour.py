"""Same public-entry probes for the reviewed source archive and the candidate.

Use only disposable fixtures inside an isolated worker for historical builds.
Keep imports compatible with the reviewed snapshot. No Git or network is
needed by the probes, and a callable failing to import is never a red result.
"""

import json
import os
import signal
import sys
import tempfile
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, diagnostics, index, repro, safety, storage_rules  # noqa: E402


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "non-root Linux contract comparison")
class AuditedBehaviour(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        self.db = self.top / "inventory.sqlite3"

    def run_producer(self, program, output="payload"):
        if output == "payload":
            (self.root / output).write_bytes(b"v1")
        (self.root / "producer.py").write_text("from pathlib import Path\n" + program)
        return repro.run_repro(self.root, [output], [sys.executable, "-IB", "producer.py"], timeout=10)

    def test_FM_101_ancestor_link_preserves_external_marker(self):
        marker = self.top / "marker"
        marker.write_bytes(b"original")
        (self.root / "link").symlink_to(self.top, target_is_directory=True)
        try:
            self.run_producer("pass", "link/marker")
        except (OSError, ValueError):
            pass
        self.assertTrue(marker.exists(), "ancestor link allowed removal outside the private copy")
        self.assertEqual(marker.read_bytes(), b"original")

    def test_FM_102_producer_cannot_see_or_write_external_fixture(self):
        external = self.top / "external"
        external.write_bytes(b"canary")
        report = self.run_producer(
            f"marker=Path({str(external)!r})\n"
            "if marker.exists(): marker.write_bytes(b'visible')\n"
            "Path('payload').write_bytes(b'v1')\n")
        self.assertTrue(report["passed"], "control output must regenerate successfully")
        self.assertEqual(external.read_bytes(), b"canary", "producer could see and write the external fixture")

    def test_FM_103_empty_replacement_is_not_regeneration(self):
        report = self.run_producer("Path('payload').touch()")
        self.assertEqual(report["exitCode"], 0)
        self.assertFalse(report["passed"], "empty replacement credited as successful regeneration")

    def scan(self, **args):
        return index.build_index(self.root, db_path=self.db, **args)

    def test_FM_104_unreadable_directory_is_not_forgotten(self):
        # In the original stack order the denied directory precedes the
        # directory exhausting the budget, with another directory outstanding.
        for name in ("a", "b", "z-denied"):
            (self.root / name).mkdir()
            (self.root / name / "evidence").touch()
        secret = self.root / "z-denied"
        initial = self.scan()
        self.assertEqual(initial["rootEntries"], 6)
        secret.chmod(0)
        try:
            cut = self.scan(max_files=4)
            self.assertFalse(cut["complete"])
            resumed = self.scan(resume=True)
            self.assertEqual(resumed["rootEntries"], initial["rootEntries"], "lost a published row on resume")
            self.assertFalse(resumed["complete"])
            self.assertTrue(resumed["errors"], "failed subtree vanished from the checkpoint")
        finally:
            secret.chmod(0o700)
        self.assertTrue(self.scan(resume=True)["complete"])

    def test_FM_105_unfinished_reset_keeps_published_rows(self):
        (self.root / "marker").touch()
        initial = self.scan()
        cut = self.scan(reset=True, max_files=0)
        self.assertFalse(cut["complete"])
        self.assertEqual(cut["rootEntries"], initial["rootEntries"], "published rows lost on reset")

    def test_FM_106_active_writer_blocks_new_generation(self):
        import fcntl

        self.scan()
        with Path(str(self.db) + ".lock").open("a+b") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises((OSError, ValueError), msg="new generation allowed during another writer"):
                self.scan()

    def test_FM_107_linked_state_never_receives_sqlite_files(self):
        outside = self.top / "outside"
        outside.mkdir()
        (self.root / ".fixmem").symlink_to(outside, target_is_directory=True)
        try:
            index.build_index(self.root)
        except (OSError, ValueError):
            pass
        self.assertFalse(list(outside.iterdir()), "linked state directory received database files")

    def test_FM_108_never_follow_final_link(self):
        payload = self.root / "data.bin"
        payload.write_bytes(b"data")
        name = self.root / "alias"
        name.symlink_to(payload)
        self.assertEqual(diagnostics.classify_path(name)["kind"], "symlink")

    def test_FM_109_no_blocking_read_of_fifo(self):
        fifo = self.root / "inbox"
        os.mkfifo(fifo)

        def stop(*_):
            self.fail("diagnostics blocked on a FIFO")

        previous = signal.signal(signal.SIGALRM, stop)
        try:
            signal.setitimer(signal.ITIMER_REAL, 1)
            self.assertEqual(diagnostics.classify_path(fifo)["classification"], "protected")
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    def decision(self, file):
        with patch.object(safety, "open_paths", return_value=(set(), 1)), \
                patch.object(storage_rules, "decide_file", wraps=storage_rules.decide_file) as decide:
            diagnostics.classify_path(file)
        return decide.call_args.args[0]

    def test_FM_110_incomplete_process_visibility_reaches_decision(self):
        item = self.root / "data.bin"
        item.touch()
        self.assertEqual(self.decision(item)["process_visibility"], "incomplete")

    def test_FM_201_top_level_wildcard_requires_review(self):
        self.assertTrue(audit.dangerous_rules([{"pattern": "runtime/*"}]))

    def declare(self, pattern):
        document = {"schema": "wellmanifest.cache/v1", "entries": [
            {"pattern": pattern, "kind": "file", "disposition": "generated",
             "cleanup": "manual", "reason": "disposable example"}]}
        (self.root / ".cache").write_bytes(json.dumps(document).encode() + b"\n")

    def test_FM_202_descendant_does_not_cover_parent(self):
        folder = self.root / "runtime/indexes"
        (folder / "search").mkdir(parents=True)
        (folder / "search/docs").touch()
        (folder / "vectors").touch()
        (folder / "CACHEDIR.TAG").write_bytes(audit.CACHEDIR_TAG_SIGNATURE + b"\n")
        self.declare("runtime/indexes/search/*")
        result = audit.audit_project(self.root)
        self.assertIn("runtime/indexes", [item["path"] for item in result["discovered"]])
        self.assertIn("runtime/indexes", [item["path"] for item in result["undeclared"]])

    def test_FM_203_nested_root_survives_parent_declaration(self):
        self.declare("data.bin")
        child = self.root / "child"
        child.mkdir()
        (child / "pyproject.toml").touch()
        report = audit.audit_workspace(self.root, recursive=True, include_nested=True)
        self.assertEqual(report.get("projectCount", 1), 2)

    def test_FM_204_age_is_elapsed_time(self):
        item = self.root / "data.bin"
        item.touch()
        stamp = time.time() - 30 * 86400
        os.utime(item, (stamp, stamp))
        self.assertAlmostEqual(self.decision(item)["age_days"], 30.0, delta=0.01)

    def test_FM_207_payload_is_not_a_write_target(self):
        (self.root / "build.py").write_text("from pathlib import Path\nPath('note.txt').write_text('.pytest_cache')")
        result = analysis.analyze_project(self.root)
        self.assertNotIn(".pytest_cache", [item["name"] for item in result["findings"]])

    def test_FM_208_invalid_syntax_cannot_be_a_complete_scan(self):
        (self.root / "build.py").write_text("def broken(")
        result = analysis.analyze_project(self.root)
        self.assertFalse(result["complete"], "parse failure reported complete")
        self.assertTrue(result["errors"])

    def test_FM_301_exact_wide_directory_cut(self):
        for number in range(50):
            (self.root / f"entry-{number}").touch()
        cut = self.scan(max_files=5)
        self.assertEqual(cut["scanned"], 5, "entry limit exceeded before checkpoint")
        self.assertFalse(cut["complete"])

    def test_FM_305_output_memory_does_not_scale_with_stream_length(self):
        if tracemalloc.is_tracing():
            self.skipTest("requires isolated allocation tracking")
        tracemalloc.start()
        try:
            report = self.run_producer(
                "import sys\nPath('payload').write_bytes(b'v1')\n"
                "for stream in (sys.stdout,sys.stderr): stream.write('x'*(4<<20))\n")
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertTrue(report["passed"], "large-output producer failed")
        self.assertLess(peak, 3 << 20, "parent buffers the child output in memory")
