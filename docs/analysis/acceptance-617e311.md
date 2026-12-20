---
{
  "schema": "wellmanifest.docs/document/v1",
  "id": "acceptance-617e311",
  "kind": "analysis",
  "version": 3,
  "title": "Acceptance checks for fixmem at 617e311",
  "status": "draft",
  "owner": "semcod/fixmem",
  "scope": "repository",
  "created": "2026-12-20",
  "updated": "2026-12-20",
  "review_after": "2027-01-20",
  "source_revision": "007ee6d2f7bcf90d48a86bd9065a90de830d6dac",
  "affected_repositories": ["semcod/fixmem"],
  "evidence": [
    "repo://semcod/fixmem/tests/test_diagnostic_sources.py",
    "repo://semcod/fixmem/tests/test_git_listing.py",
    "repo://semcod/fixmem/tests/test_workspace_snapshot.py",
    "repo://semcod/fixmem/tests/test_portable_adapter.py",
    "repo://semcod/fixmem/tests/test_reconcile_acceptance.py",
    "repo://semcod/fixmem/tests/test_command_budgets.py",
    "repo://semcod/fixmem/tests/test_selection.py",
    "repo://semcod/fixmem/tests/test_distribution.py",
    "repo://semcod/fixmem/tests/test_e2e.py",
    "repo://semcod/fixmem/tests/benchmark_inventory.py",
    "repo://semcod/fixmem/tests/verify_distribution.py"
  ]
}
---

# Acceptance checks for fixmem at 617e311

<!-- docs:section question -->
Which of the 41 acceptance cases can be demonstrated locally, and which
require an external decision or a native runner?

<!-- docs:section scope -->

Source checklist `fixmem-TODO-617e311.md` from 20 December 2026,
SHA-256 `8b0a7cd4703f22ff41992e37771346afc01427508ea0c17efd773920910aae89`.
The reviewed upstream revision is `617e311ce7095c59c3bdb62a1e72e885801c7a62`.
Ticket 016 already contained local changes through `24b36d9` when this
checklist arrived. See [the earlier validation log](scan-integrity-016.md).
The first acceptance run covered `6a652bad0b4fd778d09ae6dd674f6c47d2fc8c8b`.
The follow-up covers `05a092721aa5417f97a8ec2bc0f2e957a3b92d33` on
`ticket/016-scan-integrity`. Its working version remains 0.2.6. Both sets
of archives are for local testing only.

<!-- docs:section method -->
Run the same behavioral checks on the reviewed source and the candidate.
Evaluate recovery, file contents and execution receipts after each operation.
Measure resident memory independently of the size of the SQLite database.

<!-- docs:section evidence -->
The regression table lists each reported bug and the observed result.
The inventory, fleet and distribution sections give the fixture sizes,
commands and comparison data used to assess the other cases.

<!-- docs:section facts -->
**35 of 41 cases passed locally.** All 18 bugs were reproduced on the
audited code and passed on the candidate. The remaining six cases have
specific limits.

| Scope | Passed | Partial | Still needed |
| --- | ---: | ---: | --- |
| Safety | 11 | 1 | Native macOS and Windows checks for FM-111 |
| Discovery | 13 | 1 | An agreed declaration location for FM-213 |
| Resource use | 7 | 1 | Native benchmark coverage for FM-306 |
| Integration and release | 4 | 3 | Published schema revision, approved release and native E2E for FM-403, FM-406 and FM-407 |

**Pass** means the acceptance case ran locally on Linux. **Partial** means
some required behavior or platform still needs verification. Removal and
reproduction tests used disposable fixtures with controlled commands.
No real project was cleaned. Test names below refer to files under `tests/`.
The supplied checklist and the `VERSION` file were left unchanged.

## Follow-up verification

The six partial cases still require evidence outside this checkout.
The measurements and hashes belong to the revisions stated in each
section. The sections below retain the original experiments, the
commands to repeat them and the individual decisions for all 41 cases.

### Additional safety corrections at 007ee6d

The continuation from `b81f535` reproduced four further regressions in
disposable projects. A cache directory tracked by an outer Git repository
was eligible for removal inside an independent project with its own Git
root. An unreadable outer index also failed to protect a nested
candidate. Linux process inspection missed a file-backed mapping after
the program closed its file descriptor, and a process with an empty
command line could hide a visible descriptor.

`GitIndex` now checks every enclosing repository and shares each
disk-backed listing across the request. Provenance retains the closest
repository's ignore rules and also checks the outer indexes. An enclosing
tracked or unreadable index prevents automatic cleanup. A separately
tested Git link still permits untracked cache inside a submodule.

Linux process inspection also reads file-backed mappings. The mapping
fixture combines a newline and literal backslash-012 in a filename, and
verifies both classification and the cleanup plan after closing the
descriptor. Unreadable mappings mark the snapshot incomplete while
retaining its visible descriptors. Process inspection remains shared
across workspace projects.

Three alternating, separate-process probes on the same live Linux host
used CPython 3.12.13. The existing `b81f535` code had a median elapsed
time of 0.418254 seconds and a maximum RSS of 26,072 KiB. At `007ee6d`
the median was 0.786301 seconds and the maximum RSS was 25,416 KiB.
The new observations included 6,042–6,055 distinct path spellings and
reported 902–905 hidden or incomplete observations, compared with
3,638–3,646 and 562 previously. Concurrent host activity and path alias
spelling affect these counts. The baseline probe also loaded its source
from Git. Only aggregate values were recorded. The extra inspection
increases elapsed time and exposes additional visibility limits.
Cleanup still requires an explicit acknowledgement when
visibility is incomplete.

The final focused checks on Python 3.10, 3.11, 3.13 and 3.14 passed
24 tests per interpreter. The local cache and event contract tests
passed all 19 cases with the explicit standard sources. The full
Python 3.12.13 suite on `007ee6d` passed 569 tests and 533 subtests,
with three capability skips, in 230.01 seconds. Two of those skips
passed in the separate contract run. The Windows junction test still
requires a native platform. An intermediate full run used the old
single-index assertion for a workspace that now checks enclosing
repositories. The revised test verifies exactly one listing per
repository, including the shared outer repositories.

Run the focused checks from the ticket worktree with an interpreter
that has PyYAML installed:

```sh
TMPDIR="$(realpath ../../.pytest_cache)" PYTHONPATH="$PWD/src:$PWD/tests" \
    python -B -m unittest -q test_diagnostic_sources test_git_listing test_workspace_snapshot
```

The wheel and sdist for `007ee6d` were rebuilt offline under the same
unpublished version, 0.2.6. Both passed archive checks and a fresh
Python 3.12 installation with 25 CLI checks per format. Their SHA-256
digests were reread by the local archive verifier against the recorded
hashes:

| Archive | SHA-256 |
| --- | --- |
| `fixmem-0.2.6-py3-none-any.whl` | `dc1b5d9413e014c17af654aee022f46390158e5293923ce165c640a26b5f24d9` |
| `fixmem-0.2.6.tar.gz` | `3d9bd2bf91a09da1f582796cbf072a72d686932e7baf852dc9f781c12f493c7d` |

The strict cache revision gate continues to reject pending adoption.
The six partial cases retain their external acceptance requirements.
The previous multi-interpreter full suites and million-entry benchmarks
remain measurements of their explicitly identified revisions.

### Open files and declaration conflicts

* **FM-111.** The previous adapter missed open names that `lsof` escapes
  even in NUL-delimited output. A Linux probe with system `lsof` held 218
  names open, including control characters, UTF-8 bytes, backslashes and
  mixed literal carets. The new adapter protected all 218 while reporting
  visibility as incomplete. An acknowledgement cannot release a known
  open file. Tests also cover a replacement cleanup lock, a replaced
  directory and refusal of removal without descriptor support.
* **FM-213.** Nine commands report `CACHE-DIRECTORY-CONFLICT` for a project
  that uses a directory at its declaration path. A conflict in a later
  project stopped both writers before they changed the earlier declaration.
  An approved workspace cleanup with one eligible sibling removed zero
  entries. An unmarked grouping folder with a user cache still exposes
  the projects beneath it. The upstream folder convention is unresolved.

### Resource and fleet measurements

**FM-306.** The Linux run used the [same inventory command](#measured-single-directory-inventory)
at `240c999`. The driver and package source are identical at `05a0927`.
Each run used a separate process for each scan and checked that the
database and fixture were gone. Each peak is for one process. The driver
peak includes teardown. The machine was busy, and filesystem caches were
left intact. Elapsed times from different runs are not directly comparable.

| Files | Cold s | Warm s | Worker peak bytes | Driver peak KiB | Indexed audit s | Live audit s |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 0.130186 | 0.081926 | 26,382,336 | 27,788 | 0.084208 | 0.013636 |
| 100,000 | 4.018387 | 3.338640 | 28,528,640 | 30,876 | 1.918841 | 1.583112 |
| 1,000,000 | 58.122481 | 47.776132 | 28,639,232 | 31,720 | 8.761235 | 16.072614 |

With one million files the cut and resume each covered 500,001 entries,
including the directory and declaration. The event update scanned four
entries in 0.063444 s. Independent full verification reused all 1,000,002
rows. Both audits found exactly 1,000,000 matches and zero invalid files.
The private receipt `016-criteria-perf-v7-1000000.jsonl` has SHA-256
`b6547974b5868dfb5174bfae56570a27230cc3edec99e2f59bddbef642b615ec`.

**FM-407.** The read-only fleet test on Linux and under Wine checked the
bytes of 729 files across 104 projects and their workspace. Only the 26
valid markers produced suggestions. All 78 invalid markers were ignored
and no declarations or persistent indexes were written. A separate Linux
test used 104 Git repositories. The index resumed with 420 entries after
the first 313. A wrong plan ID removed nothing. The approved plan removed
102 disposable cache directories and preserved all 315 protected or
unknown files. The cold and warm workers took 0.396360 and 0.524503 s,
with peak RSS of 26,484,736 and 26,521,600 bytes respectively.

Repeating that Git test with `strace -f -qq -c -e trace=%file,getdents64,fsync,fdatasync`
counted 623,750 calls. The totals include Python startup, Git, fixture
creation, cleanup and teardown. They include 285,886 `lstat`, 148,491
`openat`, 17,701 `getdents64` and 1,060 `fsync` calls. The 82,172 negative
syscall results include existence probes. The end-to-end assertions passed.

The portable suite ran 45 tests on Linux and on the Windows build of
CPython 3.13.17 under Wine 10. Linux passed 44 and skipped the Windows
junction test. Wine passed 27 and skipped 18, including junction and
descriptor-specific tests.
A separate observation probe used private SQLite storage. At 64 MiB the
interpreter was already over budget, so it stopped before the first entry.
At 192 MiB both the 1,000-file and 10,000-file fixtures completed, reused
all unchanged rows on a repeat scan, and identified one addition and one
modification. Neither created a project index. Persistent indexing and
cleanup remain disabled without the required capabilities. Wine cannot
establish native Windows or macOS behavior.

To reproduce the capability checks, run the following from the `tests`
directory with a trusted Python environment and PyYAML. Use a disposable
temporary directory on the filesystem being tested. Record the skips as
well as the passes, especially the reasons for any skipped junction test.

```sh
python -B -m unittest -v test_portable_adapter.PortableAdapterTests \
    test_e2e.CliWorkflowTests test_benchmark_acceptance.BenchmarkAcceptanceTests \
    test_budgets.BudgetTests test_observe.ObserveTests \
    test_reconcile_acceptance.WorkspaceConflictTests
```

### Local compatibility and packaging

**FM-403.** The package now includes the digests of the six tested sources
in `fixmem/contracts/cache-sources.json`. All five cache tests passed with
the local standards. All 14 event tests passed with the local consumers.
The strict release check compares the adopted Git commit, tree and checked
bytes in a trusted checkout. It rejected an invented commit. The real
cache checkout has no commit or remote and adoption remains pending.

**FM-406.** The pre-install check rejected modified archives containing an
extra directory, an extra dependency, a changed setup file, a changed
entry point or a duplicate identity header. Both original archives were
compared with the checkout before installation. Each passed 25 CLI checks
in a fresh Linux environment on each of CPython 3.10.20, 3.11.15, 3.12.13,
3.13.12 and 3.14.4. The ten installations verified 55 package files each.
These hashes identify one local build. Approval and publication are pending.

The [offline workspace audit](#offline-workspace-audit) also ran for each
of these ten installations inside a private namespace with only loopback.
Each stopped at three entries and resumed the remaining twelve in the
same generation. Both projects were returned, reuse produced identical
records, unknown files survived and the project source never ran.
The installed `clean . --dry-run --json` on 3.10 and 3.13 reported zero
candidates and 755 skips in the ticket checkout.

The [two unfamiliar outputs](#two-unfamiliar-destinations-in-one-build)
were also checked using the wheel on 3.14 and the source installation on
3.10. Both runs combined static, observed and reproduced evidence. Neither
permitted removal or automatic declaration. Tracking one output in Git
protected it. Editing the other invalidated its reproduction proof.

| Local build at `05a0927` | SHA-256 |
| --- | --- |
| `fixmem-0.2.6-py3-none-any.whl` | `52a4def677022c5cd353027b1a9c7f04afaa08daa4b74b43da32ddc53327c5ae` |
| `fixmem-0.2.6.tar.gz` | `9e3d893b819b9908de6334447eb4e68084a374ba512e2e0fb4f58b0e1938a5c4` |

The [verification instructions](../../README.md#checking-release-artifacts)
explain how to compare an independently approved pair. During local testing,
flushing an 8 MiB file changed its allocation from 8,388,608 to 8,392,704
bytes without changing its timestamps. The correct response was to refuse
the old plan. The fixture now flushes that file before indexing. A separate
test verifies that changed allocation alone blocks preview and apply.

## Operator impact

* Update cleanup automation before adopting these changes. Obtain a fresh
  preview using the same options, review its `planId` and pass it to
  `clean --apply --yes --expect-plan PLAN_ID`. Python callers must supply
  `expected_plan_id` and `confirmed=True`. A missing or stale ID blocks
  the operation.
* Use `--include-hidden` for unfamiliar hidden directories in audit and
  reconcile. Imported evidence remains read-only. Ignoring a file in Git
  or reproducing it once does not give permission to remove it.
* Run trusted producers only. `observe` executes on the host. `repro`
  requires unprivileged Linux isolation and refuses to start without it.
  Add `--require-cgroup` when aggregate limits are required.

## Before and after all 18 reported bugs

`test_audited_behaviour.py` calls the same entry points with the same
fixtures on both versions. All 18 probes produced **assertion failures**
on `617e311`, with zero import errors, unexpected exceptions or skips.
All 18 passed at `9d79511` and again at `6a652ba`. Both sides
used Linux and /usr/bin/python3 with isolated imports. The old code only
ran inside a disposable user and network namespace. The candidate ran on
disposable local fixtures with its own inner reproduction isolation.
Local receipts are `016-criteria-baseline-red2.log`,
`016-criteria-baseline-fixed2.log` and `016-criteria-baseline-6a652ba.log`
in the ignored recovery directory.

| Probe | Observed on the audited revision |
| --- | --- |
| FM-101 to FM-103 | The link's sibling marker disappeared, the producer changed a marker outside the copy and a zero-byte replacement passed. |
| FM-104 and FM-105 | Resume while a directory was still unreadable reduced the published row count from 6 to 5. A reset stopped at zero entries lost its one previous row. |
| FM-106 and FM-107 | A conflicting lock failed to stop a writer. A linked state directory received the database and ignore file. |
| FM-108 to FM-110 | A link was classified as its target, a FIFO blocked until the one-second alarm and an incomplete process snapshot reached the decision as complete. |
| FM-201 to FM-204 | No warning for `runtime/*`, no missing parent with a descendant-only rule, one project instead of two and an age of zero for a 30-day-old file. |
| FM-207 and FM-208 | A write payload was mistaken for a destination and a syntax error produced a complete report. |
| FM-301 and FM-305 | The first scan processed 50 entries under a limit of 5. A child emitting 4 MiB on each stream made the parent allocate 20,987,170 traced bytes at peak. The corrected probe requires five entries and a parent allocation peak under 3 MiB. |

Use the isolated command below for the historical comparison. It streams
the tracked source directly into the worker. The expected historical exit
status is 1. Never run earlier reproduction code on a real project.

```sh
git archive --format=zip 617e311ce7095c59c3bdb62a1e72e885801c7a62:src | \
  timeout --kill-after=3s 45s /usr/bin/bwrap --unshare-all --unshare-user \
    --disable-userns --die-with-parent --new-session --cap-drop ALL \
    --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
    --symlink usr/bin /bin --proc /proc --dev /dev --ro-bind-data 0 /baseline.zip \
    --ro-bind "$PWD/tests/test_audited_behaviour.py" /cases/test_audited_behaviour.py \
    --size 134217728 --tmpfs /case --chdir /case --remount-ro / --clearenv \
    --setenv HOME /case --setenv TMPDIR /case --setenv PATH /usr/bin:/bin \
    --setenv LANG C.UTF-8 -- /usr/bin/python3 -IB -c \
    'import sys,unittest;sys.path[:0]=["/baseline.zip","/cases"];import fixmem;print(fixmem.__file__,flush=True);unittest.main(module="test_audited_behaviour",verbosity=2)'

TMPDIR="$(realpath ../../.pytest_cache)" /usr/bin/python3 -IB \
  -m unittest discover -s tests -p test_audited_behaviour.py -v
```

## P0. Safety and recovery

| ID | Status | What the test establishes |
| --- | --- | --- |
| FM-101 | Pass | `test_repro` checks links in ancestors, selected outputs and export paths. The original and external canaries survive. |
| FM-102 | Pass | `test_repro` and `test_worker_scope` exercised Linux bubblewrap, a host canary, isolated networking and the failure to start an isolated worker. Use trusted commands only. |
| FM-103 | Pass | `test_repro`, `test_regeneration` and `test_inputs` reject absent inputs, wrong types, broken links, failed producers, mismatched contents and empty outputs. Empty output passed incorrectly before `cb3798d`. |
| FM-104 | Pass | `test_index_faults` exercised an actual permission denial, pause, resume and retry. Previously published rows remained readable. |
| FM-105 | Pass | `test_index_faults` forced SQLite to return SQLITE_FULL with a page limit. Incomplete reset, timeout and access failures preserved the published generation. |
| FM-106 | Pass | `test_index_faults` ran two competing processes and killed a writer after a committed directory. The lock released and the same generation resumed. |
| FM-107 | Pass | `test_index_faults` and index path tests cover missing or substituted state, database and sidecars, forged queue entries and root changes. `bc366f7` validates queued parents before metadata access. SQLite still requires a trusted private state directory during operation. |
| FM-108 | Pass | `test_scan_integrity` and `test_diagnostic_sources` protect file, directory and dangling links without classifying the target. |
| FM-109 | Pass | `test_diagnostic_sources` covers special files, bounded reasons for exclusions and an empty file exchanged for a FIFO. |
| FM-110 | Pass | `test_diagnostic_sources` checks live descriptors, file-backed mappings after descriptor closure, empty command lines, shared process inspection and incomplete visibility. Inconclusive absence is reported as null. |
| FM-111 | Partial | `test_cleanup_boundaries`, `test_cleanup_guards` and `test_portable_adapter` cover an isolated same-device bind, a moved directory, link and identity changes, hardlinks and unavailable inspection. Apply is disabled without descriptor-relative removal. Native macOS and Windows runs are pending. |
| FM-112 | Pass | `test_plan_acceptance`, `test_selection`, `test_cleanup_integrity` and `test_workspace_snapshot` exercised manifest edits, policy changes, a later lock or full receipt volume, interrupted progress and SIGKILL. A missing or mismatched approval fails closed in Python and the CLI. |

An operator must review a new dry run after these changes. Grouped approval is
a precondition for starting. A late I/O error or an uncooperative writer may
interrupt work after successful operations. The receipt and progress file
show that boundary. No rollback or instantaneous filesystem snapshot is
implied. The operator should quiesce other writers.

Six additional cases changed protection during receipt I/O or supplied
stale observations. They originally allowed at least one removal in each
case. The new group preflight refreshes process visibility and Git once
for the group. It rechecks declared targets, Compose binds and optimizer
proofs before recording approval. An open file in the last project,
lost visibility, a newly tracked file, a bind, a different payload and
a changed producer input all resulted in zero removals. The single
snapshot used by a preview cannot suppress this check.

The FM-107 control also placed unrelated regular files next to a valid
database, one at a time. Previously an ordinary scan lost all three test
files. Scan, reset and the Python reader now reject them before SQLite
can change them. The probe checks the [SQLite WAL header](https://www.sqlite.org/fileformat2.html#walformat)
and [shared memory layout](https://www.sqlite.org/walformat.html).
It runs in a separate process to preserve [POSIX locks held by readers](https://www.sqlite.org/howtocorrupt.html)
as described in section 2.2.
A second process was unable to truncate the WAL until the older reader
closed. Both a new and an established inventory resumed after SIGKILL.
The header check recognizes common SQLite formats. It does not authenticate
files from another machine or exclude a malicious writer with access to
the state directory. Unexpected rollback journals, damaged headers and
unsupported variants require inspection. Preserve all files on refusal.

## P1. Identification and declarations

| ID | Status | What the test establishes |
| --- | --- | --- |
| FM-201 | Pass | `test_reconcile_acceptance` checks root, recursive and top-level wildcards, narrower nested rules, suffixes and escaped characters. Top-level recursive variants were missing. |
| FM-202 | Pass | The `runtime/indexes/search/*` fixture reports partial coverage of the directory, none for sibling vectors and full for the search result. Audit agrees with explain. |
| FM-203 | Pass | `test_scan_integrity`, `test_nested_writes` and `test_accounting` exercise a declared parent, nested roots, explicit depth, shared hardlinks and non-duplicated totals. |
| FM-204 | Pass | `test_diagnostic_sources` checks the elapsed time since an mtime set 30 days ago. Future timestamps clamp to zero. |
| FM-205 | Pass | `test_scan_integrity`, `test_observe` and `test_reconcile_acceptance` check a signature at byte zero, an invalid prefix and a linked marker via both marker and directory detection. |
| FM-206 | Pass | `test_source_destinations`, `test_project_settings` and `test_python_flow` find both sample paths via joins and literal environment defaults without reading host variables. Unverified outputs have no writable suggestion. |
| FM-207 | Pass | `test_analysis` and `test_source_destinations` separate receivers, destinations, reads, removals and payloads. A file write to a known directory name produces a conflict. |
| FM-208 | Pass | `test_diagnostic_sources` and `test_source_limits` exercise invalid syntax, special files, oversized and inaccessible sources, bounded examples and incomplete reports. |
| FM-209 | Pass | `test_technology_catalog`, `test_profiles`, `test_project_settings` and `test_provenance` cover nine versioned marker-based profiles, explicit data-only rules, lockfiles, settings, Make targets and Git states. Symlink markers, executable options and unsafe globs are rejected. |
| FM-210 | Pass | `test_technology_catalog` resumes a two-entry checkpoint with `--include-hidden --analyze` and finds tagged and known data. The hidden scope used for writing matches the preview. Credential directories and VCS internals do not produce suggestions. |
| FM-211 | Pass | `test_source_destinations`, `test_profiles` and `test_correlation` compare audit and classification using static source hashes, observed identities and checked reproduction digests. Category or type conflicts, tracked data and failed verification cannot authorize deletion. `test_git_listing` also verifies tracking and incomplete indexes in outer repositories. |
| FM-212 | Pass | `test_reconcile_acceptance` and `test_streaming_validation` check exact diffs and exclusive coverage, conflicts, manual rule retention, stale hashes, competing creation, edits during sync and repeatable no-ops. Advisory locks serialize cooperating writers. The final hash check and rename are separate operations for other editors. |
| FM-213 | Partial | `test_reconcile_acceptance` and `test_declaration_policy` preserve an existing directory and report CACHE-DIRECTORY-CONFLICT. The live `wellmanifest/cache/spec/CACHE.md` only specifies root `.cache`. A second location needs upstream agreement. |
| FM-214 | Pass | `test_writer_trace` and `test_watch` exercise an actual forked child writing and deleting a transient file. The PID matches the recorded child. Missing strace, timeout, record limits, external paths, credential paths and the default without tracing are covered. Linux write syscalls only. |

### Two unfamiliar destinations in one build

A disposable Git repository ignored `runtime/indexes/custom-vectors` and
`.custom-engine/generated`. Its Python producer imported
`RUNTIME = Path("runtime") / "indexes"` from `settings.py` and used a
literal environment default for the other path. On `501f39d` a suffix
filter dropped the first static write. The test in `test_project_settings`
now covers typed path expressions, an aliased constructor, joined paths
and excluded secret names in both live and indexed analysis.

The wheel on Python 3.12 and the sdist on 3.10 ran the producer under
`observe --trace-writes` and verified both outputs together under
`repro --require-cgroup`. The two observed writes were 7 and 6 bytes.
Using the same inventory and evidence, `audit` and `explain` agreed on
the three sources of evidence for each directory. Both remained
`cleanup: never`. Adding the first output to Git changed its classification
to protected. Editing the second invalidated its reproduction proof.
No declaration was created. Local receipts are
`016-criteria-flow-6a652ba-wheel.log` and `016-criteria-flow-6a652ba-sdist.log`.

### Additional portable safety checks

The Windows build of CPython 3.13.17 ran under Wine 10.0 in a private Linux
namespace. A 14-call smoke run covered status, diagnosis, planning, refusal
of unsupported apply, index, bench and repro. Both canaries survived.
The existing E2E test exposed a fixture using platform-dependent line
endings and a crash when the profile directory was absent. The declaration
fixture now uses the required LF format. With an unavailable home fixmem
protects paths and reports `xdg-unverified`. The workflow and two portable
checks passed. The junction case skipped with Windows error 50 in Wine.
Native Windows junction behavior and macOS remain unverified.

`test_xdg` caught three durable roots that could be consumed by a declared
ancestor, a nested cache override and an external state symlink redirected
after the receipt was prepared. The reviewed plans were refused in the
changed environment. The late check also kept the target in the controlled
redirect case. There is still a time window between checking external
aliases and individual filesystem operations.

## P1. Resource and performance checks

### Measured single-directory inventory

Linux x86-64, CPython 3.12.13, ticket code `6a652ba`, 20 December 2026.
Each fixture held N empty regular files in one directory and one declaration.
No real project was traversed by these benchmark runs. The private databases
and numbered fixtures were removed, and absence was checked afterwards.
The 64 MiB limit applies per worker, with a separate peak gate for the
scenario driver including teardown. These are individual local runs with
uncontrolled filesystem caching and other host activity.

| Files | Cold seconds | Warm seconds | Cold peak bytes | Warm peak bytes | Database bytes | Scenario peak KiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 0.046474 | 0.069047 | 26,259,456 | 26,238,976 | 184,320 | 27,152 |
| 100,000 | 1.571874 | 1.516218 | 28,499,968 | 28,246,016 | 12,644,352 | 30,524 |
| 1,000,000 | 20.867776 | 16.231894 | 28,360,704 | 28,536,832 | 130,584,576 | 31,680 |

The cold and warm columns measure full traversals in different interpreters.
The event refresh requires a continuous Linux watcher. After one creation,
one deletion and one edit it inspected four entries, including the parent.
A separate full scan reused every row. The timings below include a check
that the live and indexed audit agreed on all N matches.

| Indexed entries | Checkpoint count | Remaining at resume | Event refresh seconds | Indexed audit seconds | Live audit seconds |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,002 | 501 | 501 | 0.054924 | 0.050416 | 0.013224 |
| 100,002 | 50,001 | 50,001 | 0.031797 | 0.438489 | 0.866878 |
| 1,000,002 | 500,001 | 500,001 | 0.040280 | 3.772662 | 6.896266 |

On `0efe44e` the million-file audit took 15.687886 s with the inventory
and 6.831439 s live. Profiling a separate 60,000-file fixture showed
60,034 calls to `lstat` and 120,016 calls to the child iterator. The
new run made 34 and 60,015 respectively. It reuses stored file types,
checks the parent again after enumeration and restricts built-in discovery
queries to relevant names when no custom hints need the full listing.
SQLite used a covering index for both profiled queries on a new database.
Existing schema 7 databases can keep their previous index.

The new million-file database used 2 MiB more space. Full traversal times
varied. On `0efe44e` cold and warm scans took 19.062519 s and 14.169618 s.
On `34a587a` they took 21.659237 s and 14.736635 s. The slower run on
`501f39d` took 42.237288 s and 17.927642 s with 23.85 s and 17.09 s
of CPU time. Its audit took 4.903300 s with the inventory and 9.610986 s
live. The final index workers used 20.41 s and 16.02 s of CPU time.
At 1,000 files live audit was faster. Audit latency excludes index
construction.

The covering index also caused a regression in the calculation of
created, modified and deleted paths. Refreshing four entries took
0.031031 s on `0efe44e` and 0.430199 s on `34a587a`. The latter query
plan read the whole root repeatedly. The two joins used about 1.68 million
SQLite VM instructions on a separate fixture with 60,000 files.
`501f39d` restricts lookups to the changed generation and matching path.
Its refresh took 0.051327 s. An independent full scan then reused all
1,000,002 rows. A separate SQL probe kept the changes fixed and varied
the number of unchanged rows across 100, 10,000 and 60,000. The queries
took 203 instructions at every size with default statistics.
After `ANALYZE` the count remained independent of size at 219 or 279
across four SQLite versions. The committed `test_watch` regression permits
under 10,000 instructions for 10,000 unchanged rows with either index layout.

The local receipts are `016-criteria-perf-v6-{1000,100000,1000000}.jsonl`
and the comparison runs use `v3`, `v4` and `v5` in the same filenames. The
instruction counts are in `016-criteria-event-work-501f39d.log`, also
under the primary checkout's ignored `.subactor/recovery/` directory.
Run from the ticket worktree using an existing private fixture parent.

```sh
for count in 1000 100000 1000000
do
    .venv/bin/python -B tests/benchmark_inventory.py \
        --directory "$(realpath ../../.subactor/recovery)" --memory-mib 64 \
        --files "$count" --width "$count" --require-events --audit --measure \
        --isolated --checkpoint
done
```

| ID | Status | What the test establishes |
| --- | --- | --- |
| FM-301 | Pass | A million-entry directory and a million-row previous generation ran under 64 MiB. An exact entry cap stopped in the directory. Resume preserved public rows and counted each remaining entry once. |
| FM-302 | Pass | `test_inventory_cli` shares one report across nine read paths with live listing or measurement disabled. It rejects changed built-in policy, modified manifests even with restored mtime, interrupted and unrelated generations. Older reports need one refresh. No inventory can authorize apply. |
| FM-303 | Pass | On Linux the watched small edit examined four entries at all three scales. `test_watch` compares full metadata after queue loss and changes to baseline or profiles and verifies fallback to a full scan. Incremental events require a continuous watcher. |
| FM-304 | Pass | `test_operation_budgets` and `test_command_budgets` verify cooperative limits across the eight query commands and the two command runners. Controlled interruption, zero budgets, live and saved reads, two-stage resume, process groups, worker CPU and storage counters and retained partial exports were exercised on Linux. See the limits below. |
| FM-305 | Pass | `test_repro` and worker tests exercise 8 MiB per output stream, descendants, timeout, copy and export capacity including inode exhaustion. A retained incomplete export has a separate path and no successful attestation. The private tmpfs prevents reflinking across the boundary. |
| FM-306 | Partial | `test_benchmark_acceptance` checks observed cleanup, failed unlink, incomplete runs and normalized units. Separate cold and warm processes ran at three scales on Linux. Native macOS and Windows measurements remain outstanding. |
| FM-307 | Pass | `test_accounting`, optimizer and selection tests check mount scope, inode deduplication, overlapping matches and sparse data. Receipts separate an allocated-block estimate from signed observed free-space change. Reflink sharing and unrelated writes can affect the latter. |
| FM-308 | Pass | Cost tests compare the selected subset with exhaustive solutions on 50 small cases. Verified offline samples include time, CPU, block counters, date and observed range. Inputs must still match. Download cost is zero for verified network-isolated runs and otherwise unknown. Large selection problems may use an explicitly labelled heuristic. Use `--require-offline-repro` for a plan limited to verified local producers. |

### Resource limits

The CLI applies the same deadline across inventory and report generation.
A cancelled directory rolls back to its last committed cursor. Report
cancellation leaves the complete generation available. The next invocation
starts with a fresh budget. Live queries return incomplete status without a
persistent checkpoint. The two commands that run code never replay it.
A stop can occur after an operator-supplied process has already changed files.
Read `commandStarted`, `phase`, `commandExitCode` and `export` before retrying.
The sparse 128 MiB declaration fixture stops before decoding at a 64 MiB
limit. Replacing it with a valid small declaration invalidates the paused
report. Audit and explanation reuse the bytes that passed validation.

RSS and physical storage I/O are sampled. Long system calls can extend the
elapsed time, transient peaks can escape sampling and summed process RSS can
count shared mappings more than once. Linux wait counters include CPU and I/O
blocks even for a short-lived child. A timed observation can stop its own
POSIX process group. A detached process can outlive that group. The optional
isolated worker has separate namespace, copy, output and cgroup controls.

### Offline workspace audit

The five installed wheels ran in separate Linux namespaces with only
the loopback interface and an empty disposable workspace. A parent
project had a declaration and a nested project had none. The first
audit stopped after three entries. Each interpreter resumed generation
1, processed the remaining twelve entries and reported both projects.
An independent read using `--inventory` returned the same project records.
Enabling `--include-hidden --analyze` found `.custom-engine/generated`
with a valid marker and kept it under review. The source canary was
never executed, no child declaration was created and unknown files in
both projects retained their contents. The five results are recorded
in `016-criteria-offline-02.log`.

```sh
fixmem audit "$fixture" --recursive --include-nested --incremental \
    --max-entries 3 --timeout 30s --memory-budget 64MiB --json
fixmem audit "$fixture" --recursive --include-nested --incremental \
    --timeout 30s --memory-budget 64MiB --resume --json
```

The first command intentionally returns status 1 at the entry limit.

### Fleet experiment

The existing CLI workflow in `test_e2e.py` created 104 local Git repositories
in four groups without templates, remotes or commits. The first run failed
during the report. At 64 MiB a Python PATH lookup after the helper's address
space limit could fail during import. Its exit code 1 was ambiguous with Git's
negative check-ignore result. The fix resolves the executable before limiting
the helper and uses a distinct launch failure code. Both `test_git_listing`
and a fresh fleet ran successfully with the original budget.

In `016-criteria-fleet-final.log`, the cold worker measured 733 entries in
0.139551 s with 26,476,544 bytes peak RSS and 958,464 bytes of storage I/O.
The independent warm worker reused 733 entries in 0.109033 s with
26,497,024 bytes peak RSS and 286,720 bytes of storage I/O. A separate
audit stopped at 313 entries and resumed the remaining 420 in 4.080 s.
Reusing the completed inventory gave the same 104 project reports.
The mismatched plan removed zero paths. The reviewed fixture plan
removed 102 caches. One nested secret and one tracked file blocked two
declared caches. All 315 control files, including declarations, unknown
binaries, tracked and protected data, were byte-identical after apply.

A second run under `strace` verified the outcome and counted 610,555
selected system calls across the entire test including Python startup,
Git setup, helper processes, checks, receipts and fixture teardown. Of
these, 17,325 were getdents64, 147,977 openat and 1,060 fsync. The counts
include 83,640 unsuccessful calls, among them checks for absent files.
The timings above are from the untraced run. The separate trace summary
is `016-criteria-fleet-final-syscalls.txt`.

```sh
export FIXMEM_FLEET_METRICS=1
export TMPDIR="$(realpath ../../.pytest_cache)"
.venv/bin/python -m pytest -qs tests/test_e2e.py -k git_fleet
strace -f -qq -c -e trace=%file,getdents64,fsync,fdatasync -U calls,errors,name \
    .venv/bin/python -m pytest -qs tests/test_e2e.py -k git_fleet
```

## P2. Interfaces, standards and distribution

| ID | Status | What the test establishes |
| --- | --- | --- |
| FM-401 | Pass | `test_adapter_probes` checks the four negotiated local queries, read-only host view, unshared network, unavailable tools and backend, invalid schema, policy grants, unsupported versions, size limit and process timeouts. The optional native protocol check is described below. |
| FM-402 | Pass | `test_events` verifies a local append-only producer, approval under live locks, exact reviewed execution, blocks, index generations, observations, reproduction outcomes, interrupted requests and duplicate rejection. Read-only projections passed both local consumer contracts. No service publication or production adoption was attempted. |
| FM-403 | Partial | `test_cache_contract` passed against two digest-checked candidate schema copies and 67 conformance fixtures including the two project examples. Migration preserves v1 documents and rejects unrecognized versions. An upstream commit and release pipeline pin are outstanding in PLF-005. |
| FM-404 | Pass | `test_pressure` and `test_adapter_probes` verify finite foreground JSON and streamed JSONL, optional hostguard policy, PSI, storage, missing counters and inventory age and identity. The status command neither schedules future work nor requests swap changes. |
| FM-405 | Pass | `test_consumers` binds both minimal and fully specified previous call signatures. All 26 exports at tag v0.2.6 (`2b8a51a`) and all 46 at `617e311` remain available. It exercises an import with site packages disabled, JSONL framing, stdout and stderr separation, schema fields, error statuses and child exit 17. Argument compatibility does not waive the additional approval required by FM-112. |
| FM-406 | Partial | `verify_distribution.py` checks the version files, both archives, installed package, console entry point and offline Linux workflow. All six file drift cases and a short cache revision were rejected. A release version, upstream pin and CI artifacts still require PLF-005. |
| FM-407 | Partial | The Linux fleet experiment above ran twice on 104 disposable repositories. The suite also exercises unavailable capabilities and portable safety checks. Native macOS and Windows runs are pending in PLF-003. |

### Optional local probes

The probe run in `016-criteria-adapters-6a652ba.log` used a disposable
root, installed fixos 2.8.0, fixswap 0.9.83, hostguard 0.1.0, Wellman
0.25.0 and the example `wellmanifest/hostguard/examples/linux-host.hostguard.json`.
The sibling fixswap wheel has SHA-256
`bc9dab9aee291c26e8ac73713a19babd2d81a93470d8da32ff1792ac3b218ab3`.
Its dependencies uribus 0.1.0 and uritime-urtlog 0.4.3 were checked
against the sibling lockfile before local installation. The installed
CLI reported OpenAPI operation contract 0.9.5. All four responses passed
validation. The marker and swappiness value were unchanged. The probes
need trusted executables and can read files visible to the caller.
No live integration ran by default.

```sh
fixmem integrations --root "$fixture" --probe fixos --probe fixswap \
    --probe hostguard --hostguard-policy "$policy" --probe wellman --json
fixmem status --pressure "$fixture" --samples 2 --interval 1s --jsonl
```

### Operation history and consumer checks

Wellmanifest Logs 0.5.0 at `182034ff2f6bad30ff02083b2bcfc978134835dc`
reported contract SHA-256
`72e16ac823359879e01722e1e3e7017f50524c8cdf54e8eaec9d8802bc804e36`.
Both the schema adoption and the adopter-owned error catalog passed
`logs_check.py`. The external conformance test verified 18 consecutive
events with the standard stream validator, JSON Schema and both projections.
The test checks the exact digest of the Planfile evidence request class
at `d268a1d` before using its Pydantic validator without starting the API.
It checks Koru's stdio schema bytes at `fd36a4b8` and validates every row.

```sh
logs=/home/tom/github/wellmanifest/logs
python3 -B "$logs/standard/logs_check.py" adoption --root "$logs" \
    --event-schema "$PWD/src/fixmem/contracts/event.schema.json"
python3 -B "$logs/standard/logs_check.py" error-adoption --root "$logs" \
    --catalog "$PWD/src/fixmem/contracts/errors.json"
FIXMEM_CONTRACT_WORKSPACE=/home/tom/github TMPDIR="$(realpath ../../.pytest_cache)" \
    /usr/bin/python3 -IB -m unittest discover -s tests -p test_events.py -v
```

The writer originally linked a failure to an undurable approval and emitted
two error objects if recording a rejection failed. Fault injection now checks
that a failed append stops further writes. A failed approval append prevents
removal. Failure after removal preserves the report and receipt and leaves
the event history visibly unfinished. Keep an independent trusted chain
head and the receipts. No stream can prove absence of a discarded suffix
by itself. The projections are local and deduplicate within one stream.

### Cache schema and adoption

The local cache pack 0.1.0 and the local Wellman source both contain
`project-cache.schema.json` with SHA-256
`f56619506d20ed1703b5409e8b7675e56798388393dbd09bb4ab546481928d2f`.
The external conformance test checks exact hashes for both schema copies,
the two validators, the specification and the example before comparing
JSON Schema draft 2020-12 and the pack checks with fixmem. Both validators
alone accepted characters outside the project identifier pattern.
Fixmem now follows the schema and rejects explicitly empty identifiers.
The tagged and audited root declarations both have SHA-256
`3f3d64c06dbc1e402380c0295db33b7a631db9036f98203c46cbff36a17ad980`.

```sh
FIXMEM_STANDARDS_ROOT=/home/tom/github/wellmanifest \
    /usr/bin/python3 -IB -m unittest discover -s tests -p test_cache_contract.py -v
```

All four tests passed on the explicit run. The ordinary suite omits the
external comparison when those sources are absent. The local cache
checkout had no HEAD or remote. The GitHub repository and HEAD endpoints
both returned HTTP 404. The installed Wellman 0.25.0 did not list the
cache pack. The matching pack in the local Wellman working tree was
uncommitted. The candidate byte hashes are reproducible locally. Keep
the adoption record pending until the standard owner publishes a verifiable
revision and the release workflow can run the corresponding checker.

### Distribution and version checks

The local 0.2.6 candidate from `6a652ba` passed verification in ten
clean virtual environments. Each of CPython 3.10.20, 3.11.15, 3.12.13,
3.13.12 and 3.14.4 installed a wheel and an sdist independently.
Each installation passed 25 CLI calls, 250 in total. The checks include
version and API, protected unknown data, a trusted reproduction under
cgroup limits, checkpoint and resume, inventory reuse, verified optimization, pressure,
event replay and both projections. The installed workflow only previews
cleanup. The CLI on the real ticket checkout also ran with `--dry-run`.
It reported zero candidates and 512 skips for incomplete process visibility.

| Local artifact | SHA-256 |
| --- | --- |
| `fixmem-0.2.6-py3-none-any.whl` | `5df25f9960711381397630e6c5b1261a3d5ae20995bfd6bc5d172074a940a570` |
| `fixmem-0.2.6.tar.gz` | `b94549ebd5a9d97724699e3c0dc652d51ef16ff3077e912fedb80f2f86ff553e` |

All interpreters and build tools were available locally. Two additional
PyYAML 6.0.5 wheels for Python 3.11 and 3.14 were downloaded from the
URLs in `uv.lock` and checked against its exact sizes and SHA-256 values.
The installation steps then ran offline. The verification compares 54
installed files with source, including all three event contract files,
verifies wheel RECORD entries and checks the
console entry point without the source tree on the import path.

```sh
set -eu
unset PYTHONPATH
export TMPDIR="$(realpath ../../.subactor/recovery)"
artifacts="$(mktemp -d "$TMPDIR/016-dist-XXXXXXXX")"
dependencies="$TMPDIR/016-criteria-lang-deps"
uv build --offline --out-dir "$artifacts"
for version in 3.10 3.11 3.12 3.13 3.14
do
    for package in "$artifacts"/*.whl "$artifacts"/*.tar.gz
    do
        environment="$artifacts/env-$version-${package##*.}"
        uv venv --offline --python "$version" "$environment"
        uv pip install --offline --find-links "$dependencies" --python "$environment/bin/python" "$package"
        FIXMEM_TEST_CGROUP=1 "$environment/bin/python" -I tests/verify_distribution.py \
            --artifacts "$artifacts" --scratch "$TMPDIR"
    done
done
```

In the first expanded installation run, a fixture used an unsupported
correlation ID. The CLI now reports the allowed format before creating
an empty log. The corrected fixture uses `ticket-016`. Separate copies
with changed VERSION, package metadata, lockfile, badge, release heading
or inconsistent adoption state were rejected. So was a short revision.
The verifier's additional `--require-cache-revision` check currently fails
on the pending adoption. Release approval, CI evidence and comparison
with published hashes remain separate steps.

## Local validation matrix

The complete suite used pytest 9.2.0, PyYAML 6.0.5 and Linux cgroup checks.
Each row represents one full suite run on `05a0927`. The last two columns
count separate invocations of the installed command in isolated virtual
environments. Durations include fixture setup and teardown. Some suites
ran concurrently, so durations are unsuitable for comparing interpreters.

| CPython | Passed | Subtests passed | Skipped | Suite seconds | Wheel CLI | Sdist CLI |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3.10.20 | 564 | 533 | 3 | 435.30 | 25 | 25 |
| 3.11.15 | 564 | 533 | 3 | 458.82 | 25 | 25 |
| 3.12.13 | 564 | 533 | 3 | 464.07 | 25 | 25 |
| 3.13.12 | 564 | 533 | 3 | 328.97 | 25 | 25 |
| 3.14.4 | 564 | 533 | 3 | 329.41 | 25 | 25 |

Two skips in each suite require explicit external contract sources.
The separate runs above passed all five cache tests and all 14 event
tests. The last skip needs native Windows junctions. Linux and Wine
results leave that check open.

On the initial 3.10 run a 0.5 s fixture deadline interrupted creation of
the start marker. On 3.14 a 0.6 s deadline expired during preparation.
Both returned the correct timeout report. The tests now cover expiry
during setup separately. The process group test allows three seconds
for the operation and checks that a grandchild acquired and released a
file lock. All three interruption cases passed with an added 690 ms
setup delay. The product's deadline behavior is unchanged.

Run these commands from the ticket worktree. Set `PYTHON` to an interpreter
with pytest and PyYAML. The 3.10, 3.11 and 3.14 runs also disabled pytest's
cache provider while sharing the checkout.

```sh
TMPDIR="$(realpath ../../.pytest_cache)" PYTHONPATH="$PWD/src" \
    FIXMEM_TEST_CGROUP=1 "${PYTHON:-.venv/bin/python}" -m pytest -q -rs
git diff --name-only --diff-filter=AM origin/main...HEAD -- '*.py' | \
    xargs ruff check --isolated --no-cache --select F
uv lock --check --offline
git diff --check origin/main...HEAD
wellman check
```

Ruff's F checks, the offline lockfile check and Git's whitespace
check passed. Local Wellman 0.25.0 returned status 1. The repository
lacks `.governance/manifest.json` (`GOV-MANIFEST-MISSING`) and the
worktree checker reported `GOV-WORKTREE-OVERLAP-001` for tickets 004
and 008 on `README.md`, `src/fixmem/cli.py` and `src/fixmem/diagnostics.py`.
Existing worktrees were left intact. Governance adoption, release
approval and independent CI remain pending. No package was published.

### Documentation and delivery checks

The tracked GitHub workflow declares Ubuntu on 3.10 and 3.13. The local
matrix provides no independent CI approval. The repository has no
protected writer lease for this ticket and no release authorization.

The documentation checker at `68b1dedf00b88649ad6fff9e309554d5ee5478d2`
found no metadata or index issues in either analysis. It returned
`DOCS_ADOPTION` because `.governance/docs.json` is missing. Against the
upstream base, it also reported `DOCS_METADATA` for the packaged
`src/fixmem/contracts/errors/FIXMEM-OPERATION-001.md` runbook.
The Logs checker accepts this catalog and page. The Docs checker only
recognizes the runbook exception under a top-level `errors/` directory.

A two-file fixture used the identical bytes at
`logs-error-catalog.v1.json` and `errors/FIXMEM-OPERATION-001.md`.
Logs accepted it and Docs recognized the page as a runbook. Those paths
fall outside ticket 016. Adoption needs an authorized source layout
and packaging check that retain one canonical runbook and preserve its
installed location. No governance configuration was changed.

<!-- docs:section hypotheses -->
## Interpretation

Platform differences in process visibility and filesystem metadata could
change the set of eligible paths. Test those capabilities on the target
host before treating a Linux result as portable.

<!-- docs:section limitations -->
## Remaining limits

The six partial cases still require native evidence, a decision by the
cache standard owner or a reviewed distribution. A successful run with
local fixtures cannot attest to a published archive or deployed service.

<!-- docs:section recommendations -->
## Next acceptance steps

Run the portable safety, inventory and fleet suites on native macOS and
Windows workers under PLF-003. Under PLF-005, verify the agreed declaration
location and adopted cache revision, then compare the approved package
hashes with the distributed files.
