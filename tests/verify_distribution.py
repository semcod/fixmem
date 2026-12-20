"""Verify local fixmem archives and an isolated installation without publishing.

Run once for each archive with its isolated interpreter and --artifacts DIR.
The Linux integration workflow needs an unprivileged Bubblewrap installation.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from email.parser import BytesParser
from importlib.metadata import distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE_SCHEMA = "cache/schema/project-cache.schema.json"
WELLMAN_SCHEMA = "wellman/src/wellman/schemas/project-cache.schema.json"
CACHE_FILES = {CACHE_SCHEMA, WELLMAN_SCHEMA, "cache/spec/CACHE.md", "cache/standard/cache_check.py",
               "cache/examples/artifacts.cache", "wellman/src/wellman/cache_pack_checker.py"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"ambiguous JSON field {key!r}")
        result[key] = value
    return result


def source_hashes(root):
    path = root / "src/fixmem/contracts/cache-sources.json"
    data = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
    require(data.get("format") == "wellmanifest.cache/v1", "unexpected cache schema")
    sources = data.get("sha256")
    require(isinstance(sources, dict) and set(sources) == CACHE_FILES, "incomplete cache compatibility inputs")
    require(all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                for value in sources.values()), "invalid cache compatibility digest")
    require(sources[CACHE_SCHEMA] == sources[WELLMAN_SCHEMA], "wellman cache schema mismatch")
    return sources


def verify_cache_checkout(standards, revision, sources):
    """Prove that the selected local commit contains the exact tested inputs, without fetching."""
    standards = Path(standards).resolve(strict=True)
    checkout = standards / "cache"
    require(checkout.is_dir() and not checkout.is_symlink(), "expected a local wellmanifest/cache checkout")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_LAZY_FETCH="1",
                       GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0")

    def git(*args, data=None):
        try:
            result = subprocess.run(["git", "--no-replace-objects", "-C", str(checkout), *args],
                                    input=data, capture_output=True, env=environment, timeout=15, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(f"unable to verify wellmanifest/cache locally with git {args[0]}") from error
        return result.stdout.rstrip(b"\n")

    require(Path(os.fsdecode(git("rev-parse", "--show-toplevel"))).resolve() == checkout,
            "cache must have its own checkout")
    require(git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii") == revision,
            "wellmanifest/cache HEAD differs from the adoption revision")
    for name, digest in sources.items():
        path = standards / name
        require(path.resolve(strict=True) == path and path.is_file(), f"expected a regular source file {name}")
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == digest, f"untested compatibility input {name}")
        if name.startswith("cache/"):
            relative = name.removeprefix("cache/")
            entry = git("ls-tree", "-z", revision, "--", relative)
            oid = git("hash-object", "--no-filters", "--stdin", data=data)
            record = b" blob " + oid + b"\t" + relative.encode() + b"\0"
            require(entry in (b"100644" + record, b"100755" + record),
                    f"committed cache input differs from the tested bytes for {name}")


def repository_metadata(root, require_cache_revision=False):
    """Check release inputs, including the static project and lockfile entries."""
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    require(version and len(version.split()) == 1, "expected one VERSION value")
    for filename, section in (("pyproject.toml", "[project]"), ("uv.lock", "[[package]]")):
        # Match only fixmem's own table. The verifier also runs on Python 3.10
        # with just the installed runtime dependencies and no TOML module.
        blocks = (root / filename).read_text(encoding="utf-8").split(section)[1:]
        tables = [block.split("\n[", 1)[0].splitlines() for block in blocks]
        own = [table for table in tables if 'name = "fixmem"' in table]
        require(len(own) == 1 and [line for line in own[0] if line.startswith("version = ")]
                == [f'version = "{version}"'], f"version mismatch in {filename}")
    readme = (root / "README.md").read_text(encoding="utf-8")
    require(re.findall(r"shields\.io/badge/version-([^\s)]+)-\w+\)", readme) == [version], "README badge mismatch")
    history = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    releases = re.findall(r"^## \[(\d[^\]]*)\]", history, flags=re.MULTILINE)
    require(releases and releases[0] == version, "latest CHANGELOG release mismatch")
    adoption = json.loads((root / ".wellmanifest/adoption.json").read_bytes(), object_pairs_hook=unique_fields)
    cache, = [item for item in adoption["adopt"] if item["id"] == "wellmanifest/cache"]
    require(cache.get("source") == "https://github.com/wellmanifest/cache", "unexpected cache adoption source")
    revision = cache["revision"]
    if revision is None:
        require(cache["status"] == "pending_upstream_verification", "missing cache revision without pending status")
    else:
        require(isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", revision),
                "expected a full cache revision")
    sources = source_hashes(root)
    if require_cache_revision:
        require(revision and cache["status"] != "pending_upstream_verification",
                "wellmanifest/cache revision is still pending")
        standards = os.environ.get("FIXMEM_STANDARDS_ROOT")
        require(standards, "set FIXMEM_STANDARDS_ROOT to the checked-out standard sources")
        verify_cache_checkout(standards, revision, sources)
    return {"version": version, "cacheRevision": revision, "cacheAdoption": cache["status"],
            "cacheSchemaSha256": sources[CACHE_SCHEMA], "cacheRevisionVerified": require_cache_revision}


def check_metadata(data, version):
    headers = BytesParser().parsebytes(data)
    require(headers["Name"] == "fixmem" and headers["Version"] == version, "unexpected distribution")
    require(headers["Requires-Python"] == ">=3.10", "unexpected Python support")
    require(any(value.lower().startswith("pyyaml") for value in headers.get_all("Requires-Dist", [])),
            "missing YAML dependency")


def archives(directory, version):
    wheel, = directory.glob("*.whl")
    source, = directory.glob("*.tar.gz")
    modules = {"fixmem/" + p.name: p.read_bytes() for p in (ROOT / "src/fixmem").glob("*.py")}
    for name in ("cache-sources.json", "event.schema.json", "errors.json", "errors/FIXMEM-OPERATION-001.md"):
        path = "fixmem/contracts/" + name
        modules[path] = (ROOT / "src" / path).read_bytes()
    info = f"fixmem-{version}.dist-info/"
    metadata = {info + name for name in (
        "licenses/LICENSE", "METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD"
    )}
    with zipfile.ZipFile(wheel) as bundle:
        filenames = bundle.namelist()
        require(len(filenames) == len(set(filenames)), "duplicate wheel members")
        require(set(filenames) == set(modules) | metadata, "unexpected or missing wheel members")
        for member in bundle.infolist():
            require(not stat.S_ISLNK(member.external_attr >> 16), "wheel link")
        for name, data in modules.items():
            require(bundle.read(name) == data, f"stale wheel member {name}")
        require(bundle.read(info + "licenses/LICENSE") == (ROOT / "LICENSE").read_bytes(), "license mismatch")
        check_metadata(bundle.read(info + "METADATA"), version)
        rows = list(csv.reader(io.StringIO(bundle.read(info + "RECORD").decode("utf-8"))))
        require(sorted(row[0] for row in rows) == sorted(filenames), "incomplete RECORD")
        for name, digest, length in rows:
            if name == info + "RECORD":
                require(not digest and not length, "unexpected RECORD self-hash")
                continue
            body = bundle.read(name)
            encoded = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
            require(digest == "sha256=" + encoded and int(length) == len(body), f"invalid RECORD for {name}")

    expected = {"src/" + key: body for key, body in modules.items()}
    for item in [ROOT / "LICENSE", ROOT / "README.md", ROOT / "pyproject.toml", *(ROOT / "tests").glob("test_*.py")]:
        expected[item.relative_to(ROOT).as_posix()] = item.read_bytes()
    generated = {"src/fixmem.egg-info/" + name for name in (
        "PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "requires.txt", "top_level.txt"
    )} | {"PKG-INFO", "setup.cfg"}
    prefix = f"fixmem-{version}/"
    with tarfile.open(source, "r:gz") as bundle:
        files = {}
        for member in bundle:
            if member.isdir():
                continue
            require(member.isfile() and member.name.startswith(prefix), "unexpected source archive member")
            name = member.name[len(prefix):]
            require(name not in files and (name in expected or name in generated), f"unexpected source file {name}")
            files[name] = member
        require(set(expected) <= set(files), f"missing source files {sorted(set(expected) - set(files))}")
        for name, data in expected.items():
            require(bundle.extractfile(files[name]).read() == data, f"stale source member {name}")
        check_metadata(bundle.extractfile(files["PKG-INFO"]).read(), version)
    return modules, {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, wheel)}


def installation(version, modules):
    import fixmem

    package = distribution("fixmem")
    require(sys.flags.isolated and sys.prefix != sys.base_prefix, "use the installation's virtualenv and python -I")
    installed = Path(fixmem.__file__).resolve()
    require(installed.is_relative_to(Path(sys.prefix).resolve()), "source tree shadows the installation")
    require(package.version == version == fixmem.api_info()["packageVersion"], "installed version mismatch")
    require(all(hasattr(fixmem, export) for export in fixmem.api_info()["exports"]), "missing API exports")
    for name, data in modules.items():
        require(package.locate_file(name).read_bytes() == data, f"installed module mismatch for {name}")
    commands = {entry.name: entry.value for entry in package.entry_points if entry.group == "console_scripts"}
    require(commands == {"fixmem": "fixmem.cli:main"}, "unexpected console scripts")
    return Path(sys.executable).with_name("fixmem")


def workflow(binary, folder, version):
    root = folder / "sample"
    root.mkdir()
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "GIT_"))}
    environment["TMPDIR"] = str(folder)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PATH"] = str(binary.parent) + os.pathsep + os.defpath
    checked = 0

    def execute(*args, expected=(0,)):
        nonlocal checked
        result = subprocess.run([binary, *map(str, args)], cwd=folder, env=environment,
                                capture_output=True, timeout=60, text=True)
        require(result.returncode in expected, f"{args} returned {result.returncode} "
                                              f"{result.stdout[:800]} {result.stderr[:800]}")
        checked += 1
        return result.stdout.strip()

    def report(*args, expected=(0,)):
        output = execute("--jsonl", *args, expected=expected)
        require(len(output.splitlines()) == 1, f"invalid JSONL for {args}")
        return json.loads(output)

    def save(name, value):
        target = folder / (name + ".json")
        target.write_text(json.dumps(value) + "\n")
        return target

    require(execute("--version") == "fixmem " + version, "invalid version output")
    subprocess.run(["git", "init", "-q"], cwd=root, env=environment, check=True)
    (root / "pyproject.toml").write_text('[project]\nname = "sample"\n')
    (root / "source.txt").write_text("data")
    (root / "settings.py").write_text("from pathlib import Path\nRUNTIME = Path('runtime')\n")
    (root / "build.py").write_text(
        "from pathlib import Path\n"
        "from settings import RUNTIME\n"
        "INDEX_DIR = RUNTIME / 'custom-index'\n"
        "Path('.pytest_cache').mkdir(exist_ok=True)\n"
        "Path('.pytest_cache/state').write_bytes(Path('source.txt').read_bytes() * 2097152)\n"
        "Path(INDEX_DIR).mkdir(parents=True, exist_ok=True)\n"
        "(Path(INDEX_DIR) / 'entries').write_text('keep')\n"
        "print('build complete')\n"
    )
    command = [sys.executable, "build.py"]
    observed = report("observe", root, "--", *command)
    require(observed["complete"] and observed["exitCode"] == 0, "observation incomplete")
    observed_file = save("observed", observed)
    report("audit", root, "--write")
    stamp = (root / ".cache").stat().st_mtime_ns
    report("cache", "reconcile", root, "--apply", "--yes")
    require((root / ".cache").stat().st_mtime_ns == stamp, "non-idempotent suggestions")
    require(report("cache", "verify", root)["passed"], "declaration verification failed")
    limits = ["--require-cgroup"] if os.environ.get("FIXMEM_TEST_CGROUP") == "1" else []
    reproduced = report("repro", "--remove", ".pytest_cache", "--input", "source.txt",
                        "--input", "settings.py", root, *limits, "--", *command)
    require(reproduced["passed"] and reproduced["contentVerified"], "reproduction is unverified")
    require(reproduced["originalsUnchanged"], "live outputs changed")
    if limits:
        require(reproduced["workerCgroup"]["emptyAfterExit"], "worker group not empty")
    repro_file = save("repro", reproduced)
    cut = report("index", root, "--max-files", 1, expected=(1,))
    require(not cut["complete"] and cut["stoppedReason"] == "max-files", "inventory did not checkpoint")
    final = report("index", root, "--resume")
    require(final["complete"] and final["generation"] == cut["generation"], "index did not resume")
    shared = ["--inventory", save("inventory", final)]
    pressure = report("status", "--pressure", root, *shared)
    require(pressure["readOnly"] and pressure["index"]["status"] == "current"
            and pressure["index"]["generation"] == final["generation"], "stale pressure report")
    integration = report("integrations")
    require(integration["readOnly"] and all("probe" not in tool for tool in integration["tools"]),
            "unexpected external probe")
    analysis = report("analyze", root, *shared)
    require(analysis["complete"], "static analysis failed")
    evidence = ["--evidence", save("analysis", analysis), "--evidence", observed_file, "--evidence", repro_file]
    combined = report("audit", root, *shared, *evidence)
    unknown = next(item for item in combined["discovered"] if item["path"] == "runtime/custom-index")
    require(unknown["evidenceOnly"] and not unknown["safeToWrite"] and unknown["cleanup"] == "never",
            "unknown evidence was promoted")
    require(any(item.get("settingsFiles") == ["settings.py"] for item in unknown["evidence"]),
            "imported settings missing from static evidence")
    verified = report("classify", root / ".pytest_cache", *shared, *evidence)["results"][0]
    require(verified["regenerationVerified"], "reproduction missing from classification")
    require(report("scan", root, *shared)["passed"], "scan failed")
    require(report("cache", "coverage", root, *shared)["projectCount"] == 1, "wrong project count")
    report("explain", root / ".pytest_cache", *shared, *evidence)
    report("discover", root, *shared)
    options = ["--allow-unverified-open-files"]
    for _ in range(5):
        # A concurrent change in free space may make this target a no-op or unreachable.
        target = shutil.disk_usage(root).free + 4 * 1024**2
        plan = report("optimize", root, "--target-free", target, "--dry-run", *options,
                      "--require-offline-repro", "--repro-report", repro_file, *shared, expected=(0, 1))
        require(plan["complete"] and plan["measuredCandidates"] == 1, f"unmeasured candidate {plan}")
        if plan["achievable"] and plan["selectedCount"] == 1:
            break
    require(plan["achievable"] and plan["selectedCount"] == 1, "cannot obtain a nonempty preview")
    plan_path = save("plan", plan)
    log = folder / "fixmem.jsonl"
    preview = report("clean", root, "--optimization-plan", plan_path, *options, "--dry-run",
                     "--event-log", log, "--correlation-id", "ticket-016")
    require(preview["passed"] and preview["planned"] == [str(root / ".pytest_cache")]
            and preview["dry_run"] and preview["removed"] == 0, "unsafe preview")
    original = log.read_bytes()
    replay = report("integrations", "--replay", log)
    request, = replay["requests"]
    require(replay["readOnly"] and request["planId"] == preview["planId"] and not request["approved"]
            and request["state"] == "planned", "incorrect replay of dry run")
    events = [json.loads(line) for line in original.splitlines()]
    for projection in ("planfile", "koru"):
        output = execute("--jsonl", "integrations", "--replay", log, "--projection", projection)
        rows = [json.loads(line) for line in output.splitlines()]
        projected = [row["evidence"] if projection == "planfile" else row["payload"]["event"] for row in rows]
        require(len(events) == 2 and projected == events and log.read_bytes() == original,
                f"incorrect {projection} projection")
    require((root / ".pytest_cache/state").stat().st_size == 8 << 20, "original output changed")
    require((root / "runtime/custom-index/entries").read_text() == "keep", "unknown output changed")
    (root / "source.txt").write_text("changed")
    stale = report("classify", root / ".pytest_cache", "--evidence", repro_file)["results"][0]
    require(not stale["regenerationVerified"], "stale producer input accepted")
    stale_plan = report("clean", root, "--optimization-plan", plan_path, *options, "--dry-run", expected=(1,))
    require(stale_plan["passed"] is False and "regeneration inputs changed" in stale_plan["error"],
            "stale measured selection accepted")
    (root / "source.txt").write_text("data")
    (root / "settings.py").write_text("from pathlib import Path\nRUNTIME = Path('elsewhere')\n")
    changed = report("classify", root / "runtime/custom-index", *evidence)["results"][0]
    require(not any(item.get("source") == "static-analysis" for item in changed["evidence"]),
            "changed settings left stale static evidence")
    require(any(item.get("source") == "observe" for item in changed["evidence"]),
            "changing settings erased the independent observation")
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--require-cache-revision", action="store_true", help="reject pending cache adoption")
    args = parser.parse_args()
    metadata = repository_metadata(ROOT, args.require_cache_revision)
    version = metadata["version"]
    modules, digests = archives(args.artifacts, version)
    binary = installation(version, modules)
    with tempfile.TemporaryDirectory(dir=args.scratch) as temporary:
        calls = workflow(binary, Path(temporary).resolve(), version)
    print(json.dumps({**metadata, "python": sys.version.split()[0], "modules": len(modules),
                      "sha256": digests, "cliChecks": calls, "passed": True}))


if __name__ == "__main__":
    main()
