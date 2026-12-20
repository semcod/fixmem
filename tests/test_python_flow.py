"""Static write evidence follows feasible literal paths without running the source."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, python_writes


def analyze(text):
    return analysis._analyze_python("producer.py", text)


def paths(text):
    return [row["path"] for row in analyze(text)]


class PythonFlowTests(unittest.TestCase):
    def test_keep_branches_correlated_and_never_report_unreachable_constant_paths(self):
        rows = analyze("""
if enabled:
    base = Path("runtime")
    leaf = "custom-index"
else:
    base = Path("storage")
    leaf = "vectors"
if False:
    base = Path("unreachable")
    Path("dead").touch()
(base / leaf).mkdir()
""")
        self.assertEqual([row["path"] for row in rows], ["runtime/custom-index", "storage/vectors"])
        for row in rows:
            self.assertTrue(row["evidence"]["conditional"])
            self.assertTrue(row["reviewRequired"])
        self.assertEqual(paths("""
out = "choice-a" if flag else "choice-b"
open(out, "wb")
out = "live" if True else "never"
open(out, "a")
"""), ["choice-a", "choice-b", "live"])

    def test_a_branch_dependent_mode_and_path_are_not_combined(self):
        rows = analyze("""
if enabled:
    target = "output"
    mode = "wb"
else:
    target = "input"
    mode = "rb"
open(target, mode)
""")
        self.assertEqual([row["path"] for row in rows], ["output"])
        self.assertTrue(rows[0]["evidence"]["conditional"])

    def test_locals_parameters_and_reassigned_globals_cannot_inherit_stale_paths(self):
        rows = paths("""
out = Path("runtime/generated_vectors")
def put():
    out.mkdir()
def unrelated(out):
    out.mkdir()
def nested():
    out.mkdir()
    out = get_output()
later = Path("stale")
def dynamic():
    later.mkdir()
later = replacement()
def stop():
    return
    Path("unreachable").touch()
""")
        self.assertEqual(rows, ["runtime/generated_vectors"])

    def test_loop_comprehension_and_handler_shadowing(self):
        self.assertEqual(paths("""
out = "previous"
[open(out, "w") for out in tasks]
open(out, "a")
for out in jobs:
    open(out, "w")
    Path("loop-output").touch()
open(out, "w")
name = "old"
try:
    name = resolve()
except Exception:
    open("fallback", "w")
open(name, "w")
"""), ["previous", "loop-output", "fallback"])

    def test_environment_evidence_belongs_to_the_destination_only(self):
        with patch.dict(os.environ, SECRET="private-value", LOCATION="host-path"):
            rows = analyze("""
target = os.getenv("LOCATION", "runtime/index")
payload = os.getenv("SECRET", "fallback")
Path(target).write_text(payload)
Path("output").write_text(payload)
shutil.copytree(target, "destination")
""")
        self.assertEqual([row["path"] for row in rows], ["runtime/index", "output", "destination"])
        self.assertTrue(rows[0]["evidence"]["usesEnvironmentDefault"])
        for row in rows[1:]:
            self.assertNotIn("usesEnvironmentDefault", row["evidence"])
        self.assertNotIn("private-value", str(rows))
        self.assertNotIn("host-path", str(rows))

    def test_import_aliases_and_relative_writes_follow_the_source_cwd(self):
        source = """
import os as system
import shutil as files
from os import makedirs as create
from os.path import join as assemble
from pathlib import Path as P
system.chdir("runtime")
out = P("index")
out /= "vectors"
out.mkdir()
create(assemble("engine", "store"))
files.copytree("input", "results")
system.open("unresolved", system.O_WRONLY, dir_fd=base)
system.rename("old", "other", dst_dir_fd=destination)
open("dynamic", "w", opener=redirect)
system.chdir(get_directory())
open("not-root", "w")
"""
        self.assertEqual(paths(source), ["runtime/index/vectors", "runtime/engine/store", "runtime/results"])

    def test_short_circuiting_and_shadowed_imports_are_not_evidence(self):
        self.assertEqual(paths("""
from pathlib import Path as P
P = application.factory
P("unverified").touch()
False and open("never", "w")
True or open("skipped", "a")
flag and open("possible", "w")
other.Path("not-pathlib").mkdir()
"""), ["possible"])

    def test_bounded_merging_retains_common_bindings_and_finding_limit_stops_visiting(self):
        text = "common = 'stable'\n" + "".join(
            f"x{i} = 'a' if flag{i} else 'b'\n" for i in range(12))
        text += "open(common, 'w')\nopen(x0, 'w')\n"
        self.assertEqual(paths(text), ["stable"])
        with patch.object(python_writes, "_destination", wraps=python_writes._destination) as calls:
            rows = analysis._analyze_python("many.py", "open('test', 'w')\n" * 1000, limit=3)
        self.assertEqual(len(rows), 3)
        self.assertEqual(calls.call_count, 3)

    def test_syntax_and_encoding_failures_are_reported_without_source_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "broken.py").write_text("open('secret-content',\n")
            (root / "malformed.py").write_bytes(b"open('bad\xffname', 'w')\n")
            (root / "good.py").write_text("open('valid', 'w')\n", encoding="utf-8-sig")
            report = analysis.analyze_project(root)
            self.assertEqual(report["filesScanned"], 3)
            self.assertFalse(report["complete"])
            self.assertEqual(len(report["errors"]), 2)
            self.assertNotIn("secret-content", str(report))
            self.assertEqual([row["path"] for row in report["findings"]], ["valid"])

    def test_conditional_unknown_outputs_remain_review_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "producer.py").write_text(
                "target = 'runtime/a' if ready else 'runtime/b'\nopen(target, 'w')\n"
                "open(' raw ', 'wb')\n"
            )
            (root / "runtime").mkdir()
            for name in ("runtime/a", "runtime/b", " raw ", "raw"):
                (root / name).touch()
            report = audit.audit_project(root, analyze=True)
            rows = {item["path"]: item for item in report["discovered"]}
            self.assertEqual(set(rows), {"runtime/a", "runtime/b", " raw "})
            for name in ("runtime/a", "runtime/b"):
                item = rows[name]
                self.assertTrue(item["evidence"][0]["conditional"])
                self.assertEqual(item["cleanup"], "never")
                self.assertTrue(item["evidenceOnly"])
                self.assertFalse(item["safeToWrite"])
                self.assertFalse(item["regenerationVerified"])
            self.assertFalse((root / ".cache").exists())
