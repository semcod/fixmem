Address FM-001 through FM-010, bound index memory (FM-011), and track remaining 0.2.7+ requests including FM-012 in TODO.md. No cleanup or publication.

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #25, integrated commit `6f3b1da319baae18a5dfd8cb2e17aad60517829f`.


Based on c384e26 after PR #14. The new SQLite queue replaces v2 JSON
checkpoints. The first resume of a v2 database starts a fresh generation
and retains inventory rows until a successful scan. Schema v5 also checks limits inside
directories. An unreadable directory stays pending until retried.
The index rejects existing symlinks before opening SQLite. This preflight
does not guarantee protection from concurrent replacement of SQLite paths.

Continuation requested on December 20. Extend classification with versioned
profiles, evidence from project manifests and Git, and actual declaration
matches. Never execute project scripts or infer regeneration from ignored status.

Continue scan integrity with SQLite metadata and Compose-aware protection for
project bind mounts. Use a safe YAML reader without executing Compose.

Continuation for wide-directory scanning. Enforce file, time and memory
limits during traversal. Resume by entry identity within a generation and
invalidate changed partial directories before pruning.

Use the existing audit commands for explicit incremental inventory, resume,
timeout and memory budgets. Reuse indexed directory listings and sizes while
keeping declaration writes separate from incremental reports.

FM-012 continuation after PR #21. Bind opt-in optimizer timing samples to
the current project, relative path and reproduced content. Keep estimation
as a labelled fallback. Never execute commands in optimize or remove source
data. Test reproduction only with trusted commands in disposable fixtures.

Continuation for shared CPU, storage I/O, RSS and elapsed-time limits during
index traversal and incremental audit. Preserve checkpoints across resource
stops, including cuts between indexing and report generation.

Audit of upstream 617e311. Stabilize the existing repro/optimizer evidence
path and SQLite checkpoints (FM-101 through FM-107 and FM-305). Require
unprivileged isolation and exact content equality for successful verification.
Use only trusted temporary test commands. Track other requests in TODO.md.

FM-206 classification follow-up. Extract literal write destinations and
simple Python path expressions. Keep unfamiliar paths as evidence only.

December audit continuation against 617e311. Reduce inventory writes while
preserving complete generations and bounded checkpoint recovery. Measure
cold, warm and observed incremental scans against the PLF-002 goals. Reuse
the inventory for workspace accounting (PLF-006) and correlate source,
observation and reproduction evidence without authorizing removal. Keep
the other Planfile requests separate, including release and housekeeping.

Finish declaration safety and integrity. Flag overlapping policies and
duplicate coverage, protect descendants of retained paths, reject
nonregular declarations, and preserve the operator's opt-in apply model.

For the shared inventory requirement, reuse one explicitly supplied index
report across existing read-only commands. Bind a report to the database,
project root and completed generation. Never supply cached safety decisions
to apply. Record the second million-file accounting run and cross-version
test outcomes in the validation report.

Continue the December request to bind a reviewed optimizer selection to
the existing clean workflow. Keep optimize read-only. Validate the plan
digest, original scope, project membership, live device, declaration and
per-target observations before the first removal. Never widen the reviewed
set. Require operator confirmation and preserve the receipt path. Exercise
apply only in disposable test projects. No workspace cleanup or publication.

Continue the December integrity review on the same local workstream. Preserve
literal discovered names, align path explanations with live eligibility checks
and test non-UTF-8 scan errors through reset and resume. Carry verified
multi-output reproduction evidence into diagnostics. Do not assign a joint
duration to an individual output or infer permission to clean from evidence.

FM-206 follow-up for project configuration. Resolve simple path constants
from local Python settings already included in the source scan. Keep the
analysis bounded, never import project code and bind the result to both
the writer and its settings before reusing it as review-only evidence.

The supplied `fixmem-TODO-617e311.md` on 20 December adds exact acceptance
criteria for FM-101–112, 201–214, 301–308 and 401–407. Its SHA-256 is
`8b0a7cd4703f22ff41992e37771346afc01427508ea0c17efd773920910aae89`.
Use the existing inventory, diagnostics, analysis, cleanup, observation and
regeneration paths. Reproduce remaining failures on isolated fixtures before
fixing them. Record per-ID status, commands and limitations under docs.
Keep published integrations, CI rollout and release authority in the
existing Planfile workstreams. No changes to host settings or user data.

For FM-401, FM-402 and FM-404, exercise the optional read-only sibling
protocols, aggregate pressure and local event export against the acceptance
criteria. Keep the existing default CLI behavior. PLF-001 and PLF-004 retain
their rollout and external adoption work. No posting events to another
service, unattended daemon, approval grant or application to a host.

The December 20 continuation starts at `00c863a`. Recheck the remaining
acceptance gaps in the supplied checklist. Exercise FM-111, FM-306 and
FM-407 against available system capabilities, including isolated Windows
Python tests under Wine. Check conflict handling and local package gates
for FM-213, FM-403 and FM-406. Keep native platform sign-off, the upstream
cache decision, CI rollout and release in PLF-003 and PLF-005.

The [acceptance report](../../docs/analysis/acceptance-617e311.md) records
the results per ID. The [earlier measurements](../../docs/analysis/scan-integrity-016.md)
retain their original scope and revision.

Continue the local acceptance review from `b81f535` for FM-110, FM-111
and Git tracking evidence. Protect files mapped into live processes and
data tracked by any enclosing repository, using the existing process
snapshot and Git listing. Verify with disposable fixtures and preserve
the native-platform and publication dependencies.
