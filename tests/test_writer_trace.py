"""Transient writer attribution is opt-in and limited to the requested command."""

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cli, observe


@unittest.skipUnless(sys.platform == "linux" and shutil.which("strace"), "Linux strace required")
class WriterTraceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name).resolve()
        self.root = self.top / "project"
        self.root.mkdir()
        self.script = self.root / "job.py"
        self.command = [sys.executable, "-ISB", "job.py"]

    def test_child_writes_transient_file_and_does_not_expose_payload_or_external_paths(self):
        self.script.write_text("""
from pathlib import Path
import os
child = os.fork()
if not child:
    Path('writer').write_text(str(os.getpid()))
    temp = Path('short lived > ą')
    temp.write_bytes(b'confidential-content')
    temp.unlink()
    Path('../outside-canary').write_text('external')
    Path('.env.private').write_text('credential')
    Path('alias').write_text('outside')
    os._exit(0)
os.waitpid(child, 0)
""")
        (self.root / "alias").symlink_to(self.top / "outside-canary")
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main(["observe", self.root.as_posix(), "--trace-writes", "--json", "--", *self.command])
        self.assertEqual(result, 0, output.getvalue())
        report = json.loads(output.getvalue())
        trace = report["writerTrace"]
        self.assertTrue(trace["complete"], trace)
        pid = int((self.root / "writer").read_text())
        writers = {row["path"]: row["pid"] for row in trace["writes"]}
        self.assertEqual(writers, {"writer": pid, "short lived > ą": pid})
        self.assertNotIn("confidential-content", json.dumps(report))
        self.assertNotIn("outside-canary", json.dumps(trace))
        self.assertNotIn("short lived > ą", report["created"])
        if report["incremental"]:
            event, = [e for e in report["filesystemEvents"] if e["path"] == "short lived > ą"]
            self.assertEqual(event["writerPids"], [pid])
            self.assertIn("delete", event["operations"])

    def test_trace_missing_refuses_to_launch_command(self):
        self.script.write_text("open('unexpected', 'w').close()")
        with patch.object(shutil, "which", return_value=None):
            result = observe.run_observe(self.root, self.command, trace_writes=True)
        self.assertFalse(result["complete"])
        self.assertFalse(result["writerTrace"]["complete"])
        self.assertNotEqual(result["exitCode"], 0)
        self.assertFalse((self.root / "unexpected").exists())

    def test_trace_limit_is_visible_and_command_runs_only_once(self):
        self.script.write_text("""
from pathlib import Path
with Path('runs-count').open('a') as count:
    count.write('x')
for index in range(10):
    Path(str(index)).write_bytes(b'test')
""")
        with patch("fixmem.writer_trace.MAX_RECORDS", 4):
            result = observe.run_observe(self.root, self.command, trace_writes=True)
        self.assertEqual((self.root / "runs-count").read_text(), "x")
        self.assertFalse(result["complete"])
        self.assertFalse(result["writerTrace"]["complete"])
        self.assertEqual(len(result["writerTrace"]["writes"]), 4)
        self.assertEqual(result["stoppedReason"], "trace-limit")
        self.assertFalse(result["candidates"])

    def test_timeout_and_child_exit_code(self):
        self.script.write_text("import sys\nsys.exit(17)")
        flag = observe.run_observe(self.root, self.command, trace_writes=True)
        self.assertEqual(flag["exitCode"], 17)
        self.script.write_text("import time\ntime.sleep(25)\n")
        report = observe.run_observe(self.root, self.command, trace_writes=True, timeout=0.25)
        self.assertEqual(report["exitCode"], 124)
        self.assertTrue(report["timedOut"])
        self.assertFalse(report["writerTrace"]["complete"])
        self.assertLess(report["durationSeconds"], 5)

    def test_default_does_not_run_a_tracer(self):
        self.script.write_text("from pathlib import Path\nPath('regular').write_text('ok')\n")
        with patch.object(shutil, "which", return_value=None):
            report = observe.run_observe(self.root, self.command)
        self.assertTrue(report["complete"])
        self.assertNotIn("writerTrace", report)
