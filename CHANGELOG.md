# Changelog

## [0.3.1] - 2026-12-31

### Added
- Separate zRAM vs non-zRAM swap and CPU PSI reporting in pressure output (`#39`, `ticket-033`).
- Closed DockURI v1 catalog, outputSchema contracts, and conformance tests (`#33`, `#34`).

### Changed
- Upgraded `wellmanifest/new-project` adoption (`#31`, `#32`).

## [0.3.0] - 2026-12-20

### Release acceptance
- Support the published alternate `.cache.json` declaration beside a real `.cache` storage directory. Explicit initialization preserves existing data and approved plans bind the selected file.
- Pin the published cache 0.2.0 and Wellman 0.27.0 compatibility sources. CI verifies the exact source bytes, native platform capabilities, and wheel/source distributions.

### Safety changes
- Check tracking in enclosing Git repositories even for projects with their own Git root.
- Protect file-backed Linux memory mappings after the original file descriptor closes, including processes with empty command lines.
- Clean requires the reviewed plan ID for every apply, including Python callers. Regenerate old previews. Project identity, declaration bytes and policy are now bound to the plan.
- Workspace cleanup locks all projects and prepares receipts before execution. A bounded progress record identifies the last attempted path after interruption.
- Refuse removal without descriptor support, across nested mounts or after moving a checked directory. Empty reproduced outputs can no longer qualify as verified regeneration.
- Protect XDG state, data and configuration even inside a cache folder. Missing home information and late aliases block removal.
- Recheck all reviewed targets after preparing receipts. Newly open or tracked paths, new Compose mounts and stale regeneration inputs block the group before the first removal.

### Added
- Verify wheel and source contents before installation and optionally compare both SHA-256 digests with an approved report.
- Ship the digests used for cache compatibility checks. The optional release check verifies the adopted commit and the tested files in a trusted local checkout.
- Opt in to local operation events with `--event-log`. Inspect the history and export Planfile or Koru records through `integrations --replay`.
- Use `status --pressure` for finite host samples with index freshness, or `integrations --probe` for read-only protocol checks of trusted sibling tools.
- `observe --trace-writes` can attribute transient file writes to traced Linux child processes. Trace collection and command execution are both opt-in.
- Checkpoint a report with `--incremental` and resume it against the same inventory policy. Apply time, CPU, RSS and I/O budgets to shared queries and supervised commands.
- Measure isolated cold and warm benchmark scans, confirm cleanup of the temporary database, and report a distinct free-space delta after an approved operation.
- Report wall time, CPU and block I/O from verified reproductions. Explain the cost range and selection method in optimizer results.
- Review the exact reconcile diff and optionally bind it with `--expect-plan`. Concurrent declarations are checked again before replacement.
- Audit and reconcile accept `--include-hidden` for unfamiliar hidden directories. Nine marker-based technology profiles add review-only evidence.
- Static analysis distinguishes literal Python reads, writes and removals, reports file kinds and exposes conflicting evidence.
- Python analysis follows local path constants, including explicit path constructors with unfamiliar names, and verifies the writer and settings digests before reusing a finding.
- Opt in to verified offline regeneration with `optimize --require-offline-repro`. Preserve inputs and recheck measured dependencies, tool identity and output before acting on a saved selection.
- Optional `repro --require-cgroup` verifies aggregate memory, swap, task and CPU limits for the isolated worker and checks for remaining children.
- Explicit, versioned data-only technology profiles on audit, classify and explain via `--profile-file`
- Reuse the same generation through `--inventory REPORT` on discover, audit, analyze, scan, cache coverage, classify, explain and optimize
- Read-only `audit --analyze` and repeatable `--evidence` on audit, classify and explain correlate source, observation and reproduction reports with current files
- `fixmem repro PATH --remove REL -- COMMAND...` requires unprivileged Linux Bubblewrap isolation and compares all output contents
- Reproduction evidence tracks local scripts, manifests, lockfiles and repeatable `--input` sources. Changes invalidate measured costs and reproduction claims.
- `clean --optimization-plan` previews an exact saved selection. Applying it requires a separately reviewed plan ID, explicit confirmation and a fresh eligibility check for every selected project.
- Read-only `fixmem integrations --json` report for sibling tools and capability boundaries; E2E CLI workflow tests
- Stable Python API metadata (`API_VERSION`, `api_info()`) plus expanded `fixmem` exports; global `--jsonl` emits compact one-object-per-line JSON
- `fixmem index` and `fixmem observe` accept `--max-seconds`/`--max-memory-mb` budgets and report `stoppedReason`; `fixmem bench PATH --json` measures cold/warm index scans and cleans up its temporary DB
- Read-only `fixmem analyze PATH --json` reports known cache names and unfamiliar write destinations with file and line evidence
- `fixmem index` supports `--max-seconds` budgets, persisted read errors, a writer lock, atomic generation publication and `--resume` without pruning previous rows until a complete scan
- `fixmem index PATH --json` maintains an incremental SQLite inventory index at `.fixmem/index.sqlite3` with reuse, changed/added/removed counters and truncation-safe updates
- `fixmem observe PATH -- COMMAND...` records created/modified/deleted paths from a command and classifies newly created cache candidates without deleting anything
- Read-only `fixmem optimize PATH --target-free 30GiB --strategy min-regeneration-cost --dry-run` plans a minimal-cost subset of cleanup candidates to reach a free-space target without deleting anything
- Read-only `fixmem xdg --json` report resolves XDG cache/state/data/config roots and classifies cache entries as reviewable generated data; XDG state/data/config cleanup is blocked as `xdg-durable`
- `CACHEDIR.TAG` cache declarations are discovered, classified and require review before `.cache` writes
- `discover --include-nested` and `audit --include-nested` support monorepo/nested project discovery
- CLI project-root detection recognizes repository manifests without requiring `.cache`

### Fixed
- Include occupied declaration paths in workspace reports. Refuse a batch of declaration updates before the first merge when the preview already contains an invalid document or a storage conflict.
- Allow private observation to compare full listings without enabling persistent index writes on path-only systems. Measure the Windows working set and use a conservative peak for macOS scan budgets.
- Refuse unsupported benchmark writes before creating a fixture. The opt-in driver uses the same RSS units as the worker processes.
- Read Windows file identities with a direct metadata lookup so a regular child stays on the correct volume. Treat reparse points as links in snapshots.
- Protect open names escaped by `lsof` and report ambiguous results as incomplete. Anchor the fallback cleanup lock to the checked directory.
- Exclude paths below bind mounts, recheck moved parent directories and refuse removal on systems with only path-based operations.
- Share observed process use across classification and explanation, including open descendants and incomplete visibility.
- Count source exclusions and parse errors, and detect an empty file replaced during a read.
- Check pending directory membership before resuming the index and attach inotify watches through pinned directory descriptors.
- Reject unrelated files beside an existing SQLite inventory before opening for recovery. Check interrupted initial scans as well as later generations.
- Use the changed generation and path to compute watched differences. A small edit no longer scans the whole listing index for every reported path.
- Reuse indexed file kinds for read-only wildcard validation and verify directory identity after enumeration. New listing indexes cover generation checks.
- Reject empty reproduction targets as verification evidence, including when a legacy report is reused for planning.
- Write large CLI reports in batches to avoid holding a second full JSON or JSONL document in memory.
- Bound transient Python parser allocations on budgeted Linux audits and surface incomplete source analysis in the enclosing project and workspace reports.
- Track correlated Python branches, standard-library aliases, simple directory changes and environment fallbacks for destinations. Report malformed sources as incomplete.
- Compare executable status on reproduced files and report per-path differences. Recheck all outputs together for classification without assigning a shared duration to individual paths.
- Preserve unreadable scan checkpoints for non-UTF-8 names and integer overflow. Emit JSON errors for machine-readable invocations and parse byte targets without floating-point rounding.
- Explain individual paths with the same live policy checks as cleanup, including open files, verified run results and skipped descendants. Refuse equivalent unrestricted wildcard spellings.
- Escape literal filenames in audit, reconcile and observe suggestions. Keep unrepresentable names out of generated declarations.
- Stream live discovery, source analysis, disk-image enumeration and declaration validation on wide directories.
- Recheck original output contents after reproduction and bind evidence to command arguments and the executable identity.
- Project updates, observation and cleanup reject linked project roots and ancestors. Direct declaration validation preserves link identity.
- Stream declaration checks with exact counts and bounded samples. Git tracking queries page through a private file and respect explicit Linux audit memory limits.
- Coverage data is retained as evidence across discovery, classification and observation. Output patterns respect actual object types and nested project declarations.
- Overlapping paths and hard links contribute once to workspace scan, audit and plan totals. Optimizer targets respect mount boundaries and share process and Git snapshots across projects.
- Overlapping declarations now retain protected subtrees and flag policy conflicts, redundant coverage and wrong kinds. A directory occupying the declaration path is preserved.
- Declaration updates and cleanup receipts use atomic writes through verified parent directories. Incomplete process snapshots and failed glob scans block normal cleanup.
- Use `lsof` for process inspection on non-/proc systems when available. Platforms without safe removal support retain read-only previews.
- Empty `.git` placeholder directories are ignored. Inaccessible or unsafe Git metadata blocks automatic cleanup.
- Removal uses directory descriptors plus `O_NOFOLLOW` parent traversal and rejects symlink swaps, inode changes and cross-device traversal
- Cleanup fails closed when the initial receipt cannot be written; `--allow-unreceipted` is an explicit emergency mode and `FIXMEM_EMERGENCY_DIR` provides a fallback journal
- Concurrent cleanup applies are blocked by `.fixmem/cleanup.lock`
- Cleanup fails closed when open files of other users' processes cannot be verified; `--allow-unverified-open-files` is an explicit acknowledgment
- Cleanup revalidates path type, content and run result immediately before removal
- Partial removal failures are reported with `status: completed-with-errors` and a non-zero exit code
- `clean` keeps qcow2 bases used by other images, folders holding databases, and runs that failed or have no recorded result
- `clean` no longer follows a symlink and removes its target
- Git protection uses the repository enclosing each path
- Discovery descends into folders that only group repositories
- The receipt is written before the first removal

### Changed
- Workspace cleanup shares one open-file snapshot and Git index per phase across projects.
- `clean --apply` skips `cleanup: manual` entries unless `--include-manual` is given
- Cleanup plans include a deterministic `planId`; `--expect-plan PLAN_ID` rejects a changed plan before removal

## [0.2.6] - 2026-12-19

### Docs
- Update README.md

## [0.2.5] - 2026-12-19

### Docs
- Update README.md

## [0.2.4] - 2026-12-19

### Docs
- Update README.md

## [0.2.3] - 2026-12-19

### Docs
- Update README.md

## [0.2.2] - 2026-12-19

### Docs
- Update README.md

## [0.2.1] - 2026-12-19

### Docs
- Update README.md

## [0.2.0] - 2026-12-19

### Docs
- Update README.md

### Test
- Update tests/test_fixmem.py

### Other
- Update .cache

## [0.1.5] - 2026-12-19

### Docs
- Update README.md

### Test
- Update tests/test_fixmem.py

## [0.1.5] - 2026-12-19

### Docs
- Update README.md

### Test
- Update tests/test_fixmem.py

## [0.1.4] - 2026-12-19

### Docs
- Update README.md

### Test
- Update tests/test_fixmem.py

## [0.1.3] - 2026-12-19

### Docs
- Update README.md

### Test
- Update tests/test_fixmem.py

## [0.1.2] - 2026-12-19

### Docs
- Update README.md

## [0.1.1] - 2026-12-19

### Docs
- Update AGENTS.md
- Update CHANGELOG.md
- Update README.md
- Update TODO.md
- Update docs/README.md
- Update docs/architecture.md
- Update project/TICKETS.md
- Update project/ticket-001/README.md

### Test
- Update tests/test_fixmem.py

### Other
- Update .cache
- Update .env.example
- Update .gitignore
- Update .wellmanifest/adoption.json
- Update LICENSE
- Update VERSION
- Update project/ticket-001/intent.json
- Update uv.lock


## 0.1.0 - 2026-12-19

- Initial `fixmem` package for RAM/swap and storage inspection.
- Extracted storage decision rules and date-partition retention scanning from
  `semcod/fixos`.
- Reads the same memory/swap facts as `semcod/fixswap` and reports the
  compatible policy decision without mutating host settings.
- Added `.cache` creation, validation, matching and receipted dry-run cleanup.
- Added renewable cache defaults (`__pycache__`, `.pytest_cache`, ruff/mypy/code2llm caches, `build`, `dist`, `*.egg-info`, libguestfs cache).
