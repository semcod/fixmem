"""Verify local fixmem archives and an isolated installation without publishing.

Use --archives-only before installation. Then run once for each archive
with its isolated interpreter, --scratch DIR and --artifacts DIR.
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
from importlib.util import find_spec
from pathlib import Path, PurePosixPath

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
    require(not headers.defects, "invalid package metadata")
    require(headers.get_all("Name") == ["fixmem"] and headers.get_all("Version") == [version],
            "unexpected distribution")
    require(headers.get_all("Requires-Python") == [">=3.10"], "unexpected Python support")
    dependencies = headers.get_all("Requires-Dist", [])
    require(len(dependencies) == 1 and re.fullmatch(r"pyyaml\s*>=\s*6\.0\.2", dependencies[0], re.IGNORECASE),
            "unexpected runtime dependencies")


def archive_bytes(path):
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode), f"expected a regular archive: {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        require(os.path.samestat(before, os.fstat(stream.fileno())), "archive changed during open")
        data = stream.read()
    # Parse the very same bytes whose digest is reported to the operator.
    require(len(data) == before.st_size, "archive size changed during verification")
    return data


def distribution_inputs(directory, version, expected_hashes=None):
    wheel = f"fixmem-{version}-py3-none-any.whl"
    source = f"fixmem-{version}.tar.gz"
    files = [*directory.glob("*.whl"), *directory.glob("*.tar.gz")]
    require({path.name for path in files} == {wheel, source}, "expected exactly the versioned wheel and source archive")
    blobs = {path.name: archive_bytes(path) for path in files}
    digests = {name: hashlib.sha256(body).hexdigest() for name, body in blobs.items()}
    if expected_hashes is not None:
        approved = json.loads(expected_hashes.read_bytes(), object_pairs_hook=unique_fields)
        require(isinstance(approved, dict) and approved.get("sha256", approved) == digests,
                "archive names or SHA-256 digests differ from the expected pair")
    return blobs[wheel], blobs[source], digests


def check_wheel(bundle, version, modules, readme):
    info = f"fixmem-{version}.dist-info/"
    metadata = {info + name for name in (
        "licenses/LICENSE", "METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD"
    )}
    filenames = bundle.namelist()
    require(len(filenames) == len(set(filenames)), "duplicate wheel members")
    require(set(filenames) == set(modules) | metadata, "unexpected or missing wheel members")
    for member in bundle.infolist():
        require(member.orig_filename == member.filename and stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG),
                f"unexpected wheel member type or name: {member.filename}")
        if member.filename in modules:
            require(member.file_size == len(modules[member.filename]), f"stale wheel member {member.filename}")
        else:
            require(member.file_size <= len(readme) + 65536, "oversize wheel metadata")
    for name, data in modules.items():
        require(bundle.read(name) == data, f"stale wheel member {name}")
    require(bundle.read(info + "licenses/LICENSE") == (ROOT / "LICENSE").read_bytes(), "license mismatch")
    package = bundle.read(info + "METADATA")
    check_metadata(package, version)
    require(package.partition(b"\n\n")[2] == readme, "distribution description differs from README")
    headers = BytesParser().parsebytes(bundle.read(info + "WHEEL"))
    require(headers.get_all("Wheel-Version") == ["1.0"] and headers.get_all("Root-Is-Purelib") == ["true"]
            and headers.get_all("Tag") == ["py3-none-any"], "unexpected wheel format or tags")
    require(bundle.read(info + "top_level.txt").splitlines() == [b"fixmem"], "unexpected top-level package")
    scripts = bundle.read(info + "entry_points.txt")
    require(scripts.splitlines() == [b"[console_scripts]", b"fixmem = fixmem.cli:main"], "unexpected entry points")
    rows = list(csv.reader(io.StringIO(bundle.read(info + "RECORD").decode("utf-8")), strict=True))
    require(all(len(row) == 3 for row in rows) and sorted(row[0] for row in rows) == sorted(filenames),
            "incomplete RECORD")
    for name, digest, length in rows:
        if name == info + "RECORD":
            require(not digest and not length, "unexpected RECORD self-hash")
            continue
        body = bundle.read(name)
        encoded = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
        require(digest == "sha256=" + encoded and length == str(len(body)), f"invalid RECORD for {name}")
    return package, scripts


def check_source(bundle, version, modules, package, scripts):
    expected = {"src/" + key: body for key, body in modules.items()}
    for item in [ROOT / "LICENSE", ROOT / "README.md", ROOT / "pyproject.toml", *(ROOT / "tests").glob("test_*.py")]:
        expected[item.relative_to(ROOT).as_posix()] = item.read_bytes()
    egg = "src/fixmem.egg-info/"
    expected.update({
        "PKG-INFO": package,
        egg + "PKG-INFO": package,
        egg + "dependency_links.txt": b"\n",
        egg + "entry_points.txt": scripts,
        egg + "requires.txt": b"PyYAML>=6.0.2\n",
        egg + "top_level.txt": b"fixmem\n",
        "setup.cfg": b"[egg_info]\ntag_build = \ntag_date = 0\n\n",
    })
    index = egg + "SOURCES.txt"
    names = set(expected) | {index}
    prefix = f"fixmem-{version}"
    directories = {str(parent) for name in names for parent in PurePosixPath(prefix, name).parents
                   if parent.parts}
    seen = set()
    for member in bundle:
        require(member.name not in seen, f"duplicate source member {member.name}")
        seen.add(member.name)
        if member.isdir():
            require(member.name in directories, f"unexpected source directory {member.name}")
            continue
        require(member.isfile() and member.name.startswith(prefix + "/"), "unexpected source archive member")
        name = member.name[len(prefix) + 1:]
        require(name in names, f"unexpected source file {name}")
        if name == index:
            listed = sorted(names - {"PKG-INFO", "setup.cfg"})
            require(member.size <= sum(len(path) + 2 for path in listed), "oversize source manifest")
            require(sorted(bundle.extractfile(member).read().decode().splitlines()) == listed,
                    "source manifest differs from archive")
        else:
            data = expected[name]
            require(member.size == len(data) and bundle.extractfile(member).read() == data,
                    f"stale source member {name}")
    missing = {prefix + "/" + name for name in names} - seen
    require(not missing, f"missing source files {sorted(missing)}")


def archives(directory, version, expected_hashes=None):
    wheel, source, digests = distribution_inputs(directory, version, expected_hashes)
    modules = {"fixmem/" + p.name: p.read_bytes() for p in (ROOT / "src/fixmem").glob("*.py")}
    for name in ("cache-sources.json", "event.schema.json", "errors.json", "errors/FIXMEM-OPERATION-001.md"):
        path = "fixmem/contracts/" + name
        modules[path] = (ROOT / "src" / path).read_bytes()
    with zipfile.ZipFile(io.BytesIO(wheel)) as bundle:
        package, scripts = check_wheel(bundle, version, modules, (ROOT / "README.md").read_bytes())
    with tarfile.open(fileobj=io.BytesIO(source), mode="r:gz") as bundle:
        check_source(bundle, version, modules, package, scripts)
    return modules, digests


def installation(version, modules):
    require(sys.flags.isolated and sys.prefix != sys.base_prefix, "use the installation's virtualenv and python -I")
    package = distribution("fixmem")
    location = Path(package.locate_file("fixmem/__init__.py")).resolve(strict=True)
    spec = find_spec("fixmem")
    require(location.is_relative_to(Path(sys.prefix).resolve()) and spec and spec.origin
            and Path(spec.origin).resolve() == location, "source tree shadows the installation")
    require(package.version == version, "installed version mismatch")
    for name, data in modules.items():
        installed = Path(package.locate_file(name))
        require(installed.resolve(strict=True) == location.parent.parent / name and installed.read_bytes() == data,
                f"installed module mismatch for {name}")
    commands = [(entry.group, entry.name, entry.value) for entry in package.entry_points]
    require(commands == [("console_scripts", "fixmem", "fixmem.cli:main")], "unexpected console scripts")
    import fixmem

    require(fixmem.api_info()["packageVersion"] == version, "installed API version mismatch")
    require(all(hasattr(fixmem, export) for export in fixmem.api_info()["exports"]), "missing API exports")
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
    # Delayed allocation can change st_blocks after close without changing
    # the file's contents or timestamps. Settle this fixture before indexing
    # so the stale-input test below isolates a change to the producer.
    with (root / ".pytest_cache/state").open("rb") as output:
        os.fsync(output.fileno())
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
    require(stale_plan["passed"] is False, "stale measured selection accepted")
    require("regeneration inputs changed" in stale_plan.get("error", ""),
            f"unexpected reason for rejecting stale selection: {stale_plan.get('error')}")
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scratch", type=Path, help="existing directory for the installed CLI workflow")
    mode.add_argument("--archives-only", action="store_true", help="verify both distributions without importing them")
    parser.add_argument("--expected-hashes", type=Path, help="trusted JSON map of archive names to SHA-256 digests")
    parser.add_argument("--require-cache-revision", action="store_true", help="verify adoption against FIXMEM_STANDARDS_ROOT")
    args = parser.parse_args()
    metadata = repository_metadata(ROOT, args.require_cache_revision)
    version = metadata["version"]
    modules, digests = archives(args.artifacts, version, args.expected_hashes)
    calls = 0
    if not args.archives_only:
        binary = installation(version, modules)
        with tempfile.TemporaryDirectory(dir=args.scratch) as temporary:
            calls = workflow(binary, Path(temporary).resolve(), version)
    print(json.dumps({**metadata, "python": sys.version.split()[0], "modules": len(modules),
                      "hashesCompared": args.expected_hashes is not None, "installationChecked": not args.archives_only,
                      "sha256": digests, "cliChecks": calls, "passed": True}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, csv.Error) as error:
        raise SystemExit(str(error)) from error
