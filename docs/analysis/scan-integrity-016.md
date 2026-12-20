---
{
  "schema": "wellmanifest.docs/document/v1",
  "id": "scan-integrity-016",
  "kind": "analysis",
  "version": 1,
  "title": "Scan integrity validation",
  "status": "draft",
  "owner": "semcod/fixmem",
  "scope": "repository",
  "created": "2026-12-20",
  "updated": "2026-12-20",
  "review_after": "2027-01-20",
  "source_revision": "77f463aeda072f03a36b8ee305d91324befa3be3",
  "affected_repositories": ["semcod/fixmem"],
  "evidence": [
    "repo://semcod/fixmem/tests/benchmark_inventory.py",
    "repo://semcod/fixmem/tests/benchmark_git.py",
    "repo://semcod/fixmem/tests/test_worker_scope.py"
  ]
}
---

# Scan integrity validation

<!-- docs:section question -->
Can fixmem preserve a complete inventory after a failed scan and keep
cleanup decisions tied to the files an operator actually reviewed?

<!-- docs:section scope -->
These are historical Linux measurements for ticket 016, including trial
implementations that preceded the local candidate.

See [the follow-up acceptance report](acceptance-617e311.md) for the
checklist supplied after these measurements.

<!-- docs:section method -->
The tests use disposable workspaces, controlled interruptions and separate
processes to measure peak memory. Each experiment below gives its own inputs.

<!-- docs:section evidence -->
The inventory and Git benchmark drivers and the worker tests named above
provide reproducible inputs for the measurements. The distribution section
records the digests of the local test artifacts.

<!-- docs:section facts -->
## Earlier results for ticket 016

The local candidate on 20 December 2026 is `77f463a`, based on upstream
`617e311`. The package remains at 0.2.6. This report describes local tests.
Publication and deployment require separate approval.

| Area | Checked behavior | Evidence |
| --- | --- | --- |
| Inventory | A failed reset keeps the complete generation. Resuming retries failed directories and preserves scan errors. | [SQLite generations](#versioned-inventory-schema-7) |
| Safety | Links, special files, incomplete process visibility and retained descendants block unsafe operations. | [Declaration safeguards](#declaration-and-receipt-safeguards) |
| Detection | A script can import a path constant from a scanned settings module. The writer and settings must still match when evidence is reused. | [Producer evidence](#correlated-output-evidence) |
| Regeneration | A trusted, isolated worker must reproduce all selected outputs. A changed input invalidates a measured selection. | [Worker limits](#aggregate-worker-checks-on-linux) |
| Scale | One million files in one directory took 19.734 s to index. Peak RSS for the complete benchmark was 28.96 MiB. | [Wide directory](#one-directory-with-a-million-files) |
| Output | The 50,000-row JSON sample peaked at 40,448 KiB with the report already in memory. | [Output measurements](#output-memory) |

The [million-file benchmark](#one-directory-with-a-million-files) used
empty files. The 0.031 s update required a continuously attached Linux
watcher. A stand-alone warm scan took 13.950 s. Validation of the million
matches took additional time. The 64 MiB request is a cooperative budget.
[Git](#large-git-index) and [Python source parsing](#source-analysis-memory)
can require a larger budget to finish a report after checkpointing.

The installed wheel also indexed this checkout in a private database
outside the delivery worktree. It recorded 1,239 entries. A recursive audit
reused that inventory. Live and indexed source analysis each checked 92
files and agreed on the summary. A separate live `clean --dry-run` withheld
all 419 matches when process visibility was incomplete. No cleanup was
applied to the checkout.

### Linux test matrix

The suite ran with `FIXMEM_TEST_CGROUP=1`. Each isolated installation
used the same locally built wheel and a separate virtual environment.
[Distribution verification](#distribution-verification) checked 39 modules,
the source archive and the installed commands without fetching packages.

| CPython | Passed tests | Passed subtests | Suite seconds | Installed CLI checks |
| --- | ---: | ---: | ---: | ---: |
| 3.10.20 | 371 | 232 | 49.44 | 20 |
| 3.12.13 | 371 | 232 | 65.51 | 20 |
| 3.13.12 | 371 | 232 | 39.67 | 20 |

SHA-256 of the tested local builds

| Archive | SHA-256 |
| --- | --- |
| `fixmem-0.2.6-py3-none-any.whl` | `ae7765efe17b87b18d10d9bf26d102a3a327d5db5c85102a187b476021073abe` |
| `fixmem-0.2.6.tar.gz` | `de1979ca0fa40f033a5b5835c7e5cddb22cad8d50b751872580167a57a62d2a9` |

### Regeneration and eligibility

An unfamiliar output remains evidence for review. Static references,
Git ignore rules, observations and successful reproduction cannot grant
permission to delete it. With `--require-offline-repro` the planner selects
only candidates with a current single-output measurement. It protects
the recorded inputs, tools and manifests. A joint run can verify multiple
outputs but supplies no individual regeneration times. A changed sibling
invalidates the group's proof. Saved selections still need live safety
checks and explicit operator approval.

Tests ran on Linux with trusted commands. Independent evaluation of
untrusted builds, native macOS and Windows checks, transitive dependency
discovery and costs of network-dependent recovery are outstanding. Host
adapters, standard adoption and published package checks remain separate.

## Earlier validation milestones

The sections below record successive implementations. The current schema
is version 7. Earlier timings, schema numbers and test counts are historical.

The first phase built on c384e26. The regression suite covers interrupted and
unreadable scans, reset and resume, unsafe index paths, special files, links,
file age, visibility, declaration coverage, nesting and tag signatures.

A local Linux smoke test created 50,000 names for one empty inode in a single
directory. Two calls to build_index in one Python process took 0.626 s and
0.655 s. The second reused all 50,000 entries. Process peak RSS was 24,888 KiB
after each call. This sample covers wide directory traversal. It does not
establish a memory bound, cold-cache throughput or million-file performance.

Schema v3 keeps pending directories in SQLite. An older JSON checkpoint
requires a fresh scan. Version 3 checked limits between directories. The scanner
retries a failed directory on resume and leaves previous rows in place until
the generation completes. Concurrent filesystem replacement after index path
validation remains outside the guarantees of the SQLite path checks.

## Project evidence

Audit and classification include a profile version, category, Git status,
evidence and regenerationVerified. The last field stays false until a rebuild
has actually been verified. Git ignore rules are queried only for paths already
identified through another signal. A tracked descendant protects the whole
candidate from suggestion writes, including writes with --include-review.

Discovery reads up to 512 KiB per root manifest and skips larger inputs.
Supported settings include Ruff cache-dir, mypy and pytest cache_dir,
Jest cacheDirectory and coverageDirectory, and package config.cacheDir.
Python 3.10 supports a subset of TOML with simple single-line literal settings.
Default Makefile discovery recognizes a literal target followed by a
tabbed recipe and excludes explicitly phony targets. Opt-in source analysis
also recognizes literal assignments and simple recipe destinations.
Neither evaluates shell expressions or imports project code.
Custom output suggestions require manual review.

For example, a project with an existing .custom-engine/index directory and
the following pyproject.toml setting reports Ruff as a possible producer.

```toml
[tool.ruff]
cache-dir = ".custom-engine/index"
```

The declarationChecks array reports a count and invalid paths per pattern.
An absent optional output is allowed. A symlink, special file or wrong kind
fails semantic validation. Directory locks serialize cooperating fixmem
writers across atomic replacement. External editors can bypass these locks.

After integrating main through 95393ae, the local suite passed 98 tests,
including simultaneous merges of 24 declarations by eight workers.

## Compose safeguards

The standard compose and docker-compose YAML files and their override files
at the project root are inspected using PyYAML. A host bind protects its
source, descendants and enclosing directories, including during planning.
Named volumes and tmpfs mounts are counted separately. Unresolved bind
variables, aliases, includes, extensions via extends, unreadable files or
documents above 512 KiB block cleanup planning for that project. This is
static inspection. It cannot see arbitrary files supplied with docker compose
-f, live mounts or overrides outside the inspected project.

## Shared measurements

Schema v4 stores blocks in 512-byte units, ctime in nanoseconds, link count
and a mount ID from Linux mountinfo when available. Upgrading starts a new
scan instead of resuming a partial older generation. Inventory rows are
preserved until the new scan completes.

Use a completed scan explicitly when computing several reports.

```python
from pathlib import Path
from fixmem import audit_workspace, build_inventory_index, open_inventory

root = Path.cwd()
scan = build_inventory_index(root)
if scan["complete"]:
    with open_inventory(scan) as inventory:
        usage = inventory.unique_usage()
        report = audit_workspace(root, recursive=True, inventory=inventory)
```

The same inventory argument works with audit_project, classify_path,
cache_coverage and optimize_plan. The reader rejects incomplete or superseded
generations when opening the database. It checks the measured path's inode, device and ctime before reuse.
A change deep inside a directory may leave that directory's ctime unchanged.
Refresh the index after writes. Safety checks still run live.
Apply builds its own plan. unique_usage groups regular files by device and
inode across the indexed tree. It measures disk usage, not reclaimable space.

### Million-file run

On Linux, two consecutive scans used 1,000 directories containing 1,000
distinct empty regular files each. The process ran at reduced priority with
max_files=1100000 and max_memory_mb=64. Both scans completed.

| Scan | Seconds | Reused entries | Peak process RSS (KiB) |
| --- | ---: | ---: | ---: |
| Initial | 14.935 | 0 | 24,776 |
| Repeat | 14.574 | 1,001,000 | 24,928 |

The data was freshly created and the OS cache was not flushed. The second
pass still traversed every directory. This measures the v4 scanner before
the later API integration. It does not establish a hard memory bound.
After integration through b9a576c, 117 tests passed on Python 3.12. The local wheel passed ZIP integrity, module inclusion and dependency metadata checks.

## Incremental audit with schema v5

```sh
fixmem audit ~/github --recursive --include-nested --incremental \
  --timeout 30s --memory-budget 64MiB --resume --json
```

The same options work with `fixmem cache audit`. An explicit incremental
audit updates the inventory under the workspace root's .fixmem directory.
It never writes declarations. Run a separate live audit for --write.

- A fresh generation still visits the filesystem. Completed scans use
  SQLite child listings for discovery and indexed sizes for reports.
  Manifest reads, Git checks, cache tags and declaration globs remain live.
- --resume implies --incremental and starts a fresh generation if there
  is no checkpoint. A changed root or partial directory restarts the
  generation and sets restartedAfterChange. The v4 to v5 upgrade retains
  inventory rows and starts a new scan to record parent directories.
- --max-files counts entries processed in this invocation. Resume reopens
  the partial directory and skips previously indexed names by generation.
  With very short timeouts, rereading the prefix can consume the whole
  budget. Increase --timeout if a resumed scan makes no progress.
- --timeout accepts seconds, optionally suffixed with s. --memory-budget
  accepts byte sizes such as 64MiB. During indexing the clock is checked
  per entry and RSS is sampled at directory boundaries and every 128
  entries on Linux. SQLite operations, blocking filesystem calls and
  report generation can exceed these soft scan limits.
- A budget stop or unreadable directory returns status 1 with complete
  false and stoppedReason. No partial candidate list is emitted.
  Before reading a stored listing, fixmem checks directory identity and
  timestamps. A stale listing requires a fresh scan. In-place file changes
  can leave parent timestamps unchanged, so refresh after external writes.

A CLI smoke test used 100,000 empty files in ten directories plus a project
manifest and an empty pytest cache. The first call stopped at exactly 4,321
entries. The next invocation processed the remaining 95,691 entries in the
same generation and emitted the completed audit. Peak child RSS was 25,772
KiB in that run.

## Regeneration cost validation

Ticket 016 integrates portable cleanup checks and reproduction through main
617e311. A local CLI test recreated an identical ten-byte cache file in
0.031822102 seconds. The dry-run plan used that value. Changing the file
invalidated the sample and restored the 30-second test-cache heuristic.

The Python API accepts reports from run_repro through the repro_reports
argument of optimize_plan. Reports must come from a trusted source. Content
comparison does not authenticate timing data. Multiple matching samples use
their median. A multi-target run has no per-path timing attribution and
therefore does not qualify. Only candidates admitted by current cleanup
checks are eligible. Comparison reads all bytes for matching candidates.
Subsequent FM-101 to FM-103 changes require an unprivileged Bubblewrap worker.
The operator still needs to trust the project and command. The worker can
read project data and system software. Resource limits apply per process.

The integrated Python 3.12 suite passed 148 tests and 11 subtests.

## Resource budget validation

CPU time is measured by the process clock. The optional Linux storage budget
uses the sum of read_bytes and write_bytes in /proc/self/io. Cached reads
are excluded. Missing counters stop a requested check. During SQLite writes
the scanner reserves half the I/O budget for checkpointing the write-ahead
log, scales the page cache and samples more frequently after bursts.

These are cooperative limits. Blocking calls, final commits and serialization
may exceed them. CPU time spent by separate helper processes is excluded.
A stopped report emits no partial candidates. Resume restarts reporting
against the pinned generation, reindexing if the root or a visited listing
changed. The report itself is rebuilt from the beginning.

A three-call Linux test indexed 32,034 entries in one generation. A CPU
budget of 0.05 seconds stopped after 2,023 entries with 0.0533 seconds
measured including checkpoint work. The next 1 MiB I/O budget processed
913 entries with 928 KiB measured. A larger budget completed the remaining
29,098 entries. Before bounding the SQLite cache the same 1 MiB test
measured 5,193,728 bytes. Python 3.10, 3.12 and 3.13 each passed 158 tests
and 11 subtests for this change.

## Transactional recovery and portable cleanup

Schema v6 stages a scan separately. A failed directory retains its error
until a successful retry. An interrupted reset leaves every published row
unchanged. A fresh generation discards older staging for that root. Upgrades
discard older pending queues because they lack separate staging. Inventory
reports still reject superseded generations. The writer holds a nonblocking
file lock across directory commits. Linux pins the database directory through
/proc/self/fd during setup. Use a trusted database directory. SQLite opens
sidecars by name and path checks cannot prevent every concurrent replacement.

A Linux test with 1000 directories and one million distinct empty files
completed both scans under a 64 MiB sampled RSS budget. Peak process RSS
was 27216 KiB. The initial scan took 22.954 seconds. The second reused
metadata for 1001000 entries and took 65.297 seconds. The SQLite file
reached 546160640 bytes. Other tests ran concurrently. These measurements
include publication and show its cost. Staging and replacing rows adds
write traffic even on an unchanged tree. The final transaction can exceed
cooperative limits. Further work should reduce that cost.

Subsequent FM-111 testing exposed a race in a moved parent during
descriptor-relative removal. The updated checks compare the parent of
each operation with its current name. A simulated platform without
descriptor-relative removal can still plan but cannot apply. A Linux
test also mounts a read-only fixture below a project in a private namespace.
Even though both have the same device ID, the nested candidate stays
protected. Native macOS and Windows validation remains open.

## Unknown write destinations

A trusted Python fixture created runtime/custom-index and wrote a payload
under it. Analysis reported the directory and file as two evidence records,
both requiring review, with zero cleanup candidates. An explicit isolated
reproduction of the directory matched the original bytes. This check used
separate API calls. The analyzer never starts a reproduction command.

## Versioned inventory (schema 7)

Schema 7 replaces the full staging copy from schema 6. The read-only
`entries` view resolves each root at its published generation. Unchanged
entries retain their row IDs and update times. New versions and retirements
are checkpointed before an atomic publication transaction. A crash during
publication leaves the old view intact and `--resume` retries publication.
Collection of retired rows runs after publication in batches of 2048.
A long directory listing, migration or abandonment of a large partial
generation can still exceed cooperative limits.

Upgrades import old inventory rows with their relative parent names. A
legacy pending stack is discarded, because it cannot identify versioned
rows. A new complete traversal is required. Do not mix different versions
of fixmem on the same database. Read-only reports pin a SQLite transaction
and a generation. Reopen them using a fresh completed scan.

Tests cover concurrent readers, read errors, a reset abandoned in favor
of an ordinary scan, root-specific checkpoints in a shared database,
directory removal and type changes, dot and bracket names, and a crash
between staging and publication.

## Continuous observations and a million files

On Linux the observer installs inotify watches as the initial scan enters
directories. During the same session a refresh checks file events and
their parent metadata and enumerates new subdirectories. It abandons the
batch and walks the full tree if notifications overflow, a watch disappears,
hard links make updates ambiguous, the database generation changes or the
event backend is unavailable. At most 32768 directories and 4096 changed
paths are watched per batch. Watch and event buffers also have byte caps.

This is best-effort observation of a local filesystem. A watch cannot
identify the process that wrote a file, reconstruct every event under a
newly created directory, or guarantee visibility of memory-mapped writes
and writes from remote hosts. Filesystem activity can race any scan.
Use a full traversal across restarts or after unobserved writes. Cleanup
still requires live safety checks. A report never authorizes removal.

The December 20 Linux benchmark used 1000 directories, each with 1000
distinct empty regular files. One measurement per phase was taken on a
shared host. Cold means no database. OS caches were not flushed. The
warm scan installed watches. The incremental batch changed one file,
removed another and created its replacement under a new name. The final
full traversal confirmed every path and metadata signature. Each phase
ran under a sampled 64 MiB process RSS limit.

| Phase | Wall seconds | CPU seconds | Paths checked | Peak RSS KiB | Storage I/O bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cold | 14.323713 | 11.537 | 1001000 | 28132 | 318373888 |
| Warm | 12.925914 | 12.572 | 1001000 | 28192 | 937984 |
| Inotify refresh | 0.038406 | 0.022 | 4 | 28380 | 245760 |
| Full verification | 13.671841 | 13.337 | 1001000 | 28380 | 937984 |

The main SQLite file measured 132870144 bytes after the last scan.
Storage I/O uses Linux process counters. It excludes cached reads. RSS
excludes kernel watch memory and the page cache. The measured 38 ms
refresh applies to an uninterrupted session with this change set.
Separate CLI invocations cannot reuse a closed inotify descriptor.

Reproduce from a ticket worktree with an explicit existing scratch
directory outside the delivery checkout. The fixture creates a private
subdirectory and cleans up only its own files.

```sh
python tests/benchmark_inventory.py --directory ../../.subactor/recovery --require-events
```

## Declaration and receipt safeguards

A single segment matcher expands globs and retains paths for semantic checks.
Actual matches determine policy conflicts, duplicate coverage and their examples.
Unmatched optional outputs remain valid. Live planning stops on an unreadable
glob or a root catch-all. A more permissive child cannot opt out of a retained
parent. Manual ancestors apply to the subtree until explicitly included.
A skipped child prevents removal of its parent.

Regression tests exercise parent links and loops, nested protected state,
FIFO declarations and status files, duplicate JSON keys, partial writes,
the full-disk emergency path, linked receipt directories and repeated receipt
writes in the same second. Declaration and receipt writes pin the parent
directory, retry short writes and replace only after a successful file sync.
An unreadable process descriptor makes process visibility incomplete.

## Correlated output evidence

The CLI accepts explicit JSON reports. A project can also run static analysis
in the current audit. An indexed audit uses the same generation for source
directory listings. Reading the source and hashing a reproduction target
still requires live access. Evidence remains scoped to the exact project root.

- Static writes carry a source digest, operation, file and line. Deletion
  calls are excluded from producer evidence. Literal environment defaults
  are labelled as conditional. Complex control flow and runtime configuration
  can change the destination.
- The analyzer checks path constants from small declarative local settings
  modules without importing them. A relative import can select the package's
  own module. A bare name shared by two modules remains unresolved.
  The distribution test changes the settings file and verifies that the
  stale source inference disappears while the independent observation
  survives.
- A successful, complete observation supplies a bounded list of identities.
  The join rechecks device, inode, ctime, size and type. Changes to a parent
  directory alone do not attribute its children to the command. Other processes
  may have written during the same interval. Earlier reports without identities
  cannot establish a current observation.
- Single-output reports must record a successful Bubblewrap run. Fixmem
  reopens the current output under pinned directories and compares the tree
  digest. Input sources, toolchain availability and future network access can
  still change. The report is an operator assertion about a past execution.
  The importer does not authenticate it.
- Output identity sampling covers up to 4,096 created or modified paths.
  The join checks up to 4,096 source and observation rows per project and
  reports discarded evidence in evidenceSummary. The default content check
  visits at most 100,000 nodes and 128 MiB of file contents per target.
  Unverified or stale reports cannot enable deletion or change a declaration.

The regression scenario builds runtime/custom-index, observes its creation,
verifies its bytes in isolation and changes its contents. The same saved
reproduction report then fails verification. Additional cases include
a second project with the same relative output, stale source text,
protected paths, malformed reports and a program that prints to stdout.

## Workspace accounting and mount boundaries

PLF-006 acceptance checks cover overlapping directory and file rules, one
output seen by two nested projects, hard links inside and outside the scanned
workspace, and measurement failures. Per-path entries retain their original
name-based sizes. Summary counts include each file identity once per scope.
The forest of outer matches is read once, either through directory descriptors
or from SQLite ranges. A private, disk-backed SQLite table tracks possible
hard-link and bind-mount aliases. A normal single-link file in a single mount
needs no identity table. Hard links never increase the owned-space estimate.

Planning applies current safety checks before selecting paths to measure.
Inventory generation metadata stays outside the plan digest. Tests compare
the live and indexed project and workspace plan IDs. An incomplete workspace
plan cannot be applied. Cleanup also skips a parent rule that crosses a child
declaration. The optimizer shares process and Git checks and reports other
mounts separately. Bind mount scenarios use a simulated Linux mount table.

The benchmark was repeated on Linux with Python 3.12.13 using the same
one-million-file fixture and explicit directory, with the additional
`--measure` flag. The measured set includes 1,000 directories plus two
explicitly selected files inside those directories. The table shows wall
times and process high-water RSS for this run.

| Phase | Seconds | Peak RSS (KiB) |
| --- | ---: | ---: |
| First inventory | 15.917049 | 28,028 |
| Full unchanged refresh | 14.175348 | 28,252 |
| Inotify refresh of four entries | 0.058757 | 28,252 |
| Independent full verification | 12.943964 | 28,380 |
| Measurement from the published generation | 2.714636 | 29,276 |
| Measurement from the live tree | 4.739881 | 29,532 |

Both measurements reported exactly 1,000,000 files, 10 logical bytes and
8,192 allocated and owned bytes. The first inventory used empty files.
One modification and one creation contributed the data bytes, and one
deletion offset the new file count. This exercises metadata throughput,
not read bandwidth for large contents. Setup and teardown are excluded.
The benchmark completed within its 64 MiB limit and removed its own fixture.

## Explicit report reuse

A saved index report binds the canonical root, SQLite database ID, published
generation and entry count. CLI reuse needs the matching local database and
existing lock file. It fails on an active writer or pending journal. A shared
lock protects the immutable SQLite read for its duration. Ordinary Python
readers use WAL read transactions so that a later generation can be
published while an existing reader finishes.

Tests record the project files, inodes, sizes, modification and change times
around eight commands. They also forbid a fresh scan or measurement and
exercise stale and incomplete reports, linked sidecars, FIFOs, active writers,
a foreign root and replacement of a database at the same generation number.
Directory membership and target identity are checked. A report remains a
snapshot of sizes and cannot guarantee that an unchanged directory's children
still have their recorded sizes. Apply always constructs a fresh live plan.

At this milestone, Linux runs passed 236 tests and 22 subtests on each of
CPython 3.10.20, 3.12.13 and 3.13.12. Validation used isolated temporary
projects including the trusted Bubblewrap reproduction fixture.

## Technology profiles

Profile tests cover exact paths, component globs and recursive globs, a
file named like a cache directory, and consistent treatment of coverage
evidence. Dynamic rules are accepted only from explicit files. The loader
rejects policy fields, commands, unsafe paths and unsupported versions.
Every profile-only result stays read-only and needs review. Known paths
containing protected data are screened again before suggestion writes.
The parent audit also respects nested declaration and repository boundaries.


## Source destination checks

Tests cover Python open modes and OS flags, keyword destinations, Node
copy and rename targets, path joins, simple template literals, shell
redirection and option operands, Make variables and the current target.
Unknown expressions are skipped. The recognizers operate on single lines
up to 4,096 characters for shell, Make and JavaScript. They do not model
general shell expansion, dynamic working directories, JavaScript scope or
the complete Make language. Treat the results as review evidence only.

## Streaming validation on one million files

The December 20 run with Python 3.12.13 on Linux included a root
declaration as well as 1,000 directories and a million distinct, initially
empty payload files. The declaration matched every payload via
`[0-9]*/*`. The 64 MiB limit covered the process. Peak RSS is cumulative
through each phase. File creation and fixture teardown are excluded.

| Phase | Wall seconds | Peak RSS KiB |
| --- | ---: | ---: |
| First inventory, 1,001,001 entries | 22.995812 | 28,540 |
| Warm scan with 1,001,001 reused entries | 13.033277 | 28,808 |
| Inotify batch, four entries | 0.043411 | 28,808 |
| Independent full verification | 13.389318 | 28,808 |
| Indexed accounting | 2.955576 | 29,832 |
| Live accounting | 6.314280 | 30,148 |
| Audit using the completed inventory | 12.186213 | 31,044 |

The final audit returned exactly 1,000,000 matches and no invalid hits.
Both measurements found 10 logical bytes and 8,192 allocated bytes after
the three payload changes. The main database measured 132,923,392 bytes.
The initial inventory and audit are timed separately. Their combined time
exceeded 30 seconds in this run. Reuse an existing inventory or resume a
budget-limited audit. Wall timings vary with host load and filesystem
caching. These samples do not establish throughput for large file contents.

```sh
python tests/benchmark_inventory.py --directory ../../.subactor/recovery --require-events --measure --audit
```

Validation groups literal and glob hits by path. Counts include every
invalid match. Each rule retains its first 64 invalid paths in lexical
order and each overlap has up to three examples. Coverage retains only
the information needed for discovered paths. A conflicting descendant
policy blocks a broader suggestion even when review entries are included.
The discovery result itself still grows with the number of suggestions.

## Large Git index

The Git benchmark creates a private repository with one blob and sorted
index entries below an otherwise empty `.pytest_cache`. There is no working
file per Git entry. This measures tracking and retention separately from
the million-file inventory test. Run the script from the checkout with
CPython 3.12 and Git available.

```sh
python tests/benchmark_git.py --directory ../../.subactor/recovery --count 300000
python tests/benchmark_git.py --directory ../../.subactor/recovery --count 1000000
```

| Tracked names | Git index bytes | 64 MiB audit checkpoint | Resume at 512 MiB | Live audit | Git snapshot and queries |
|---:|---:|---|---|---:|---:|
| 300,000 | 28,800,032 | git-limited-query-failed | generation 1 | 0.151 s | 0.083 s |
| 1,000,000 | 96,000,032 | max-memory | generation 1 | 0.472 s | 0.238 s |

Both limited runs stopped at report construction without emitting partial
suggestions. The larger one stopped before launching Git. Both resumes used
the existing generation and protected the tracked directory. With a million
entries the reporting process peaked at 26,456,064 bytes and the largest
Git child at 244,297,728 bytes across the successful runs. These are separate
Linux high-water marks. Setup and index generation ran in another process.

Tracking reads sorted names in blocks of up to 64 KiB with one sparse key per
block. Invalid ordering, partial records or lookup errors never clear a path
for automatic cleanup. Git output occupies temporary disk space. The helper
uses the remaining time and, on Linux with a requested memory limit, receives
an address-space limit based on the parent RSS before launch. This is a
conservative check. It cannot provide an aggregate cgroup guarantee. A
limited Git query can also fail for reasons unrelated to memory.

## Distribution verification

The test uses the installed console entry point and the installed Python
package. Run on unprivileged Linux with Git, Bubblewrap, user namespaces
and cached build dependencies. From the ticket worktree, use a fresh
artifact directory for each build.

```sh
export TMPDIR="$(realpath ../../.subactor/recovery)"
artifacts="$(mktemp -d "$TMPDIR/fixmem-dist-XXXXXXXX")"
uv build --offline --out-dir "$artifacts"
uv venv --offline --python 3.12 "$artifacts/venv"
uv pip install --offline --python "$artifacts/venv/bin/python" "$artifacts"/*.whl
"$artifacts/venv/bin/python" -I tests/verify_distribution.py \
  --artifacts "$artifacts" --scratch "$TMPDIR"
```

The checker compares wheel modules, source modules, tests, metadata and
license to the checkout, verifies the wheel's RECORD, and checks the
installed API and version. Local tamper tests rejected a stale module,
a mismatched hash, an extra file and an omitted module. These checks do
not authenticate an external release.

The CLI workflow creates a disposable repository. It observes a trusted
producer, reconciles the declaration twice, verifies an 8 MiB output,
resumes an interrupted inventory and reuses it across reports. The
unfamiliar output stays evidence-only. A saved optimizer selection uses
the measured cost and passes the live dry run. The workflow never invokes
cleanup apply. A final input edit invalidates the reproduction claim.

## Aggregate worker checks on Linux

Set `FIXMEM_TEST_CGROUP=1` to exercise temporary systemd user scopes in
the distribution test and in `tests/test_worker_scope.py`. The real tests
need unprivileged user namespaces, Bubblewrap, a systemd user manager,
cgroup v2 controllers and `systemd-run --expand-environment=no`.

The local run verified the worker's memory, swap, task and CPU controls
before the copy and again before the command. One trusted producer ran four
children allocating 16 MiB each. Another started a child in a separate
session and exceeded a 0.5 s deadline. Both worker groups were empty after
termination. A changed control prevented the command from starting.
The host supervisor and input copying remain outside the scope. These
results cover trusted commands only.

The reproduction verifier checks the live outputs again after the run
and binds input evidence to the exact invocation. It records local metadata
for supported system executables. It checks executable project files by
digest and execute permission. It does not enumerate every interpreter,
library, imported module or other transitive dependency.

## One directory with a million files

On Linux with CPython 3.12.13, `tests/benchmark_inventory.py --files 1000000
--width 1000000 --audit --require-events --measure` created one directory
of empty files and a declaration. GNU time measured **29,656 KiB peak RSS**
(28.96 MiB) for the entire process, including fixture setup and teardown.
The benchmark removes the names it created one by one to avoid buffering
the directory during teardown. Total wall time was 132.94 s.

| Phase | Wall seconds | Result |
| --- | ---: | --- |
| Cold scan | 19.734 | 1,000,002 records |
| Warm scan | 13.950 | Full enumeration, all records reused |
| Active Linux watch | 0.031 | One create, modification and removal plus the parent |
| Full verification | 15.081 | All records reused |
| Size measurement, indexed / live | 6.400 / 6.633 | Both reported 10 logical bytes and 8,192 allocated |
| Rule validation, indexed / live | 12.637 / 6.373 | Both returned 1,000,000 valid matches |
| Live discovery / source analysis | 0.422 / 7.108 | Both completed |

These are observations on one synthetic tree. The watcher stayed attached
during the changes. A stand-alone warm scan still enumerates the tree.
Live discovery, analysis and disk-image checks now read files in batches
of at most 512, with prunable child directories. Returned projects,
findings, image references and caller-requested match lists still consume
space proportional to their result counts.

## Source analysis memory

The Linux CPython 3.12.13 test used `audit --incremental --analyze` with
one 260,017-byte Python source. A single comment or 65,000 copies of
`a=1` followed by a newline occupied the first 260,000 bytes. Both sources
ended in the same 17-byte write statement. Parsing the dense variant in
the main process originally reached 187,700 KiB RSS under a requested
64 MiB limit. Sampling only between files missed that peak.

The revised test sampled the CLI and its descendants via `/proc` about
once per millisecond and added their resident sizes, including shared pages.

| Input | Requested MiB | Highest sampled KiB | Wall seconds | Result |
| --- | ---: | ---: | ---: | --- |
| Comment | 64 | 59,296 | 0.297 | One finding |
| Assignments | 64 | 56,164 | 0.189 | Report stopped with `max-memory` |
| Assignments, resumed | 384 | 203,876 | 1.131 | One finding, zero entries rescanned |

Both dense runs used generation 2. The regression test in
`tests/test_source_limits.py` checks completion, checkpoint phase,
generation identity and the finding. It also checks that the write never
happened. The timing and RSS samples describe one host. Sampling can miss
short peaks and double-count shared pages.

The parent uses source length and current RSS to decide whether to move
parsing to a separate interpreter. On Linux the helper measures its initial
address space after startup and caps subsequent growth with `RLIMIT_AS`
before reading the source. It reserves a quarter of the available headroom
for parent-side allocations, limits its output and reports CPU time on
success. A timeout, exhausted budget or missing completion record stops
the report. Small inputs and other languages continue to use cooperative
checks in the main process. These mechanisms do not impose an aggregate
kernel memory ceiling.

## Output memory

On Linux with CPython 3.12.13 an existing report held 50,000 synthetic
findings. Each had a numbered fragment path, a source, a disposition,
a cleanup policy and a review flag. A text sink counted UTF-8 bytes and
calculated SHA-256 without retaining the output. Each row used a separate
process. The first RSS column is the high-water mark with the complete
Python object already resident.

| Output | Implementation | Bytes | Before KiB | Peak KiB | Seconds |
| --- | --- | ---: | ---: | ---: | ---: |
| JSON | Whole string, 3cc5baa | 9,350,023 | 37,112 | 90,872 | 0.334 |
| JSON | Batched | 9,350,023 | 40,320 | 40,448 | 0.258 |
| JSONL | Whole string, 3cc5baa | 6,850,015 | 37,404 | 50,716 | 0.096 |
| JSONL | Batched | 6,850,015 | 37,580 | 37,708 | 0.267 |

Both output digests matched their respective baselines. Compact encoding
took longer in this run. The writer flushes each batch after 32,768
characters and preserves one line per JSONL report. Individual string
tokens can exceed that threshold. The report object, sorted mappings and
the receiving program can still consume memory proportional to their
inputs. These are sample peaks and timings, without a kernel limit.

<!-- docs:section hypotheses -->
## Interpretation

The wide directory results suggest that a disk-backed queue can limit
memory growth on this Linux filesystem. Testing wider trees and network
filesystems would show how far that observation generalizes.

<!-- docs:section limitations -->
## Limits of the earlier measurements

The timings include the effects of host load and filesystem caches. They
describe the specific inputs and code revisions recorded above. The
measurements do not establish native support on other operating systems.

<!-- docs:section recommendations -->
## Recommended use

Use the follow-up report for decisions about this branch. Repeat the
recovery and memory tests on the intended filesystem before setting
production budgets.
