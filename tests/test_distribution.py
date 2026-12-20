"""Release checks use disposable inputs and never change the external standards."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_distribution as verify


class DistributionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.root = self.top / "package"
        self.standards = self.top / "standards"
        for name in ("VERSION", "pyproject.toml", "uv.lock", "README.md", "CHANGELOG.md",
                     ".wellmanifest/adoption.json", "src/fixmem/contracts/cache-sources.json"):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(verify.ROOT / name, target)
        self.adoption = self.root / ".wellmanifest/adoption.json"
        self.inputs = self.root / "src/fixmem/contracts/cache-sources.json"

    def revision(self, value):
        adoption = json.loads(self.adoption.read_bytes())
        cache, = [item for item in adoption["adopt"] if item["id"] == "wellmanifest/cache"]
        cache.update(revision=value, status="verified" if value else "pending_upstream_verification")
        self.adoption.write_text(json.dumps(adoption), encoding="utf-8")

    def test_strict_check_requires_sources_and_an_exact_revision(self):
        self.revision(None)
        report = verify.repository_metadata(self.root)
        self.assertFalse(report["cacheRevisionVerified"])
        with self.assertRaisesRegex(ValueError, "still pending"):
            verify.repository_metadata(self.root, True)
        self.revision("aa12345")
        with self.assertRaisesRegex(ValueError, "full cache revision"):
            verify.repository_metadata(self.root, True)
        self.revision("a" * 40)
        with patch.dict(os.environ, {"FIXMEM_STANDARDS_ROOT": ""}), \
                self.assertRaisesRegex(ValueError, "FIXMEM_STANDARDS_ROOT"):
            verify.repository_metadata(self.root, True)

    def test_contract_map_requires_all_sources_and_agreement(self):
        sources = json.loads(self.inputs.read_bytes())
        for key in verify.CACHE_FILES:
            modified = json.loads(json.dumps(sources))
            del modified["sha256"][key]
            self.inputs.write_text(json.dumps(modified))
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "incomplete"):
                verify.repository_metadata(self.root)
        sources["sha256"][verify.WELLMAN_SCHEMA] = "a" * 64
        self.inputs.write_text(json.dumps(sources))
        with self.assertRaisesRegex(ValueError, "schema mismatch"):
            verify.repository_metadata(self.root)
        self.inputs.write_bytes(b'{"sha256":{},"sha256":{}}')
        with self.assertRaisesRegex(ValueError, "ambiguous JSON field"):
            verify.repository_metadata(self.root)

    @unittest.skipUnless(shutil.which("git"), "requires a local Git executable")
    def test_strict_check_binds_both_git_tree_and_inputs_used_by_the_reference_tests(self):
        # These are inert fixtures. They are never used as executable validators.
        sources = {}
        for name in verify.CACHE_FILES:
            path = self.standards / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture\n")
            sources[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.inputs.write_text(json.dumps({"format": "wellmanifest.cache/v1", "sha256": sources}))
        checkout = self.standards / "cache"

        def git(*args):
            env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
            for key in ("PATH", "SystemRoot", "TEMP", "TMP"):
                if key in os.environ:
                    env[key] = os.environ[key]
            return subprocess.check_output(["git", "-C", str(checkout), *args], env=env, timeout=15).decode().strip()

        git("init", "--quiet", "--template=")
        git("add", ".")
        git("commit", "--quiet", "-m", "inert cache contract fixture")
        revision = git("rev-parse", "HEAD")
        self.revision(revision)
        with patch.dict(os.environ, {"FIXMEM_STANDARDS_ROOT": str(self.standards), "GIT_DIR": str(self.top)}):
            result = verify.repository_metadata(self.root, True)
            self.assertTrue(result["cacheRevisionVerified"])
            self.assertEqual(result["cacheRevision"], revision)
            self.revision("a" * len(revision))
            with self.assertRaisesRegex(ValueError, "HEAD differs"):
                verify.repository_metadata(self.root, True)
            self.revision(revision)
            spec = self.standards / "cache/spec/CACHE.md"
            spec.write_bytes(b"changed only in checkout")
            with self.assertRaisesRegex(ValueError, "untested compatibility input"):
                verify.repository_metadata(self.root, True)
            git("add", ".")
            git("commit", "--quiet", "-m", "different committed contract")
            self.revision(git("rev-parse", "HEAD"))
            spec.write_bytes(b"fixture\n")
            with self.assertRaisesRegex(ValueError, "committed cache input differs"):
                verify.repository_metadata(self.root, True)
