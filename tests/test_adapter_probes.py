import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import cli, integrations


def isolated():
    if sys.platform != "linux" or os.geteuid() == 0:
        return False
    try:
        return subprocess.run(
            ["/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--ro-bind", "/", "/",
             "--", "/usr/bin/true"], stdin=subprocess.DEVNULL, capture_output=True, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


POLICY = {
    "schema": "wellmanifest.hostguard/policy/v1", "id": "test.host",
    "probe": {"intervalSeconds": 5, "source": "live-host"},
    "policy": {"unknownPolicy": "reject", "defaultAction": "observe",
               "kill": {"granted": False, "never": ["pid:1", "guardian_self", "allowlisted_instance"]}},
}
OPENAPI = {
    "openapi": "3.0.3", "info": {"version": "0.9.5", "title": "fixswap operation contract"},
    "paths": {"/memory/status": {"post": {"operationId": "memory_status", "x-fixswap-dsl": "memory.status",
                                           "x-fixswap-local-only": True}}},
}
SWAP = {"total_kib": 1000, "available_kib": 350, "swap_total_kib": 10, "swap_used_kib": 4,
        "available_percent": 35, "current": 50, "target": 1, "apply": False}


class NoExecution(unittest.TestCase):
    def invoke(self, *args, status=0):
        stream = io.StringIO()
        with redirect_stdout(stream):
            result = cli.main(list(map(str, (*args, "--json"))))
        self.assertEqual(result, status, stream.getvalue())
        return json.loads(stream.getvalue())

    def test_api_does_not_accept_arbitrary_command_or_ignore_an_unrequested_policy(self):
        with patch("subprocess.Popen", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                integrations.report(probes=["status"])
            with self.assertRaises(ValueError):
                integrations.report(probes=["fixos"], hostguard_policy=Path("unused.json"))

    def test_default_and_missing_tools_never_spawn(self):
        with patch("subprocess.Popen", side_effect=AssertionError), patch("shutil.which", return_value=None):
            self.assertNotIn("probe", self.invoke("integrations")["tools"][0])
            result = self.invoke("integrations", "--probe", "fixos", status=1)
            self.assertEqual(result["tools"][0]["probe"]["status"], "unavailable")
            self.assertFalse(result["passed"])
        with patch("subprocess.Popen", side_effect=AssertionError), patch("shutil.which", return_value="/usr/bin/true"):
            report = self.invoke("integrations", "--probe", "hostguard", status=1)
            self.assertEqual(report["tools"][2]["probe"]["status"], "policy-required")
            for value in ("0", "nan", "-4", "61"):
                self.assertFalse(self.invoke("integrations", "--probe", "fixos", "--timeout", value, status=2)["passed"])
            with patch.object(sys, "platform", "win32"):
                report = self.invoke("integrations", "--probe", "wellman", status=1)
                self.assertEqual(report["tools"][3]["probe"]["status"], "unsupported-backend")


@unittest.skipUnless(isolated(), "needs unprivileged Linux user namespaces and bubblewrap")
class AdapterProbes(unittest.TestCase):
    invoke = NoExecution.invoke

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.root = self.top / "project with spaces"
        self.root.mkdir()
        self.bin = self.top / "bin"
        self.bin.mkdir()
        self.policy = self.top / "policy.json"
        self.policy.write_text(json.dumps(POLICY))
        self.canary = self.root / "protected"
        self.canary.write_bytes(b"unchanged")
        env = patch.dict(os.environ, {"PATH": str(self.bin), "KEEP_OUT": "private-value"})
        env.start()
        self.addCleanup(env.stop)

    def fake(self, name, body):
        path = self.bin / name
        path.write_text("#!/usr/bin/python3\nimport os, sys, json, time\n"
                        "assert 'KEEP_OUT' not in os.environ\nargs=sys.argv[1:]\n" + body + "\n")
        path.chmod(0o755)

    def probe(self, name, *args, state="ok"):
        report = self.invoke("integrations", "--root", self.root, "--probe", name, *args,
                             status=int(state != "ok"))
        self.assertTrue(report["readOnly"])
        self.assertEqual(report["passed"], state == "ok")
        self.assertNotIn("private-value", json.dumps(report))
        item = next(row["probe"] for row in report["tools"] if row["name"] == name)
        self.assertEqual(item["status"], state, report)
        return item

    def test_fixos_exact_scope_no_write_network_or_stderr(self):
        self.fake("fixos", f"""
if args == ["--version"]:
    print("fixos v2.8.0")
    sys.exit(0)
assert args == ["storage","--json","--limit","1","--max-seconds","1","--max-entries","256","--",{str(self.root)!r}]
import socket
assert socket.if_nameindex() == [(1, 'lo')]
try:
    open({str(self.canary)!r},'w').write('mutation')
except OSError:
    pass
else:
    raise AssertionError
print("private-value",file=sys.stderr)
print(json.dumps(dict(schema="fixos.storage-triage/v1",roots=[args[-1]],llm_used=False,data_mutations=0,
     scan=dict(entries_scanned=1,errors=0,budget_exhausted=False,status="complete"),
     limits=dict(max_seconds=1,max_entries=256,result_limit=1),
     filesystems=[dict(path=args[-1],total_bytes=100,available_bytes=50)],files=[dict(name='private-value')])))
""")
        item = self.probe("fixos")
        self.assertEqual(item["result"]["availableBytes"], 50)
        self.assertTrue(item["result"]["complete"])
        self.assertEqual(self.canary.read_bytes(), b"unchanged")

    def test_fixswap_local_only_contract_and_no_apply(self):
        def fake(schema, response):
            self.fake("fixswap", f"""
if args == ["schema"]:
    print(json.dumps({schema!r}))
elif args == ["status"]:
    print(json.dumps({response!r}))
else:
    sys.exit(7)
""")
        fake(OPENAPI, SWAP)
        item = self.probe("fixswap")
        self.assertEqual(item["versionSource"], "operation-contract")
        self.assertEqual(item["version"], "0.9.5")
        self.assertEqual(item["result"]["swapUsedBytes"], 4096)
        for obj in (dict(SWAP, apply=True), dict(SWAP, current=False), dict(SWAP, available_kib=1001),
                    dict(SWAP, swap_used_kib=11), dict(SWAP, available_percent=93)):
            fake(OPENAPI, obj)
            self.probe("fixswap", state="incompatible-schema")
        fake(dict(OPENAPI, paths={}), SWAP)
        self.probe("fixswap", state="incompatible-schema")
        fake(dict(OPENAPI, info=dict(OPENAPI["info"], version="0.9.1")), SWAP)
        self.probe("fixswap", state="unsupported-version")

    def test_hostguard_memfd_aggregate_advice_only(self):
        self.fake("hostguard", """
if args == ["--version"]:
    print("hostguard 0.1.0")
    sys.exit(0)
assert len(args)==6 and args[0]=="check" and args[2]=="--snapshot" and args[-2:]==["--format","json"]
assert all(args[n].startswith("/proc/self/fd/") for n in (1,3))
policy = json.load(open(args[1]))
try:
    os.write(int(args[1].rsplit("/", 1)[1]), b"!")
except OSError:
    pass
else:
    sys.exit(9)
s = json.load(open(args[3]))
assert s["schema"]=="wellmanifest.hostguard/snapshot/v1" and s["source"]=="live-host"
assert s["processes"]==[] and "ioPressureFull" in s["host"] and "ramPercent" in s["host"]
print(json.dumps(dict(schema="wellmanifest.hostguard/cycle/v1",policyId=policy["id"],source="live-host",
                       intervalSeconds=5,receipts=[],appliedKills=[],killProposals=[],tickets=[],
                       observations=[dict(comm="private-value")],events=[])))
""")
        item = self.probe("hostguard", "--hostguard-policy", self.policy)
        self.assertEqual(item["result"]["observations"], 1)
        row = self.invoke("status", "--pressure", self.root, "--hostguard-policy", self.policy)["samples"][0]
        self.assertEqual(row["hostguard"]["status"], "ok")
        self.assertNotIn("private-value", json.dumps(row))
        with patch("time.sleep", side_effect=AssertionError):
            self.invoke("status", "--pressure", self.root, "--hostguard-policy", self.policy,
                        "--interval", 1, "--samples", 2, status=2)
        for unsafe in ({"kill": {"granted": True}}, {"block": {"granted": True}}, {"defaultAction": "kill"}):
            self.policy.write_text(json.dumps(dict(POLICY, policy={**POLICY["policy"], **unsafe})))
            with patch("subprocess.Popen", side_effect=AssertionError):
                self.probe("hostguard", "--hostguard-policy", self.policy, state="invalid-policy")

    def test_wellman_summary_and_rejections(self):
        prefix = 'if args == ["--version"]:\n    print("wellman 0.25.0\\nRegistered standards: 1")\n    sys.exit(0)\n'
        self.fake("wellman", prefix + 'assert args == ["standards","--json"]\n'
                  'print(json.dumps([{"id":"wellmanifest/cache","token":"private-value"}]))')
        self.assertEqual(self.probe("wellman")["result"], {"standardCount": 1, "cacheRegistered": True})
        for body, state in (
            ('print("wellman 0.1.0")', "unsupported-version"), ('print("unrelated 0.25.0")', "incompatible-schema"),
            (prefix + "print('private-value')", "incompatible-schema"),
            (prefix + """print('[{"id":1,"id":"wellmanifest/cache"}]')""", "incompatible-schema"),
            (prefix + """print('[{"id":"wellmanifest/cache","v":NaN}]')""", "incompatible-schema"),
            (prefix + "print('x'*400000)", "output-limit"),
            (prefix + "sys.exit(42)", "failed"),
        ):
            self.fake("wellman", body)
            self.probe("wellman", state=state)

    def test_deadline_includes_descendants_and_eof(self):
        for body in ("time.sleep(10)", "os.close(1)\ntime.sleep(10)", "os.fork()\ntime.sleep(10)"):
            self.fake("wellman", body)
            start = time.monotonic()
            self.probe("wellman", "--timeout", "0.3s", state="timeout")
            self.assertLess(time.monotonic() - start, 3)

    def test_namespace_reaps_detached_writer_when_parent_exits(self):
        self.fake("wellman", "if os.fork() == 0:\n    time.sleep(10)\nsys.exit(0)")
        start = time.monotonic()
        self.probe("wellman", "--timeout", "3s", state="incompatible-schema")
        self.assertLess(time.monotonic() - start, 2)
