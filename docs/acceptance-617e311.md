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
