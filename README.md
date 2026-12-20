# fixmem

## Runtime ownership and operating policy

Runtime owner: `semcod/fixmem`. This package owns RAM/storage inspection and
project `.cache` lifecycle management. It consumes `semcod/fixswap` memory
policy semantics and contains storage rules/retention extraction from
`semcod/fixos`.

Never delete data without an explicit operator-authorized apply operation.
Default all commands to read-only or dry-run and preserve receipts.



## AI Cost Tracking

![PyPI](https://img.shields.io/badge/pypi-costs-blue) ![Version](https://img.shields.io/badge/version-0.3.0-blue) ![Python](https://img.shields.io/badge/python-3.10+-blue) ![License](https://img.shields.io/badge/license-Apache--2.0-green)
![AI Cost](https://img.shields.io/badge/AI%20Cost-$0.18-orange) ![Human Time](https://img.shields.io/badge/Human%20Time-2.8h-blue) ![Model](https://img.shields.io/badge/Model-openrouter%2Fqwen%2Fqwen3--coder--next-lightgrey)

- 🤖 **LLM usage:** $0.1767 (21 commits)
- 👤 **Human dev:** ~$283 (2.8h @ $100/h, 30min dedup)

Generated on 2026-12-19 using [openrouter/qwen/qwen3-coder-next](https://openrouter.ai/qwen/qwen3-coder-next)

---

`fixmem` inspects RAM/swap and storage pressure and owns the project-local
`.cache` lifecycle declaration defined by `wellmanifest/cache`. It extracts the
memory/storage inspection and cleanup-planning concerns that previously lived
in `semcod/fixos` and integrates with the existing `semcod/fixswap` memory
policy instead of duplicating its swappiness controller.

The commands below describe version 0.3.0. See the [changelog](CHANGELOG.md),
[documentation](docs/README.md) and [acceptance report](docs/analysis/acceptance-617e311.md).
Before applying cleanup, preview the operation again with exactly the same
options and pass its `planId` to `--expect-plan`. This also applies to
callers using the Python API through `expected_plan_id`.

## Commands

```sh
fixmem status --json
fixmem status --pressure . --samples 3 --interval 5s --jsonl
fixmem storage [PATH] --json
fixmem cache init [PATH] --artifacts
fixmem cache add [PATH] PATTERN --kind directory --disposition temporary --cleanup after-success --reason "..."
fixmem cache list [PATH]
fixmem cache validate [PATH]
fixmem cache match [PATH] --json
fixmem clean [PATH] --dry-run
fixmem clean [PATH] --apply --yes --expect-plan PLAN_ID
fixmem clean [PATH] --apply --yes --expect-plan PLAN_ID --include-manual  # use the same flag in preview
fixmem clean [PATH] --apply --yes --expect-plan PLAN_ID --allow-unreceipted  # explicit emergency mode
fixmem clean [PATH] --dry-run --image-root ~/vms     # also look there for disk images that use a base from PATH
fixmem clean ~/github --dry-run              # discover all projects with .cache
fixmem clean ~/github --apply --yes --expect-plan WORKSPACE_PLAN_ID
fixmem scan ~/github --json                  # workspace scan
fixmem audit [PATH] --json                   # find undeclared cache/build paths
fixmem audit [PATH] --write                  # merge safe discovered entries into .cache
fixmem audit [PATH] --write --include-review # also write build/dist/node_modules-style review entries
fixmem audit [PATH] --recursive --include-nested # include projects nested inside a project/repository
fixmem audit PATH --incremental --resume --timeout 30s --memory-budget 64MiB --cpu-budget 10s --io-budget 32MiB --json
fixmem discover [PATH] --recursive --include-nested --json
fixmem xdg --json                           # XDG cache/state/data/config roots and cache entries
fixmem integrations --json                  # sibling tool availability and capability boundaries
fixmem observe --json PATH -- COMMAND...    # observe filesystem changes made by a command
fixmem repro PATH --remove REL -- COMMAND... # check a trusted command in a project copy
fixmem optimize PATH --target-free 30GiB --strategy min-regeneration-cost --dry-run
fixmem index PATH --json                    # update incremental .fixmem/index.sqlite3 inventory
fixmem analyze PATH --json                  # find write operations referencing cache paths
fixmem --jsonl COMMAND ...                  # compact one-object-per-line JSON output
fixmem index PATH --max-seconds 30 --json   # stop with a checkpoint; continue with --resume
fixmem index PATH --max-memory-mb 64 --json # stop when RSS exceeds budget
fixmem bench PATH --json                    # cold/warm index benchmark with cleanup
fixmem classify PATH... --json              # classify files/directories (read-only)
fixmem explain PATH --json                  # explain declarations, detection, safety, usage
fixmem cache coverage PATH --recursive      # declared vs discovered coverage
fixmem cache verify PATH --recursive        # structural + semantic validation
```

`.cache` profiles include safe renewable caches (`**/__pycache__`, `**/*.pyc`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `.code2llm_cache`) and for artifacts the reproducible `cache/libguestfs` and `code2llm_output`. Broad `work/*`, `build`, `dist` and `node_modules` rules are intentionally not written by default; `fixmem audit` reports them for review and `--semantic` validation flags them.

The optional `project` field in a v1 declaration accepts 1–128 characters
from `[A-Za-z0-9_.:/-]`, for example `semcod/fixmem`. Omit the field for
an unnamed project. Review any legacy identifier outside that set before
merging. Unknown schema versions are rejected without automatic migration.

`audit --write` and `cache reconcile --apply --yes` add only safe cache
suggestions by default. Review-required suggestions such as `build`, `dist`,
`node_modules`, `target` and `work/*` require `--include-review`. Review
`fixmem cache reconcile PATH --json` for the exact proposed diff, the SHA-256
of each declaration, unused or overlapping rules and up to three examples
of paths matched exclusively by each rule. These counts describe coverage.
They cannot establish whether a file has another copy.

Use `cache reconcile PATH --apply --yes --expect-plan PLAN_ID` to require
the reviewed diff and hashes. Reconcile never drops manual rules. Writers
lock the project and recheck the original bytes just before replacement.
Creation refuses to overwrite an existing name. Editors ignoring advisory
locks can still race the final comparison and rename. Avoid simultaneous
manual edits. Fixmem uses the regular root `.cache` declaration by default.
When `.cache` is a real storage directory, explicit `fixmem cache init PATH`
can create the sibling `.cache.json` declaration. Both names and the storage
directory are protected. A missing alternate reports `CACHE-DIRECTORY-CONFLICT`;
competing, linked or special declaration locations are rejected. The selected
file is bound to the reviewed cleanup and reconcile plan. Workspace validation
includes conflicts in discovered projects and at leaf directories. A storage
directory on a grouping folder without a project marker does not mask its
projects. A known invalid declaration blocks the previewed batch before the
first merge. Later external edits can still interrupt a batch. The location
contract is pinned to [wellmanifest/cache 0.2.0](https://github.com/wellmanifest/cache/releases/tag/v0.2.0).

Discovered filenames are literal. A directory named `unit[1]` becomes
`unit[[]1]` in a suggested pattern, so it cannot match `unit1`. Only
intentional selectors such as the trailing `/*` in reviewed work rules
expand. Names that cannot be represented safely in a bounded POSIX rule
remain visible with `unrepresentable-path` and are skipped even with
`--include-review`.

`fixmem audit` walks a project (or every project under a workspace with `--recursive`, including projects without `.cache`) and reports known regenerable paths that are missing from `.cache`; `--write` merges safe suggestions into the file. `fixmem index PATH --json` maintains a persistent SQLite metadata index at `.fixmem/index.sqlite3` (ignored by `.fixmem/.gitignore`). Scans write new versions only for changed and added rows, retire removed rows and publish the generation in one transaction. An interrupted scan or reset preserves the previous rows. Read errors persist until the directory succeeds on retry. One writer holds the database lock across checkpoints. `--max-files`, `--max-seconds` and `--max-memory-mb` stop a scan with a checkpoint and a `stoppedReason`; `--resume` continues from the saved pending directories and only removes unseen rows after a complete scan. `--reset` rebuilds the root entries, and the command exits non-zero when a scan is incomplete. `fixmem bench PATH --json` measures cold and warm index scans, throughput, peak RSS and removes its temporary benchmark database.

`fixmem bench PATH --max-memory-mb 64 --json` starts a fresh interpreter
for each traversal. Cold means a new private database. Warm means that
the second process reads the same database. Both traverse the tree, and
neither flushes OS caches. Each reports its own elapsed time, PID, peak RSS
in bytes, and available I/O counters. A cold stop suppresses the warm run.
Successful completion requires a stable inventory, valid measurements and
confirmed removal of the private directory. If cleanup fails, inspect
`remainingDirectory` and `cleanupError`. No project cleanup plan is run.
Both `bench` and the opt-in inventory benchmark check for directory
descriptors, descriptor-relative removal and advisory locks before
creating files. A system without these capabilities cannot measure
the shared database safely and returns an error.

`fixmem analyze PATH --json` reports source locations for filesystem operations.
It reads Python ASTs, including assignments, pathlib expressions, simple
f-strings, common standard-library import aliases and literal environment defaults,
and recognizes literal destinations in common JS/TS calls, shell commands
and Make recipes. It distinguishes sources from copy and rename destinations.
Each finding describes the destination kind inferred from the operation
and labels writes, removals and truncation in `evidence.access`. Literal
Python reads appear separately in `readReferences` and share the analysis
limit. Only writes can provide a producer hint. Source hashes, observed
identities and reproduced content digests travel with their evidence.
An inferred kind that contradicts the actual path, or conflicting categories
from different sources, produces `evidenceConflicts` and blocks suggestions.
The text recognizers support a limited subset of Node path joins, shell
assignments and redirections, and single-line Make variables and targets.
For example, `Path("runtime/custom-index").mkdir()` produces review-only
evidence with `cleanup: never`. Unknown names do not count as cache candidates.
Source references cannot prove that a command ran or that its output is
reproducible. The Python analyzer keeps up to eight alternative sets of
bindings through branches. It preserves only shared values when that limit
is exceeded. It marks conditional destinations and follows simple changes
of working directory. Dynamic expressions and unknown directory descriptors
can still hide writes. Syntax errors and undecodable source mark a report
incomplete. Analysis never executes the source or reads environment variables.
Source exclusions appear in `exclusions` with reasons for special files,
symbolic links and the size limit. `summary` gives exact counts, including
`parseErrors` and `exclusionCounts`. The two example lists retain at most
64 items each. The file budget counts excluded source names too.

`classify` shares a process snapshot across the requested paths. A detected
open file protects itself and its directory. When visibility is incomplete
and no holder was observed, `open_by_process` is `null`. These results
remain advisory. Cleanup performs live checks.

The Python analyzer can follow simple path constants imported from
`settings.py`, `config.py` or `paths.py` at the project root and explicit
relative imports from a sibling module. For example, a script can import
`INDEX_DIR` and write `Path(INDEX_DIR) / "vectors"`. An uppercase name
like `RUNTIME = Path("runtime") / "indexes"` also qualifies when the
expression explicitly builds a path. Plain strings still require a path
name such as `INDEX_DIR`. Only small declarative modules in the scan
qualify. Imported destinations always require review.
Reusing their evidence checks the digests of the writer and each contributing
module. Imports from other packages, runtime configuration and chained project
imports remain unresolved.

Each settings file may contribute up to 16 single-assignment path constants
from at most 4 KiB of source. The analyzer buffers up to 1 MiB of scripts
waiting for settings. For larger sets it reopens the extra scripts and
verifies their digests. More than 32 settings modules, 4,096 waiting scripts
or 1 MiB of waiting filenames marks the analysis incomplete.

`fixmem observe PATH -- COMMAND...` runs an operator-supplied command on the
host. Use trusted commands. Observation stores its baseline in a private
temporary SQLite database and leaves the project's index alone. Linux
inotify events can include short-lived writes. The output separates events
from confirmed creations, modifications and deletions. If either inventory
is incomplete the diff is withheld. Per-scan limits include `--max-files`,
`--max-seconds` and `--max-memory-mb`. These can stop a snapshot while
still running the trusted command and returning its exit code.

Private observation can compare two full listings on systems without
inotify or directory descriptors. It rechecks directory identities and
does not follow reparse points. It does not enable persistent indexing
or removal on those systems. The scan memory limit uses current RSS on
Linux, the process working set on Windows and a conservative peak on
macOS. An unavailable measurement stops a limited scan.

Use `--operation-timeout 30s` on `observe` or `repro` to include setup,
execution, scans, verification and optional export. The existing `--timeout`
only covers the command. Linux also supports `--cpu-budget`, `--io-budget`
and `--memory-budget` for the whole operation. Place limits before `--`.
Exhausting a limit before execution prevents launch. A later stop reports
`phase`, `commandStarted`, the exit code if known and any partial export.
Check these fields before retrying. No command is automatically rerun.

These are cooperative limits. Linux samples descendants seen in procfs,
counts shared RSS in each process and collects the worker's CPU and block
counters at exit. Samples can miss brief peaks and detached processes.
When stopping a timed observation on POSIX, fixmem signals the new process
group it owns. The command can still make lasting changes on the host.
Use `repro` for isolated execution of a trusted build.

On Linux, `observe PATH --trace-writes --json -- COMMAND...` runs the
requested command under system `strace` with `--kill-on-exit`. If unavailable
the requested trace fails without a second, untraced attempt. A bounded
pipe collects successful write-family calls with decoded file descriptors,
including child writers. The `writerTrace` section reports task IDs, relative
paths and bytes for project writes. Matching filesystem events include
`writerPids`. The adapter omits write buffers and keeps at most 2,048
path and task pairs or 256 KiB of path bytes. A limit, timeout or unusable
trace marks the observation incomplete. Tracing can slow down the command.
Memory-mapped stores, other processes, renames and zero-byte creations
can lack attribution. An attributed write alone never proves recoverability.

### Checking who produced an unfamiliar output

For a trusted project with a builder that writes `runtime/custom-index`,
save the reports outside the project. The first command runs on the host.
The second runs in the isolated environment described below.

```sh
fixmem observe --json ./project -- python3 producer.py > observed.json
fixmem repro --json --remove runtime/custom-index ./project -- python3 producer.py > rebuilt.json
fixmem audit ./project --analyze --evidence observed.json --evidence rebuilt.json --json
fixmem classify ./project/runtime/custom-index --evidence rebuilt.json --json
```

With JSON output, `observe` sends the child program's stdout to stderr.
Treat reports as private. Raw reports can include command arguments and
captured output. The correlation step copies only the executable name,
source location, operation and verification details into the new report.
Use reports from a trusted source. They are unsigned.

`audit`, `classify` and `explain` accept up to 16 `--evidence` files
of at most 1 MiB each from `analyze`, `observe` or `repro`. The Python
functions also accept `evidence_reports`. A source location is a hint,
observation associates a change with a command interval, and reproduction
checks the current contents against a successful isolated report. If the
command rebuilt several paths, every output must still match, including
when classifying just one of them. Only a verified reproduction sets
`regenerationVerified`. Output names found
only through these reports receive `evidenceOnly` and `cleanup: never`.
Evidence imports never run the reported command or permit `--write`.
See [validation and limits](docs/analysis/scan-integrity-016.md#correlated-output-evidence).

For repeated updates in one Python process, keep an `InventoryWatch` open.
The first refresh walks the tree. A later refresh can use inotify or fall
back to a full scan, with `incremental` and `watchFallback` in the report.

```python
from pathlib import Path
from fixmem import InventoryWatch, open_inventory, audit_project

root = Path("project").resolve()
with InventoryWatch(root) as session:
    baseline = session.refresh(max_files=None, max_memory_mb=64)
    # After the application updates files in the watched project
    current = session.refresh(max_files=None, max_memory_mb=64, capture_changes=True)
    if current["complete"]:
        with open_inventory(current) as inventory:
            report = audit_project(root, inventory=inventory)
```

See the [million-file measurements](docs/analysis/acceptance-617e311.md#measured-single-directory-inventory)
and [notification limits](docs/analysis/scan-integrity-016.md#continuous-observations-and-a-million-files).

`discover`, `audit`, `analyze`, `optimize`, `scan`, `cache coverage`,
`classify` and `explain` share cooperative limits for live and saved
reports. Use `--timeout 30s`, `--memory-budget 64MiB`, `--cpu-budget 10s`
or `--io-budget 32MiB`. Linux supplies RSS and physical storage counters.
A missing requested counter stops the report. `index` accepts the same CPU
and storage limits alongside `--max-seconds` and `--max-memory-mb`.
When a memory limit is active, each declaration and supplied JSON report
may use up to 1/32 of the remaining headroom on disk. This reserves space
for decoding, object allocation and validation. If a valid large input
stops the report, increase the budget for the retry.

The six directory reports also support `--incremental` and `--resume`.
These explicitly enable writing an inventory. `--max-entries` caps the
number of new entries per invocation. For `analyze`, `--max-files` retains
its separate meaning as a source file limit. Retry with `--resume` to
finish indexing or rebuild a stopped report from the same complete
generation. The budget starts fresh each time. Live reports and
`--inventory` leave the tree untouched and can be retried directly.
Cancellation exits with 130. Incomplete budget reports contain no plan
for approval. Run declaration writes separately without limits.
See the [limits and checkpoint behavior](docs/analysis/scan-integrity-016.md#resource-budget-validation).

For `audit --incremental --analyze --memory-budget 64MiB` on Linux, large
Python sources are parsed by an isolated interpreter with a limit on
address-space growth and a bounded response. Project code stays inert.
If the parser runs out of headroom, retry with `--resume --analyze` and
a larger budget. A completed index can be reused for this report. These
cooperative controls do not guarantee a hard process-tree RSS limit.
See the [source analysis measurements](docs/analysis/scan-integrity-016.md#source-analysis-memory).

SQLite inventory keys require UTF-8 paths. An undecodable POSIX filename or
an out-of-range metadata value stops publication with `stoppedReason` set to
`unreadable`. The checkpoint keeps the error and the prior complete generation.
Resume after the affected path or metadata has been corrected. Live discovery
can still report these paths without generating unsafe declarations.

With `--json` or `--jsonl`, argument and runtime errors without a command
report produce a `fixmem.error/v1` object containing `error`, `exitCode`,
`passed: false` and `complete: false`. Interrupted scans keep their own schema
and checkpoint details. Flags after the command separator belong to the child.

Git tracking checks use one anonymous file for paged lookups. A Linux
audit with `--memory-budget` reserves only the remaining headroom for
each Git helper. An index larger than that allowance stops the report
before Git runs. If a limited query fails, the reason is
`git-limited-query-failed`. Check the repository and retry `--resume`
with enough memory. The completed inventory remains available.

Keep the index under `.fixmem/` (the default) or use `--db` outside the
indexed tree. This also keeps SQLite's lock and journal files out of the
inventory. Fixmem checks the database schema before changing journal mode.
A failed scan or interrupted `--reset` keeps the last published rows and
root stamp. An older report cannot be reused while a newer scan is pending.
Interrupted scans with an older checkpoint format can restart traversal.
Use a private index directory with no other writers.
If an unfamiliar `-wal`, `-shm` or `-journal` file accompanies a database,
fixmem refuses to open it for recovery. Keep the database and neighboring
files together for inspection. You can scan into a fresh private `--db`
location without discarding the old state. During normal WAL recovery a
short isolated Python process checks the headers and closes its own file
descriptors. The caller retains its SQLite reader locks.

### Local technology profiles

Use a versioned JSON file to describe unconventional outputs. The example
below identifies a custom index without declaring it disposable.

```json
{
  "schema": "fixmem.profile/v1",
  "name": "local-tools",
  "version": "1.0",
  "outputs": [
    {"pattern": ".custom-engine/index", "kind": "directory", "category": "cache", "producer": "engine"},
    {"pattern": "runtime/*/vectors", "kind": "directory", "category": "generated", "producer": "vectors"}
  ]
}
```

Run `fixmem audit ./project --profile-file tools.json --json`. The same
option works with `classify` and `explain`. Use `file` or `directory`
and a category of `cache`, `dependency`, `generated`, `artifact` or
`evidence`. Profiles accept no command, environment access or cleanup
policy. The loader accepts at most 16 files and 128 rules together.
An output found only through a profile remains evidence with cleanup
disabled. The built-in versioned rules in `profiles.TECHNOLOGIES` pair
literal project markers or lockfiles with possible outputs for Python,
JavaScript, Go, Rust, PHP, Java, Docker, model tools and agents. A project
marker never proves that an output can be regenerated.

The audit and reconcile CLIs skip unrecognized hidden directories by
default. Known names, valid markers and configured outputs are still
checked. Use `--include-hidden` to search deeper, for example
`fixmem audit . --include-hidden --analyze --incremental --memory-budget 64MiB --timeout 30s --json`.
Supplying an evidence report or profile also enables this search unless
you pass `--exclude-hidden`. VCS and protected credential directories stay
excluded from discovery and source analysis. The general metadata index
can still record names and sizes. The Python API retains its existing
`include_hidden=True` default.
Python callers can pass `profile_rules=fixmem.profiles.parse_profile(document)`.

### Reusing a local inventory

```sh
fixmem index ./workspace --max-files 1200000 --json > inventory.json
fixmem discover ./workspace --recursive --include-nested --inventory inventory.json --json
fixmem audit ./workspace --recursive --include-nested --inventory inventory.json --json
fixmem cache coverage ./workspace --recursive --include-nested --inventory inventory.json --json
fixmem scan ./workspace --include-nested --inventory inventory.json --json
```

`analyze`, `classify`, `explain` and `optimize` accept the same option.
Save the report outside the scanned tree. The JSON refers to the local
SQLite database. The CLI acquires a shared lock, rejects incomplete,
superseded or unrelated generations and reads the database without writing
sidecars. Each generation records `profileVersion` and `policySha256`.
Refresh older reports with `index`. A changed built-in policy invalidates
the report and restarts a pending scan or active watch. Project checks
compare device, inode, size, mtime and ctime for declarations and
configuration, including those in nested projects. Additional profile files
are evaluated on each request. Indexed audits reuse file kinds for wildcard
checks and verify the parent directory before and after each listing.
Built-in file discovery filters names in SQLite when no manifest hints or
custom profiles require the full list. New databases include generation
columns in the listing index. Existing schema 7 databases stay readable
without an implicit rebuild. Run `index` again after changes. Timestamp
checks on directory listings cannot detect all in-place edits inside a
measured subtree.
Classification still reads headers and configuration, and planning still
checks live safety conditions. Inventory reuse never enables an apply.
For concurrent readers, use Python's `open_inventory` transaction.

### Space accounting across projects

`scan --include-nested` reports each project's matches and counts shared
files once in workspace totals. The same rule applies to the usage summary
in audit and planning. Individual entries describe all names inside the
match and may overlap. Only single-link files contribute to
`owned_allocated_bytes`. Deleting a name with other links may free no blocks.
The optimizer credits candidates on the target filesystem, using Linux
mount IDs when available. `otherFilesystems` reports excluded candidates
and their sizes. A mount at or below a cleanup candidate blocks its removal.

### Measured regeneration costs

Use a trusted rebuild command in a disposable copy. In this example the
project provides a script that reproduces a declared cache. Save the report
outside the project. It includes the command and captured output, which can
contain sensitive data.

```sh
fixmem repro ./project --input tests/sample.txt --remove .pytest_cache --json -- python rebuild.py > repro.json
fixmem optimize ./project --target-free 30GiB --repro-report repro.json --dry-run --json
```

`repro` requires non-root Linux, Bubblewrap with user namespaces and
/usr/bin/python3. Missing isolation stops execution. The worker sees read-only
/usr, a fresh environment, an isolated network and PID namespace, a 256 MiB
private project filesystem and 16 MiB temporary directory. The running Python
interpreter path and `python` map to /usr/bin/python3. The report names the
actual executable. Use only trusted commands and projects. Ordinary project
files can contain secrets. Per-process limits (512 MiB address space, 30 CPU
seconds) are not aggregate limits across children. The default command
timeout is 60 seconds. Each output stream retains its last 4000 bytes.

For an aggregate limit across the worker and its children, add
`--require-cgroup` or call `run_repro(..., require_cgroup=True)`. This
requires cgroup v2 and a systemd user manager with delegated memory,
process and CPU controls. Fixmem requests one temporary user scope with
512 MiB of memory, no swap, 64 tasks and a combined quota of one CPU.
It verifies those controls before releasing the trusted command and
checks that the group is empty after exit, including on timeout.
`workerCgroup` reports the verified values and is null in the default
mode. If the requested controls are unavailable, the command cannot
start. The scope excludes the host supervisor and its copy buffers.

The copy omits the requested paths, protected state, common credentials,
symbolic and hard links and special files. Crossing a mount boundary fails
the copy. Copy, optional export, original output comparison and regenerated
output comparison each default to 128 MiB and 100000 entries per pass,
shared by all targets. `--keep-sandbox` exports regular files after execution
under `--sandbox-root` (default `.fixmem`). The command never sees that host path.
Before copying, the supervisor checks destination space in blocks and
available inodes. The actual copy enforces byte and entry limits again.
Space may still run out. An interrupted export fails verification and
reports `export.error` and any private directory left in `export.partialPath`.
An exported copy may contain sensitive project data. Protect it accordingly.

`allRegenerated` reports reappearance. `outputChecks` distinguishes a match
from empty, changed, missing or unreadable outputs and from a missing original.
`passed` and `contentVerified` require a successful command, stable inputs
and matching original names, types, executable status and bytes for every
target. Comparison excludes timestamps, ownership and other permissions.
Only a fully successful run produces reusable output digests. Diagnostics
recheck the complete group under one shared limit. Its recorded duration
applies to the whole command.
After the command, `originalsUnchanged` reports a second check of the
live project identity and output contents. Command timing excludes copying
and comparison.

`--input REL` binds a measurement to a local source file. Repeat it for up
to 32 project-relative files, or pass `input_paths` to `run_repro`. The
report also fingerprints recognizable local scripts such as `python build.py`
and common root manifests and lockfiles. The total input limit is 128 MiB.
The checks cover the copy, the host before and after the command, and the
current project when a report is reused. Changes to these files, including
adding or deleting a recognized manifest, invalidate the measurement.
The input report binds the argument list, records the system executable's
local file identity, or hashes a project executable and checks its execute
permission. A changed program or unsupported executable location prevents
reuse. Older reports without these checks need a fresh run.
Explicitly include imported modules, scripts behind wrappers, configuration
and data that the command reads. Runtime dependency discovery is incomplete.

`optimize` only plans. It never runs the recorded command. Supply trusted JSON
reports with repeated `--repro-report` options (up to 16) for a median duration.
Eligibility still comes from live cleanup checks. A measurement covers a
single output in the same project with matching paths, inputs and content.
Other candidates and older reports without input fingerprints use labelled
heuristic costs. Refresh measurements after toolchain or environment changes.
Offline timing excludes downloads. Reports are unsigned.

Each reproduced output must contain data. An identical empty file or a
directory containing only empty files can reappear with `allRegenerated`
true, but its output check reports `empty` and the run stays unverified.
This also applies when rechecking an older report for planning.

Use `optimize --require-offline-repro --repro-report FILE` to restrict the
selection to current single-output measurements. Repeat `--repro-report`
for more paths. Without a matching report, strict mode leaves the path out
and counts it in `excludedUnverified`. A successful isolated rebuild used
zero network download bytes in that run. Heuristic rows report unknown
download cost as `null`. The planner never probes the network.

Single-output measurements report the median elapsed time, sample range,
latest available verification date and median CPU seconds and block I/O
counters for the isolation worker. These counters include launcher work.
They do not measure bytes downloaded or writes to a memory-backed filesystem.
Missing measurements remain null. A matching report whose required sources
have disappeared or changed excludes the affected path even outside strict
mode, unless a current verified sample supersedes it.

Paths containing measured inputs, scripts or manifests stay out of the
selection and appear in `retainedRegenerationInputs`. Measured rows bind
the current tool, input file names and digests, and the reproduced output.
The plan omits command arguments and captured output. Plan review checks
these dependencies again without executing the producer. Regenerate older
measured plans without these checks before applying them.

The default strategy is min-regeneration-cost. `selectionMethod` reports
whether the selection minimized the supplied costs at nanosecond precision
or used a bounded greedy fallback. The latter warns that a cheaper combination
may exist. All plans require operator review. Use largest-first to prioritize
space. --include-manual includes reviewed manual entries. --image-root and
--allow-unverified-open-files have the same meaning as in clean. The command
exits nonzero when the free-space target is unreachable.

### Apply a reviewed selection

Save the optimizer's JSON outside the project. Inspect `selected`, the policy
options and `planId`. Preview the saved selection with the existing clean command.

```sh
fixmem optimize ./project --target-free 30GiB --json > selection.json
fixmem clean ./project --optimization-plan selection.json --dry-run --json
```

Only after reviewing the operations, supply the independently recorded ID.

```sh
fixmem clean ./project --optimization-plan selection.json --expect-plan "$REVIEWED_PLAN_ID" --apply --yes
```

Repeat the same `--depth`, `--image-root`, `--include-manual` and
`--allow-unverified-open-files` settings. The plan must be a complete,
achievable report up to 8 MiB. Its ID binds the full JSON object except
the ID itself. It is an integrity check. Keep the approved ID separate from
the unsigned file. Fresh cleanup checks for all selected projects must pass
under their locks before removal begins. New candidates stay out of scope.
Free space can change after planning. Execution never recalculates the
selection or substitutes other files. The receipts record the reviewed ID
and actual operations. A later I/O failure can leave partial results.


`fixmem xdg --json` resolves XDG roots and lists reviewable cache entries.
State, data and configuration roots take precedence over nested caches.
Cleanup blocks both paths within a durable root (`xdg-durable`) and
directories containing one (`contains-xdg-durable`). An unresolved home
or root blocks removal with `xdg-unverified`. Fixmem checks the roots again
before removal in case an alias moved after the plan was reviewed.

`fixmem discover PATH --recursive` lists project roots without requiring `.cache`; add `--include-nested` to include projects inside a monorepo or repository. Directories containing a valid `CACHEDIR.TAG` signature are reported as `source: cachedir-tag` cache candidates, require review before `.cache` is written, and are classified as `generated` / `cleanup: manual`. CLI commands recognize projects without `.cache` from standard repository manifests, while a directory that only groups nested projects is treated as a workspace. `--depth` counts the root as depth 0 and is exact.

Audit lists actual matches, unmatched patterns and examples of overlapping
rules in `declarationChecks`, `unmatchedPatterns` and `declarationIssues`.
Each rule counts every invalid match in `invalidCount`. Its `invalid`
sample contains the first 64 paths in lexical order. Each overlap includes
up to three examples. A conflicting descendant policy blocks a broader
suggestion even with `--include-review`.
Retention applies to the whole declared subtree. A generated child cannot
override an evidence, durable or protected ancestor. A retained child also
prevents cleanup of its parent. A directory named `.cache` is reported as
a conflict and preserved, even with `--force`. Repeating a merge with no
changes preserves the declaration file and its modification time.
Use `--recursive --include-nested` on `audit` or `cache reconcile` to
keep each subproject's suggestions in its own declaration. The preview
and the live recheck under the write lock use the same project boundaries,
including projects identified only by their manifest.

Pass a physical project path to declaration updates, incremental audits,
observation and cleanup. These operations reject a linked root or ancestor
before following it. This includes a link immediately before a `..`
component. `cache validate` and `cache verify` reject links even when
invoked directly on the declaration file.

When PATH has no root `.cache`, `fixmem clean` and `scan` discover descendant projects with a regular `.cache` up to `--depth` (default 4). Workspace planning shares a single open-file snapshot and Git index across all projects. During apply, each project first writes its own receipt under `.fixmem/receipts/`. Before the first removal, fixmem takes a fresh shared snapshot and checks Git, Compose, the selected contents and any measured regeneration inputs again. A new protection on any selected path stops the whole group. Keep other writers quiescent during cleanup. Individual paths are checked again during removal, but the operation cannot lock out arbitrary external processes.

`classify`, `explain`, `cache coverage` and `cache verify` are read-only diagnostics; they never delete or modify project data.

`explain` checks matching rules on the target, its ancestors and its subtree.
`safety.processVisibility` distinguishes a complete or incomplete live process
check from an unverified path. `removableByClean` refers to eligibility under
the default policy at inspection time. It does not grant permission, predict
future state or replace the full project plan. Unrestricted patterns such
as `?*`, `**/*?` and `*/*` block planning as well as `*` and `**/*`.

`fixmem clean` defaults to a dry run. Choose one of `--dry-run` and `--apply`.
Applying a plan requires both `--yes` and `--expect-plan PLAN_ID`. Only paths
declared `temporary` or `generated` can qualify. The `skipped` list gives
the reason for each retained path.

- `manual-review`: the entry says `cleanup: manual`; add `--include-manual` after reviewing the dry run;
- `success-unverified`, `run-failed`: a `temporary` entry with `after-success` needs a JSON file directly in the folder with `passed`, `ok` or `success` set to `true`, and none set to `false`;
- `disk-image-in-use`, `disk-image-unverified`: a qcow2 image elsewhere in the project uses a base from this path, or part of the project could not be read to rule that out;
- `database-file`: a database is anywhere inside (rebuildable tool caches such as `.mypy_cache` are exempt);
- `open-files-unverified`: open files of processes owned by other users cannot be read; by default cleanup is blocked until the operator explicitly acknowledges this with `--allow-unverified-open-files`;
- `git-tracked`, `nested-repository`, `protected-path`, `foreign-mount`, `symlink`, `unsafe-path`, `open-by-process`, `unreadable-content`;
- `contains-skipped-path`: something inside it has to stay.

Review the dry-run JSON and pass its `planId` to the apply command. Callers
of `apply_cleanup` and `apply_workspace_cleanup` must also supply
`expected_plan_id` alongside `confirmed=True`. A missing or stale ID returns
`plan-mismatch`. Recreate previews made before this update. The ID covers
the project identity, exact declaration bytes, manual selection, image roots,
open-file acknowledgement, workspace depth and the checked names and metadata
throughout each candidate tree, including inode, file kind, link count,
size, mtime and ctime. It does not hash file contents. The final validation
uses a temporary SQLite table with a small page cache. Unreadable metadata
or a failed temporary write prevents that operation. New names never trigger
another sweep. A late change can leave a partly emptied directory and a
failure in the receipt. Stop other writers before applying a plan.

A temporary run requires clear success evidence. Each top-level JSON file
must be a readable regular file up to 1 MiB with valid, unambiguous JSON.
A non-boolean result field, duplicate key or malformed report blocks cleanup.

Only known qcow2 backing relationships are followed. Use `--image-root`
for overlays outside the project. Open-file visibility depends on the
current process namespace and permissions. A restricted or unreadable
`/proc`, an incomplete process list or a failed descriptor lookup can
block cleanup. On POSIX systems without `/proc`, fixmem looks for `lsof`
in the system executable directories. It checks escaped filenames and
treats ambiguous control characters, truncated output, an unprivileged
query, an empty result or a warning as incomplete visibility.
`--allow-unverified-open-files` acknowledges visibility gaps. Paths known
to be open still stay protected.

Read-only matching and measurement have path-based fallbacks. On Windows,
fixmem reads file identities directly and excludes directory reparse points
from traversal. If allocated block counts are unavailable, fixmem reports
logical bytes and credits zero bytes toward a free-space goal.
Declaration updates, persistent indexing
and protected receipts require the corresponding directory descriptors or
file locks. Removal requires descriptor-relative traversal and deletion.
Where these are unavailable the plan reports `applySupported: false`
and apply fails with `cleanup-backend-unsupported`. On Linux a mount
between the project root and a selected path blocks that selection, even
on the same device. Keep other writers out of the selected trees while
applying a plan. Rechecking directory identities reduces the window for
concurrent replacements and cannot eliminate every filesystem race.
If descriptor-relative removal is available but `flock` is missing,
the exclusive `.fixmem/cleanup.lock` file may survive a process crash.
Fixmem leaves a replaced lock or state directory untouched.

Workspace and optimizer applies acquire all selected project locks and write
initial receipts under `.fixmem/receipts/` before the first removal. Set
`FIXMEM_EMERGENCY_DIR` to use a fallback location. A failed receipt or
progress write stops execution unless the operator explicitly chooses
`--allow-unreceipted`. An interrupted run cannot roll back prior removals.

For a `started` receipt, inspect its `progressFile`. Check the `approvalId`
and `planId`, then take the first `completedCount` names from `planned` as
completed. A non-null `activePath` may have been partly or fully removed.
Inspect it before planning again. A final receipt lists `removed` and `failed`.
`freed_owned_allocated_bytes` estimates blocks owned by the removed entries.
`observedFreeDeltaBytes` is the signed filesystem change between the two
free-space samples, or null when unavailable. Concurrent activity and shared
extents can change the result. Avoid summing overlapping measurements.

An exclusive lock on the project folder (`flock`) prevents concurrent `fixmem clean --apply` runs. It needs no disk space and ends with the process, so a full disk or a killed run never leaves the project locked. On hosts with descriptor support, removal walks parent components with `O_NOFOLLOW` directory descriptors, deletes entries relative to those descriptors and rechecks identities, mount boundaries and protected content before removing the checked entries.

## Python and CLI consumers

Import public functions from `fixmem`. Use `fixmem.API_VERSION` or
`fixmem.api_info()["apiVersion"]` to check the API and `api_info()["exports"]`
to check optional capabilities. The v1 contract accepts earlier positional
and named arguments. Inventory readers, live watches and reproduction are
available as `open_inventory`, `InventoryWatch` and `run_repro`. For apply,
supply both `confirmed=True` and the reviewed `expected_plan_id`. Older
callers omitting the ID must preview and review a new plan.

Use `--jsonl` before the child separator for one compact JSON object on
stdout. Parse the `schema` field, tolerate additional fields and check
`complete` or `passed` where supplied. Child output from `observe` goes
to stderr. A completed audit may still report findings. A budget stop,
refused action or unreachable optimization goal exits 1. Invalid arguments
or missing approval flags exit 2. For compatibility, JSON requests to
`observe` and `repro` retain exit 1 for invalid options after the project path.
Cancellation of a budgeted operation
exits 130. A completed observation returns the child's exit code.

The [acceptance report](docs/analysis/acceptance-617e311.md) records the consumer
and offline installation tests. Treat command output as local operational
data, since plans and observation reports may include paths or arguments.

`fixmem status --pressure PATH` samples aggregate RAM, swap, commit use,
Linux memory and I/O PSI (full avg10), available disk space and inodes.
Unavailable signals are null. Disk usage includes space reserved from the
caller. Supply `--inventory REPORT --max-index-age 3600s` to check a saved
index timestamp, root and generation on each sample. A current result
does not attest that deeper files are unchanged. No scanning, process names
or swappiness recommendation are included. The command stays in the foreground
for 1 to 1000 samples, waiting `--interval` after each completed sample except
the last (default one sample, one second between samples). JSON returns
`fixmem.pressure-series/v1`. JSONL flushes one `fixmem.pressure/v1` per sample.

`fixmem integrations --json` reports whether sibling commands (`fixos`, `fixswap`, `hostguard`, `wellman`) are available on PATH and documents capability boundaries. The default does not execute those programs.

Use `--probe` only with trusted tools on PATH. The following examples
run explicit local queries. They do not install tools or change swap.

```sh
fixmem integrations --probe fixos --root . --probe fixswap --probe wellman --timeout 4s --json
fixmem integrations --probe hostguard --hostguard-policy POLICY.json --json
fixmem status --pressure . --hostguard-policy POLICY.json --samples 2 --jsonl
```

Each probe shares a deadline between negotiation and the query (default
4 s, up to 60 s). It requires non-root Linux, unprivileged user namespaces,
`/usr/bin/bwrap` and `/usr/bin/prlimit`. The process gets a read-only host
view, private temporary space, isolated networking and a minimal environment.
It can still read host files. Use the separate reproduction backend for
testing producers. The adapter caps stdout at 256 KiB per invocation and
discards stderr. It returns validated summary fields. A missing tool, old
version, invalid response, partial scan, timeout or other failed probe sets
a per-tool status and returns exit 1. There is no unconfined retry.

| Tool | Negotiated range | Local capability |
| --- | --- | --- |
| fixos | 2.8.0 to below 3.0.0 | Storage triage v1 for one root, at most 256 entries and one second of scanning |
| fixswap | Contract 0.9.5 to below 0.10.0 | OpenAPI local memory status and a read-only status result with apply disabled |
| hostguard | 0.1.x | Policy v1 and aggregate snapshot v1 through `check`, returning counts from a proposed cycle |
| wellman | 0.25.0 to below 1.0.0 | Registered standard count and presence of the cache pack |

Use an observe-only live-host policy without kill or block grants. No process
list, event delivery or enforcement is enabled. Repeated pressure samples
use at least the policy interval. The policy is read once per invocation.

### Local operation history

The existing `clean`, `optimize`, `index`, `observe` and `repro` commands
can append a local [wellmanifest/logs](https://github.com/wellmanifest/logs)
stream when explicitly given `--event-log`. Choose an existing private
directory outside the operation root. Use the filename `fixmem.jsonl`.
The following example previews cleanup and inspects its history.

```sh
fixmem clean "$project" --dry-run --event-log "$private/fixmem.jsonl" \
    --correlation-id PLF-016 --idempotency-key example-preview-1 --json
fixmem integrations --replay "$private/fixmem.jsonl" --json
fixmem integrations --replay "$private/fixmem.jsonl" --projection planfile --jsonl
fixmem integrations --replay "$private/fixmem.jsonl" --projection koru --jsonl
```

The writer needs POSIX file locks and no-follow descriptors. It holds a
nonblocking exclusive lock and checks the existing chain before dispatch.
Supply a stable, distinct key for each request. Reusing the key in this
stream stops before dispatch, including after an interrupted request. With
no key a new one is generated for each invocation. Reuse a correlation ID
across related requests. Use `PLF-` or `ticket-` followed by 1 to 12 digits,
or a 32-character lowercase hexadecimal ID. The stream excludes paths,
arguments and raw command output. Use nonsensitive identifiers.

An apply event follows independent live validation and operator confirmation.
An event can never authorize removal. A cleanup receipt reference hashes the
canonical JSON list of project receipts in execution order. If the final
append fails, check `operationResult` in the error report and inspect local
receipts before retrying. An unfinished request has an uncertain outcome.
The SHA-256 chain detects inconsistent records. Preserve the last trusted
head separately to detect truncation or replacement of a valid prefix.
Keep the stream private and archive it before 4,096 records. New operations
reserve capacity for four events. Deduplication is scoped to one stream.

Replay checks the entire chain before exposing any records. It never runs
the recorded commands or contacts a service. The Planfile projection
produces evidence request bodies with the event ID as the idempotency key.
The Koru projection produces stdio events with schema version 1.0.
JSONL returns one object per event for either projection.

## Checking the cache contract

The package includes `fixmem/contracts/cache-sources.json` with SHA-256
digests of the schema, specification, example and two reference checkers
used by the compatibility tests. To compare trusted local copies of
`wellmanifest/cache` and `wellmanifest/wellman`, point
`FIXMEM_STANDARDS_ROOT` at their common parent. The test needs
`jsonschema` in the test interpreter.

```sh
python -IB -m unittest discover -s tests -p test_cache_contract.py -v
```

For release verification, `tests/verify_distribution.py --require-cache-revision`
also checks that the cache checkout has the exact adopted commit and
that its tracked files match the tested bytes. This check is offline.
It relies on the release operator to supply a trusted checkout. The
current adoption is pending, so a local compatibility pass cannot
authorize publication.

## Checking release artifacts

From a trusted checkout, check the wheel and source archive before installing
either one. Put exactly one pair in the artifact directory and supply the
approved hashes from an independent source.

```sh
python -IB tests/verify_distribution.py --artifacts "$artifacts" \
  --archives-only --expected-hashes "$approved_hashes"
```

The JSON input maps both filenames to their SHA-256 digests, either directly
or in the `sha256` field of a trusted report. Omitting `--expected-hashes`
produces a local comparison against the checkout and reports the digests.
This alone cannot establish the origin of a release.

After checking the pair, install each archive separately in a fresh Linux
environment. Run the same command with that environment's Python, replacing
`--archives-only` with `--scratch "$scratch"` for an existing writable
directory. This checks the installed modules and runs the CLI against
disposable fixtures. For a release, also pass `--require-cache-revision`.

## Ownership boundaries

- `semcod/fixswap` owns swap preference policy and bounded page recovery.
  `fixmem` reads the same memory/swap facts and reports the compatible policy
  decision without changing kernel settings.
- `semcod/fixos` keeps system diagnostics; its storage decision rules and
  date-partition retention scanner were extracted into this package.
- `wellmanifest/cache` owns the `.cache` document contract; `wellmanifest/wellman`
  validates it; `wellmanifest/new-project` declares it as a required project
  file.
- `fixmem` never deletes project data unless an operator explicitly runs an
  apply command with confirmation. See [docs/architecture.md](docs/architecture.md).


## License

Licensed under Apache-2.0.
