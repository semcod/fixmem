"""Command events are optional. A replay must never dispatch the original request."""

import ast
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from fixmem import cachefile, cli, safety, storage


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(payload):
    return hashlib.sha256(canonical(payload)).hexdigest()


@unittest.skipUnless(os.name == "posix", "uses no-follow directory descriptors and advisory locks")
class Events(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "private-project"
        self.log = self.top / "fixmem.jsonl"
        self.output = self.root / "private-output"
        self.output.mkdir(parents=True)
        (self.output / "secret-data").write_bytes(b"private-data")
        cachefile.write_cache(self.root, [{"pattern": self.output.name, "kind": "directory",
                                         "disposition": "generated", "cleanup": "after-success",
                                         "reason": "disposable private-reason"}])
        visible = patch.object(safety, "open_paths", return_value=(set(), 0))
        visible.start()
        self.addCleanup(visible.stop)

    def cli(self, *args, status=0, lines=False):
        stream = io.StringIO()
        with redirect_stdout(stream):
            code = cli.main(["--jsonl" if lines else "--json", *map(str, args)])
        self.assertEqual(code, status, stream.getvalue()[:800])
        return [json.loads(row) for row in stream.getvalue().splitlines()] if lines else json.loads(stream.getvalue())

    def call(self, operation, *args, **kwargs):
        return self.cli(operation, self.root, "--event-log", self.log,
                        "--correlation-id", "PLF-016", *args, **kwargs)

    def records(self):
        raw = self.log.read_bytes()
        for value in (str(self.top), "private-", "secret-data", "token-value", "key-value"):
            self.assertNotIn(value.encode(), raw)
        self.assertEqual(stat.S_IMODE(self.log.stat().st_mode), 0o600)
        prior = "0"*64
        result = []
        for n, line in enumerate(raw.splitlines(keepends=True), 1):
            item = json.loads(line)
            self.assertEqual(line, canonical(item) + b"\n")
            self.assertEqual(item["sequence"], n)
            self.assertEqual(item["correlationId"], "PLF-016")
            self.assertEqual(item["previousHash"], prior)
            self.assertIs(item["secretMaterialIncluded"], False)
            self.assertIs(item["rawOutputIncluded"], False)
            prior = digest({key: value for key, value in item.items() if key != "eventHash"})
            self.assertEqual(item["eventHash"], prior)
            result.append(item)
        self.assertEqual(len(result), len({e["eventId"] for e in result}))
        return result

    def replay(self, *args, **kwargs):
        return self.cli("integrations", "--replay", self.log, *args, **kwargs)

    @unittest.skipUnless(storage._HAS_DIR_FD, "requires safe cleanup")
    def test_exact_plan_approval_and_replay_without_dispatch(self):
        self.cli("clean", self.root)
        self.assertFalse(self.log.exists())
        plan = self.call("clean", lines=True)[0]
        self.call("clean", "--apply", "--yes", status=2)
        self.call("clean", "--apply", "--yes", "--expect-plan", "f"*64, status=1)
        self.assertTrue(self.output.is_dir())
        self.assertNotIn("fixmem.clean.approved", [e["eventType"] for e in self.records()])
        original = storage._remove

        def remove(*args, **kwargs):
            approval = self.records()[-1]
            self.assertEqual(approval["eventType"], "fixmem.clean.approved")
            self.assertEqual(approval["subjectRef"], "plan:" + plan["planId"])
            return original(*args, **kwargs)

        with patch.object(storage, "_remove", side_effect=remove):
            result = self.call("clean", "--apply", "--yes", "--expect-plan", plan["planId"])
        self.assertTrue(result["passed"])
        self.assertFalse(self.output.exists())
        events = self.records()
        self.assertEqual([e["eventType"].split(".")[-1] for e in events],
                         ["requested", "planned", "requested", "blocked", "requested", "blocked",
                          "requested", "planned", "approved", "executed"])
        self.assertTrue(events[-1]["receiptRef"].startswith("receipt://fixmem/"))
        self.assertEqual(events[-1]["causationId"], events[-2]["eventId"])
        old = self.log.stat().st_mtime_ns
        with patch.object(storage, "_remove", side_effect=AssertionError), \
                patch.object(storage, "apply_cleanup", side_effect=AssertionError), \
                patch("subprocess.Popen", side_effect=AssertionError):
            report = self.replay()
            self.assertEqual(report["head"], events[-1]["eventHash"])
            self.assertEqual([r["state"] for r in report["requests"]], ["planned", "blocked", "blocked", "executed"])
            self.assertEqual(report["requests"][-1]["planId"], plan["planId"])
            self.assertTrue(report["requests"][-1]["approved"])
            self.assertTrue(report["readOnly"])
            self.assertEqual(len(self.replay("--projection", "planfile", lines=True)), len(events))
            self.assertEqual(self.log.stat().st_mtime_ns, old)

    def test_generations_and_projections(self):
        report = self.call("index", "--max-files", 1, status=1)
        self.assertFalse(report["complete"])
        resumed = self.call("index", "--resume")
        planned = self.call("optimize", "--target-free", "1")
        events = self.records()
        self.assertEqual([e["eventType"] for e in events[1::2]],
                         ["fixmem.index.paused", "fixmem.index.published", "fixmem.optimize.planned"])
        requests = self.replay()["requests"]
        self.assertEqual(requests[0]["generation"], report["generation"])
        self.assertEqual(requests[1]["generation"], resumed["generation"])
        self.assertEqual(requests[-1]["planId"], planned["planId"])
        self.assertFalse(requests[-1]["approved"])
        planfile = self.replay("--projection", "planfile", lines=True)
        self.assertEqual(planfile, self.replay("--projection", "planfile", lines=True))
        koru = self.replay("--projection", "koru", lines=True)
        for event, body, row in zip(events, planfile, koru, strict=True):
            self.assertEqual(body["idempotency_key"], event["eventId"])
            self.assertEqual(body["evidence"], event)
            self.assertEqual(row["correlation_id"], "PLF-016")
            self.assertEqual(row["schema_version"], "1.0")
            self.assertEqual(row["payload"]["event"], event)
            self.assertNotIn("command", row)

    @unittest.skipUnless(storage._HAS_DIR_FD, "requires safe cleanup")
    def test_selected_and_workspace_approval_ids_are_bound_to_actual_receipts(self):
        from types import SimpleNamespace

        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            plan = self.call("optimize", "--target-free", "1")
        filename = self.top / "selection.json"
        filename.write_text(json.dumps(plan))
        applied = self.call("clean", "--optimization-plan", filename, "--apply", "--yes",
                            "--expect-plan", plan["planId"])
        self.assertEqual(applied["removed"], 1)
        requests = self.replay()["requests"]
        self.assertEqual([r["state"] for r in requests], ["planned", "executed"])
        self.assertEqual(requests[0]["planId"], requests[1]["planId"])
        self.assertEqual(requests[1]["receiptRef"], "receipt://fixmem/" + digest(applied["projects"]))
        self.output.mkdir()
        (self.output / "part").write_text("another fixture")
        workspace = self.top / "workspace"
        workspace.mkdir()
        self.root.rename(workspace / "nested")
        self.root = workspace
        preview = self.call("clean")
        result = self.call("clean", "--apply", "--yes", "--expect-plan", preview["planId"])
        self.assertEqual(result["removed"], 1)
        event = self.replay()["requests"][-1]
        self.assertEqual(event["planId"], result["projects"][0]["approvalId"])
        self.assertEqual(event["receiptRef"], "receipt://fixmem/" + digest(result["projects"]))

    def test_invalid_identifiers_explain_the_format_before_creating_a_stream(self):
        for flag, value in (("--correlation-id", "DIST-016"), ("--idempotency-key", "")):
            with self.subTest(flag=flag), patch("subprocess.Popen", side_effect=AssertionError):
                result = self.cli("observe", self.root, "--event-log", self.log,
                                  flag, value, "--", sys.executable, "-V", status=1)
                self.assertIn(flag, result["error"])
                self.assertNotIn("DIST-016", result["error"])
                self.assertFalse(self.log.exists())

    def test_stream_capacity_and_identifier_validation_before_dispatch(self):
        self.call("clean")
        raw = self.log.read_bytes()
        cmd = ("--", sys.executable, "-c", "open('counter','w').write('x')")
        with patch("fixmem.event_store.MAX_EVENTS", 5):
            self.call("observe", *cmd, status=1)
        self.cli("observe", self.root, "--idempotency-key", "key-value", *cmd, status=2)
        self.cli("observe", self.root, "--event-log", self.log,
                 "--correlation-id", "token-value", *cmd, status=1)
        self.assertFalse((self.root / "counter").exists())
        self.assertEqual(raw, self.log.read_bytes())
        with patch("subprocess.Popen", side_effect=AssertionError):
            self.replay("--probe", "fixos", status=2)

    def test_observe_retry_never_executes_twice_and_does_not_log_command(self):
        command = ("--idempotency-key", "key-value", "--", sys.executable, "-c",
                   "open('counter','a').write('x')", "token-value")
        self.call("observe", *command)
        before = self.log.read_bytes()
        duplicate = self.call("observe", *command, status=1)
        self.assertIn("already recorded", duplicate["error"])
        conflict = self.call("index", "--idempotency-key", "key-value", status=1)
        self.assertIn("conflict", conflict["error"])
        self.assertEqual((self.root / "counter").read_text(), "x")
        self.assertEqual(before, self.log.read_bytes())
        self.assertEqual(self.records()[-1]["eventType"], "fixmem.observe.completed")
        self.assertFalse((self.root / ".fixmem").exists())
        self.call("observe", "--", sys.executable, "-c", "raise SystemExit(13)", status=13)
        self.assertEqual(self.records()[-1]["eventType"], "fixmem.observe.failed")

    def test_interrupted_request_stays_unresolved_and_deduplicated(self):
        command = ("--idempotency-key", "key-value", "--", sys.executable, "-c", "open('proof','a').write('1')")
        self.call("observe", *command)
        self.log.write_bytes(self.log.read_bytes().splitlines(keepends=True)[0])
        request = self.replay()["requests"][0]
        self.assertEqual(request["state"], "requested")
        self.assertFalse(request["finished"])
        self.call("observe", *command, status=1)
        self.assertEqual((self.root / "proof").read_text(), "1")

    def test_repro_gate_records_failure_without_exporting_argv(self):
        self.call("repro", "--remove", "missing", "--", sys.executable, "-c", "print('token-value')", status=1)
        self.assertNotIn("fixmem.repro.verified", [item["eventType"] for item in self.records()])
        self.assertIn(self.records()[-1]["eventType"], {"fixmem.repro.failed", "fixmem.repro.blocked"})

    @unittest.skipUnless(sys.platform == "linux" and os.geteuid() and Path("/usr/bin/bwrap").exists(),
                         "requires non-root Linux bubblewrap")
    def test_verified_repro_in_an_isolated_worker(self):
        check = subprocess.run(["/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns",
                                "--ro-bind", "/", "/", "--", "/usr/bin/true"], capture_output=True, timeout=5)
        if check.returncode:
            self.skipTest("user namespaces unavailable")
        (self.root / "build.py").write_text(
            "from pathlib import Path\np=Path('private-output')\np.mkdir()\n(p/'secret-data').write_bytes(b'private-data')")
        self.call("repro", "--remove", self.output.name, "--input", "build.py", "--", "python", "build.py")
        self.assertEqual(self.records()[-1]["eventType"], "fixmem.repro.verified")
        self.assertEqual((self.output / "secret-data").read_bytes(), b"private-data")

    def test_closed_chain_and_invalid_transitions_block_append_and_replay(self):
        self.call("clean")
        base = self.records()
        for invalid in ({"rawOutputIncluded": True}, {"token": "token-value"}, {"previousHash": "1"*64},
                        {"eventType": "fixmem.clean.executed"}, {"sequence": True}, {"causationId": None},
                        {"correlationId": "token-value"}, {"subjectRef": "plan:token-value"}):
            with self.subTest(keys=invalid.keys()):
                fake = dict(base[-1], **invalid)
                del fake["eventHash"]
                fake["eventHash"] = digest(fake)
                raw = canonical(base[0]) + b"\n" + canonical(fake) + b"\n"
                self.log.write_bytes(raw)
                self.assertNotIn("token-value", json.dumps(self.replay(status=1)))
                self.call("clean", "--apply", "--yes", "--expect-plan", base[-1]["subjectRef"][5:], status=1)
                self.assertTrue(self.output.exists())
                self.assertEqual(self.log.read_bytes(), raw)

    def test_unsafe_or_busy_stream_stops_before_execution(self):
        import fcntl

        command = ("--", sys.executable, "-c", "open('ran','w').write('x')")
        other = self.top / "protected"
        other.write_bytes(b"private-data")
        self.log.symlink_to(other)
        self.call("observe", *command, status=1)
        self.log.unlink()
        os.link(other, self.log)
        self.call("observe", *command, status=1)
        self.log.unlink()
        os.mkfifo(self.log)
        self.call("observe", *command, status=1)
        self.log.unlink()
        self.assertEqual(other.read_bytes(), b"private-data")
        self.cli("observe", self.root, "--event-log", self.root / "fixmem.jsonl", *command, status=1)
        self.assertFalse((self.root / "fixmem.jsonl").exists())
        with self.log.open("wb") as stream:
            self.log.chmod(0o600)
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.call("observe", *command, status=1)
        self.log.write_bytes(b'{"truncated"')
        self.call("observe", *command, status=1)
        self.assertFalse((self.root / "ran").exists())

    @unittest.skipUnless(storage._HAS_DIR_FD, "requires safe cleanup")
    def test_append_failure_never_chains_to_a_missing_event_or_hides_receipt(self):
        from fixmem.event_store import Stream
        append = Stream.append
        plan = self.call("clean")
        for phase in ("approved", "executed"):
            def failing(stream, line):
                if json.loads(line)["subjectState"] == phase:
                    raise OSError("no space left")
                return append(stream, line)

            with patch.object(Stream, "append", failing):
                result = self.call("clean", "--apply", "--yes", "--expect-plan", plan["planId"], status=1)
            self.assertFalse(result["passed"])
            request = self.replay()["requests"][-1]
            self.assertFalse(request["finished"])
            if phase == "approved":
                self.assertEqual(request["state"], "planned")
                self.assertTrue(self.output.is_dir())
            else:
                self.assertEqual(request["state"], "approved")
                self.assertFalse(self.output.exists())
                receipt = result["operationResult"]
                self.assertTrue(receipt["passed"])
                self.assertTrue(Path(receipt["receipt"]).is_file())

    def test_single_error_record_when_blocked_event_cannot_be_written(self):
        from fixmem.event_store import Stream
        append = Stream.append

        def failing(stream, line):
            if json.loads(line)["subjectState"] == "blocked":
                raise OSError("no space left")
            return append(stream, line)

        with patch.object(Stream, "append", failing):
            result = self.call("clean", "--apply", "--yes", status=1, lines=True)
        self.assertEqual(len(result), 1)
        self.assertFalse(result[0]["passed"])
        self.assertTrue(self.output.exists())

    @unittest.skipUnless(os.environ.get("FIXMEM_CONTRACT_WORKSPACE"), "optional local consumer sources")
    def test_external_contracts(self):
        from typing import Any
        import jsonschema
        from pydantic import BaseModel, ConfigDict, Field, StrictStr

        base = Path(os.environ["FIXMEM_CONTRACT_WORKSPACE"]).resolve(strict=True)
        logs = base / "wellmanifest/logs"
        sys.path.insert(0, str(logs))
        self.addCleanup(sys.path.remove, str(logs))
        from standard import logs_adoption, logs_contract, logs_events

        local = SRC / "fixmem/contracts"
        contract, pin = logs_contract.load_contract(logs)
        schema = json.loads((local / "event.schema.json").read_text())
        self.assertEqual(contract["schemas"]["event"], schema)
        adopter = json.loads((local / "errors.json").read_text())
        self.assertEqual(adopter["contractSha256"], pin)
        catalog = logs_adoption.load_error_documents(local, contract, directory_relative="errors",
                                                     declared=set(adopter["diagnosticCodes"]))
        self.log = self.top / "logs/fixmem.jsonl"
        self.log.parent.mkdir(mode=0o700)
        self.call("index", "--max-files", 1, status=1)
        self.call("index", "--resume")
        self.call("observe", "--", sys.executable, "-c", "pass")
        self.call("repro", "--remove", "missing", "--", sys.executable, "-c", "pass", status=1)
        self.call("optimize", "--target-free", "1")
        self.call("clean", "--apply", status=2)
        preview = self.call("clean")
        self.call("clean", "--apply", "--yes", "--expect-plan", preview["planId"])
        events = self.records()
        self.assertEqual(len(events), 18)
        self.assertEqual(logs_events.validate_streams(self.top, contract, catalog), (1, len(events)))

        # Load the exact Pydantic request type without importing the API server or
        # starting any service. Check the source bytes before evaluating the class.
        source = (base / "semcod/planfile/planfile/api/server.py").read_text()
        node = next(n for n in ast.parse(source).body
                    if isinstance(n, ast.ClassDef) and n.name == "TicketEvidenceAppendRequest")
        fragment = ast.get_source_segment(source, node)
        self.assertEqual(hashlib.sha256(fragment.encode()).hexdigest(),
                         "060db97e6d4e5a9e1413a0115bf89da29894ece37a7279385bfbe8adb29a40eb")
        scope = dict(BaseModel=BaseModel, ConfigDict=ConfigDict, Field=Field, Any=Any, StrictStr=StrictStr)
        exec(fragment, scope)
        model = scope["TicketEvidenceAppendRequest"]
        koru = (base / "semcod/koru/schemas/koru-stdio-event.schema.json").read_bytes()
        self.assertEqual(hashlib.sha256(koru).hexdigest(),
                         "fec43c5c7f4dde7b315fc6d2022506c7605e57fb1fd9987193f3d02274219294")
        event_validator = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
        koru_validator = jsonschema.Draft202012Validator(json.loads(koru))
        for event, body, row in zip(events, self.replay("--projection", "planfile", lines=True),
                                    self.replay("--projection", "koru", lines=True), strict=True):
            event_validator.validate(event)
            self.assertEqual(model.model_validate(body).evidence, event)
            koru_validator.validate(row)
