import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fixmem import diagnostics, safety, storage, xdg  # noqa: E402


class XdgTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.env = {
            "HOME": str(self.root / "home"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CONFIG_HOME": str(self.root / "config"),
        }

    def test_defaults_and_overrides(self):
        home = self.root / "home"
        defaults = xdg.roots({"HOME": str(home)})
        self.assertEqual(defaults["cache"], home / ".cache")
        self.assertEqual(defaults["state"], home / ".local/state")
        self.assertEqual(defaults["data"], home / ".local/share")
        self.assertEqual(defaults["config"], home / ".config")
        overridden = xdg.roots(self.env)
        self.assertEqual(overridden["cache"], self.root / "cache")
        self.assertEqual(overridden["state"], self.root / "state")

    def test_report_lists_roots_and_cache_entries_only(self):
        cache = self.root / "cache"
        (cache / "pip").mkdir(parents=True)
        (cache / "tool.log").write_text("x")
        state = self.root / "state" / "app"
        state.mkdir(parents=True)
        (state / "history").write_text("x")
        (cache / "link").symlink_to(state, target_is_directory=True)
        report = xdg.report(self.env)
        self.assertEqual(report["schema"], "fixmem.xdg/v1")
        self.assertTrue(report["read_only"])
        roots = {item["kind"]: item for item in report["roots"]}
        self.assertEqual(roots["cache"]["classification"], "generated")
        self.assertEqual(roots["state"]["classification"], "evidence")
        self.assertEqual(roots["state"]["cleanup"], "never")
        self.assertEqual(roots["data"]["classification"], "durable")
        entries = {item["path"]: item for item in report["cacheEntries"]}
        self.assertEqual(set(entries), {"pip", "tool.log"})
        self.assertTrue(all(item["reviewRequired"] for item in entries.values()))
        self.assertEqual(entries["pip"]["source"], "xdg-cache")

    def test_classification_and_durable_protection(self):
        cache_entry = self.root / "cache" / "app"
        cache_entry.mkdir(parents=True)
        state_entry = self.root / "state" / "app"
        state_entry.mkdir(parents=True)
        data_entry = self.root / "data" / "app"
        data_entry.mkdir(parents=True)
        with mock.patch.dict(os.environ, self.env, clear=False):
            cache_class = diagnostics.classify_path(cache_entry)
            self.assertEqual(cache_class["classification"], "generated")
            self.assertEqual(cache_class["cleanup"], "manual")
            state_class = diagnostics.classify_path(state_entry)
            self.assertEqual(state_class["classification"], "evidence")
            self.assertEqual(state_class["cleanup"], "never")
            data_class = diagnostics.classify_path(data_entry)
            self.assertEqual(data_class["cleanup"], "never")
            explanation = diagnostics.explain_path(state_entry)
            self.assertIn("xdg-durable", explanation["safety"]["reasons"])
            entry = {
                "pattern": "app", "kind": "directory", "disposition": "generated",
                "cleanup": "after-success", "reason": "test",
            }
            self.assertEqual(
                safety.check_candidate(state_entry, "app", entry, git=safety.GitIndex(), opened=[]),
                "xdg-durable",
            )

    def declared_cache(self):
        project = self.root / "project"
        cache = project / ".pytest_cache"
        cache.mkdir(parents=True)
        (project / ".cache").write_text(json.dumps({
            "schema": "wellmanifest.cache/v1",
            "entries": [{"pattern": cache.name, "kind": "directory", "disposition": "generated",
                         "cleanup": "after-success", "reason": "disposable test output"}],
        }) + "\n", encoding="utf-8", newline="\n")
        return cache

    def test_missing_home_blocks_removal_without_crashing(self):
        cache = self.declared_cache()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(Path, "home", side_effect=RuntimeError("no user profile")):
            plan = storage.cleanup_plan(cache.parent, process_snapshot=(set(), 0))
            self.assertEqual(plan["candidates"], [])
            self.assertEqual(plan["skipped"][0]["reason"], "xdg-unverified")
            classified = diagnostics.classify_path(cache)
            self.assertEqual(classified["cleanup"], "never")
            self.assertEqual(classified["classification"], "protected")
            self.assertIn("xdg-unverified", diagnostics.explain_path(cache)["safety"]["reasons"])
            with self.assertRaisesRegex(ValueError, "XDG"):
                xdg.report()

    def test_declared_parent_cannot_consume_durable_root_after_review(self):
        cache = self.declared_cache()
        protected = cache / "database"
        protected.mkdir()
        control = protected / "record"
        control.write_bytes(b"evidence")
        with mock.patch.dict(os.environ, self.env), mock.patch.object(safety, "open_paths", return_value=(set(), 0)):
            before = storage.cleanup_plan(cache.parent)
            self.assertEqual(len(before["candidates"]), 1)
            for kind in ("STATE", "CONFIG", "DATA"):
                with self.subTest(kind=kind), mock.patch.dict(os.environ, {f"XDG_{kind}_HOME": str(protected)}):
                    plan = storage.cleanup_plan(cache.parent)
                    self.assertEqual(plan["candidates"], [])
                    self.assertEqual(plan["skipped"][0]["reason"], "contains-xdg-durable")
                    self.assertEqual(diagnostics.classify_path(cache)["cleanup"], "never")
                    self.assertIn("contains-xdg-durable", diagnostics.explain_path(cache)["safety"]["reasons"])
                    if storage._HAS_DIR_FD:
                        receipt = storage.apply_cleanup(cache.parent, confirmed=True, expected_plan_id=before["planId"])
                        self.assertFalse(receipt["passed"])
                    self.assertEqual(control.read_bytes(), b"evidence")

    def test_nested_cache_does_not_override_durable_ancestor(self):
        cache = self.declared_cache()
        (cache / "control").write_bytes(b"keep")
        values = {**self.env, "XDG_STATE_HOME": str(cache.parent), "XDG_CACHE_HOME": str(cache)}
        with mock.patch.dict(os.environ, values):
            self.assertEqual(xdg.classify_path(cache)["xdgKind"], "state")
            self.assertEqual(xdg.cache_entries(), [])
            self.assertEqual(storage.cleanup_plan(cache.parent, process_snapshot=(set(), 0))["candidates"], [])

    @unittest.skipUnless(storage._HAS_DIR_FD, "requires descriptor-relative apply")
    def test_external_state_link_redirected_after_receipt(self):
        cache = self.declared_cache()
        protected = cache / "database"
        protected.mkdir()
        control = protected / "record"
        control.write_bytes(b"evidence")
        alias = self.root / "state"
        alias.symlink_to(self.root / "unrelated", target_is_directory=True)
        write = storage._write_receipt

        def redirected(path, value):
            write(path, value)
            if value["status"] == "started":
                alias.unlink()
                alias.symlink_to(protected, target_is_directory=True)

        with mock.patch.dict(os.environ, self.env), mock.patch.object(safety, "open_paths", return_value=(set(), 0)):
            before = storage.cleanup_plan(cache.parent)
            self.assertEqual(len(before["candidates"]), 1)
            with mock.patch.object(storage, "_write_receipt", side_effect=redirected):
                result = storage.apply_cleanup(cache.parent, confirmed=True, expected_plan_id=before["planId"])
            self.assertFalse(result["passed"])
            self.assertEqual(result["failed"][0]["error"], "contains-xdg-durable")
            self.assertEqual(control.read_bytes(), b"evidence")

    def test_cli_xdg_report(self):
        (self.root / "cache" / "npm").mkdir(parents=True)
        env = {"PYTHONPATH": str(ROOT / "src"), **self.env}
        result = subprocess.run(
            [sys.executable, "-m", "fixmem", "xdg", "--json"],
            capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "fixmem.xdg/v1")
        self.assertEqual(payload["cacheEntries"][0]["path"], "npm")
        self.assertEqual({item["kind"] for item in payload["roots"]},
                         {"cache", "state", "data", "config"})


if __name__ == "__main__":
    unittest.main()
