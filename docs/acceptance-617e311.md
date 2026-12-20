# Acceptance checks for fixmem at 617e311

Source checklist `fixmem-TODO-617e311.md` from 20 December 2026,
SHA-256 `8b0a7cd4703f22ff41992e37771346afc01427508ea0c17efd773920910aae89`.
The reviewed upstream revision is `617e311ce7095c59c3bdb62a1e72e885801c7a62`.
Ticket 016 already contained local changes through `24b36d9` when this
checklist arrived. See [the earlier validation log](scan-integrity-016.md).
Version 0.2.6 remains unpublished from this worktree.

**Pass** means the acceptance case ran locally on Linux. **Partial** means
some required behavior or platform still needs verification. **Open** means
the acceptance case remains outstanding. Removal and reproduction tests
only use disposable fixtures with controlled commands. No real project was
cleaned. Test names below refer to files under `tests/`.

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
| FM-110 | Pass | `test_diagnostic_sources` checks a live open file and its parent, shared process inspection and incomplete visibility. Inconclusive absence is reported as null. |
| FM-111 | Partial | `test_cleanup_boundaries`, `test_cleanup_guards` and `test_portable_adapter` cover an isolated same-device bind, a moved directory, link and identity changes, hardlinks and unavailable inspection. Apply is disabled without descriptor-relative removal. Native macOS and Windows runs are pending. |
| FM-112 | Pass | `test_plan_acceptance`, `test_selection`, `test_cleanup_integrity` and `test_workspace_snapshot` exercised manifest edits, policy changes, a later lock or full receipt volume, interrupted progress and SIGKILL. A missing or mismatched approval fails closed in Python and the CLI. |

An operator must review a new dry run after these changes. Grouped approval is
a precondition for starting. A late I/O error or an uncooperative writer may
interrupt work after successful operations. The receipt and progress file
show that boundary. No rollback or instantaneous filesystem snapshot is
implied. The operator should quiesce other writers.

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
| FM-211 | Pass | `test_source_destinations`, `test_profiles` and `test_correlation` compare audit and classification using static source hashes, observed identities and checked reproduction digests. Category or type conflicts, tracked data and failed verification cannot authorize deletion. |
| FM-212 | Pass | `test_reconcile_acceptance` and `test_streaming_validation` check exact diffs and exclusive coverage, conflicts, manual rule retention, stale hashes, competing creation, edits during sync and repeatable no-ops. Advisory locks serialize cooperating writers. The final hash check and rename are separate operations for other editors. |
| FM-213 | Partial | `test_reconcile_acceptance` and `test_declaration_policy` preserve an existing directory and report CACHE-DIRECTORY-CONFLICT. The live `wellmanifest/cache/spec/CACHE.md` only specifies root `.cache`. A second location needs upstream agreement. |
| FM-214 | Pass | `test_writer_trace` and `test_watch` exercise an actual forked child writing and deleting a transient file. The PID matches the recorded child. Missing strace, timeout, record limits, external paths, credential paths and the default without tracing are covered. Linux write syscalls only. |

## P1. Resource and performance checks

### Measured single-directory inventory

Linux x86-64, CPython 3.12.13, ticket code `9b4f330`, 20 December 2026.
Each fixture held N empty regular files in one directory and one declaration.
No real project was traversed by these benchmark runs. The private databases
and numbered fixtures were removed, and absence was checked afterwards.
The 64 MiB limit applies per worker, with a separate peak gate for the
scenario driver including teardown. These are individual local runs with
uncontrolled filesystem caching and other host activity.

| Files | Cold seconds | Warm seconds | Cold peak bytes | Warm peak bytes | Database bytes | Scenario peak KiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 0.058898 | 0.038638 | 26,255,360 | 26,087,424 | 180,224 | 27,452 |
| 100,000 | 1.763955 | 1.537801 | 28,307,456 | 28,413,952 | 12,447,744 | 29,368 |
| 1,000,000 | 21.665971 | 15.244359 | 28,323,840 | 28,246,016 | 128,487,424 | 31,712 |

The cold and warm columns measure full traversals in different interpreters.
The event refresh requires a continuous Linux watcher. After one creation,
one deletion and one edit it inspected four entries, including the parent.
A separate full scan reused every row. The timings below include a check
that the live and indexed audit agreed on all N matches.

| Indexed entries | Checkpoint count | Remaining at resume | Event refresh seconds | Indexed audit seconds |
| ---: | ---: | ---: | ---: | ---: |
| 1,002 | 501 | 501 | 0.043784 | 0.022956 |
| 100,002 | 50,001 | 50,001 | 0.103806 | 1.643924 |
| 1,000,002 | 500,001 | 500,001 | 0.031049 | 12.869557 |

The local receipts are `016-criteria-perf-v1-{1000,100000,1000000}.jsonl`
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

RSS and physical storage I/O are sampled. Long system calls can extend the
elapsed time, transient peaks can escape sampling and summed process RSS can
count shared mappings more than once. Linux wait counters include CPU and I/O
blocks even for a short-lived child. A timed observation can stop its own
POSIX process group. A detached process can outlive that group. The optional
isolated worker has separate namespace, copy, output and cgroup controls.
