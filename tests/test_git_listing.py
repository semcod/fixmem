import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import audit, cli, gitfiles, provenance, safety, storage
from fixmem.budget import BudgetExceeded, ScanBudget


class GitListingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True)

    def test_sibling_sort_order_record_splits_and_file_sharing(self):
        names = [b"a", b"b-fake", b"b.logs", b"b/1", b"b/2", b"c", b"c", b"z\xff"]
        with closing(gitfiles.Listings()) as source, patch.object(gitfiles, "PAGE_BYTES", 11):
            source.file.write(b"\0".join(names) + b"\0")
            first = source.index(0)
            self.assertGreater(len(first.pages), 2)
            for name in (b"a", b"b", b"b/1", b"b/2", b"c", b"z\xff"):
                self.assertTrue(first.covers(os.fsdecode(name)))
            for name in ("b-f", "b/3", "c/1", "x", "z"):
                self.assertFalse(first.covers(name))
            start = source.file.seek(0, os.SEEK_END)
            source.file.write(b"d\0")
            second = source.index(start)
            self.assertTrue(second.covers("d"))
            self.assertFalse(second.covers("b"))
            self.assertTrue(first.covers("b"))
            self.assertFalse(first.covers("d"))

    def test_truncation_or_disordered_output_cannot_approve_a_candidate(self):
        for raw in (b"partial", b"safe\0broken", b"b\0a\0", b"\0", b"ok\0\0"):
            with self.subTest(raw=raw), closing(gitfiles.Listings()) as source:
                source.file.write(raw)
                with self.assertRaises(ValueError):
                    source.index(0)
        with patch.object(gitfiles.Listings, "index", side_effect=ValueError("truncated")):
            path = self.root / ".pytest_cache"
            path.mkdir()
            self.assertTrue(safety.GitIndex().tracks(path))
            self.assertEqual(provenance.git_states([path])[path], "unverified")
            self.assertEqual(audit.write_cache_suggestions(self.root, include_review=True)["added"], 0)

    def test_queries_are_literal_and_tracking_beats_gitignore(self):
        (self.root / ".gitignore").write_text(".pytest_cache/\n*.temp\n")
        for name in ("child/nested/result", "dir with spaces/line\nbreak", "f*o", ".pytest_cache/saved"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            self.git("--literal-pathspecs", "add", "-f", "--", name)
        expected = {"child": "tracked", "dir with spaces": "tracked", "f*o": "tracked",
                    "foo": "untracked", "f*": "untracked", "no.temp": "ignored",
                    ".pytest_cache": "tracked", "other": "untracked"}
        # A real enclosing index may contain longer records than this fixture.
        # The separate page-splitting test exercises a deliberately tiny page.
        states = provenance.git_states([self.root / name for name in expected])
        snapshot = safety.GitIndex()
        for name, state in expected.items():
            with self.subTest(name=name):
                self.assertEqual(states[self.root / name], state)
                self.assertEqual(snapshot.tracks(self.root / name), state == "tracked")

    def test_outer_repository_tracking_survives_nested_git_root(self):
        nested = self.root / "nested"
        tracked = nested / ".pytest_cache"
        tracked.mkdir(parents=True)
        (tracked / "saved").write_text("outer repository data")
        self.git("add", "-f", "--", "nested/.pytest_cache/saved")
        self.git("-C", "nested", "init", "-q")
        (nested / ".gitignore").write_text(".pytest_cache/\n__pycache__/\n")
        untracked = nested / "__pycache__"
        untracked.mkdir()
        (untracked / "regenerable.pyc").write_bytes(b"cache")
        (nested / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1",
            "entries": [
                {"pattern": path.name, "kind": "directory", "disposition": "generated",
                 "cleanup": "after-success", "reason": "fixture"} for path in (tracked, untracked)
            ],
        }))
        snapshot = safety.GitIndex()
        self.assertTrue(snapshot.tracks(tracked))
        self.assertFalse(snapshot.tracks(untracked))
        self.assertEqual(provenance.git_states([tracked, untracked]),
                         {tracked: "tracked", untracked: "ignored"})
        plan = storage.cleanup_plan(nested, process_snapshot=(set(), 0))
        self.assertEqual([item["path"] for item in plan["candidates"]], ["__pycache__"])
        self.assertIn({"path": ".pytest_cache", "reason": "git-tracked"},
                      [{key: item[key] for key in ("path", "reason")} for item in plan["skipped"]])

    def test_unreadable_outer_repository_blocks_nested_cache(self):
        nested = self.root / "nested"
        nested.mkdir()
        self.git("-C", "nested", "init", "-q")
        target = nested / "__pycache__"
        target.mkdir()
        (self.root / ".git/HEAD").unlink()
        self.assertTrue(safety.GitIndex().tracks(target))
        self.assertEqual(provenance.git_states([target])[target], "unverified")

    def test_gitlink_does_not_make_submodule_outputs_tracked(self):
        nested = self.root / "submodule"
        nested.mkdir()
        self.git("-C", "submodule", "init", "-q")
        self.git("-C", "submodule", "-c", "user.name=Fixture", "-c",
                 "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "fixture")
        self.git("add", "--", "submodule")
        target = nested / "__pycache__"
        target.mkdir()
        self.assertFalse(safety.GitIndex().tracks(target))
        self.assertEqual(provenance.git_states([target])[target], "untracked")

    def test_expired_budget_prevents_lookup_and_git_environment_is_read_only(self):
        target = self.root / "work"
        with patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(BudgetExceeded, "max-seconds"):
                provenance.git_states([target], budget=ScanBudget(max_seconds=0))
            run.assert_not_called()
        with patch.dict(os.environ, {"GIT_DIR": "outside"}), \
                patch.object(subprocess, "run", wraps=subprocess.run) as run:
            self.assertFalse(safety.GitIndex().tracks(target))
            args, kwargs = run.call_args
            self.assertNotIn("GIT_DIR", kwargs["env"])
            self.assertEqual(kwargs["env"]["GIT_OPTIONAL_LOCKS"], "0")
            self.assertIn("core.fsmonitor=false", args[0])
            self.assertNotEqual(kwargs["stdout"], subprocess.PIPE)

    def test_unsafe_git_metadata_never_starts_git(self):
        path = self.root / "out"
        target = self.root / ".git" / "index"
        target.symlink_to(self.root / "outside")
        with patch.object(subprocess, "run", side_effect=AssertionError):
            self.assertTrue(safety.GitIndex().tracks(path))
            self.assertEqual(provenance.git_states([path])[path], "unverified")
        target.unlink()
        (self.root / ".git").rename(self.root / "actual")
        (self.root / ".git").symlink_to(self.root / "actual", target_is_directory=True)
        with patch.object(subprocess, "run", side_effect=AssertionError):
            self.assertTrue(safety.GitIndex().tracks(path))
            self.assertEqual(provenance.git_states([path])[path], "unverified")

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses Linux RSS and RLIMIT_AS")
    def test_large_git_index_checkpoints_the_report_before_launch(self):
        (self.root / ".pytest_cache").mkdir()
        git_index = self.root / ".git/index"
        with git_index.open("wb") as stream:
            stream.truncate(1 << 30)
        # Check Git specifically. The checkpoint may validate a live WAL
        # in a separate process to preserve this reader's POSIX locks.
        with patch.object(safety, "_git", side_effect=AssertionError), redirect_stdout(io.StringIO()) as output:
            status = cli.main(["audit", str(self.root), "--incremental", "--memory-budget", "512MiB", "--json"])
        self.assertEqual(status, 1)
        partial = json.loads(output.getvalue())
        self.assertEqual(partial["phase"], "report")
        self.assertEqual(partial["stoppedReason"], "max-memory")
        self.assertNotIn("discovered", partial)
        git_index.unlink()
        with redirect_stdout(io.StringIO()) as output:
            status = cli.main(["audit", str(self.root), "--resume", "--memory-budget", "512MiB", "--json"])
        self.assertEqual(status, 0, output.getvalue())
        final = json.loads(output.getvalue())
        self.assertTrue(final["inventory"]["resumedReport"])
        self.assertEqual(final["inventory"]["generation"], partial["inventory"]["generation"])
        self.assertEqual(final["discovered"][0]["gitStatus"], "untracked")

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses Linux RSS and RLIMIT_AS")
    def test_git_failing_under_cap_is_not_reported_as_untracked(self):
        with patch.object(ScanBudget, "helper_memory_bytes", return_value=4096):
            with self.assertRaisesRegex(BudgetExceeded, "git-limited-query-failed"):
                provenance.git_states([self.root / "item"], budget=ScanBudget(max_memory_mb=512))

    def test_invalid_budget_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            ScanBudget(max_files=-1)

    @unittest.skipUnless(sys.platform == "linux", "limited Linux helpers")
    def test_missing_limited_helper_is_not_a_negative_check_ignore_match(self):
        # Python's exec failure also exits 1. Git reserves that value for no matches.
        with patch.dict(os.environ, {"PATH": str(self.root / "no-tools")}):
            with self.assertRaisesRegex(BudgetExceeded, "git-limited-query-failed"):
                safety._git(self.root, "check-ignore", "item", success=(0, 1),
                            budget=ScanBudget(max_memory_mb=512))

    @unittest.skipUnless(sys.platform == "linux", "limited Linux helpers")
    def test_resolve_before_applying_the_limit_and_keep_arguments_literal(self):
        command = gitfiles.limited_command(["git", "-C", str(self.root), "ls-files", "--", "-a b"], 24 << 20)
        with patch.dict(os.environ, {"PATH": str(self.root / "no-tools")}):
            completed = subprocess.run(command, capture_output=True, timeout=5)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, b"")
