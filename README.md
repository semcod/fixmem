# fixmem


## AI Cost Tracking

![PyPI](https://img.shields.io/badge/pypi-costs-blue) ![Version](https://img.shields.io/badge/version-0.2.6-blue) ![Python](https://img.shields.io/badge/python-3.9+-blue) ![License](https://img.shields.io/badge/license-Apache--2.0-green)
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

## Commands

```sh
fixmem status --json
fixmem storage [PATH] --json
fixmem cache init [PATH] --artifacts
fixmem cache add [PATH] PATTERN --kind directory --disposition temporary --cleanup after-success --reason "..."
fixmem cache list [PATH]
fixmem cache validate [PATH]
fixmem cache match [PATH] --json
fixmem clean [PATH] --dry-run
fixmem clean [PATH] --apply --yes
fixmem clean [PATH] --apply --yes --include-manual  # also remove reviewed cleanup=manual entries
fixmem clean [PATH] --apply --yes --expect-plan PLAN_ID  # require reviewed dry-run plan
fixmem clean [PATH] --apply --yes --allow-unreceipted    # explicit emergency mode when no receipt can be written
fixmem clean [PATH] --dry-run --image-root ~/vms     # also look there for disk images that use a base from PATH
fixmem clean ~/github --dry-run              # discover all projects with .cache
fixmem clean ~/github --apply --yes          # clean all matched temporary/generated paths
fixmem scan ~/github --json                  # workspace scan
fixmem audit [PATH] --json                   # find undeclared cache/build paths
fixmem audit [PATH] --write                  # merge safe discovered entries into .cache
fixmem audit [PATH] --write --include-review # also write build/dist/node_modules-style review entries
fixmem audit [PATH] --recursive --include-nested # include projects nested inside a project/repository
fixmem discover [PATH] --recursive --include-nested --json
fixmem xdg --json                           # XDG cache/state/data/config roots and cache entries
fixmem integrations --json                  # sibling tool availability and capability boundaries
fixmem observe --json PATH -- COMMAND...    # observe filesystem changes made by a command
fixmem repro PATH --remove REL -- COMMAND... # verify regeneration in an isolated sandbox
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

By default `--write`/`reconcile --apply` adds only safe cache suggestions; review-required suggestions (`build`, `dist`, `node_modules`, `target`, `work/*`, etc.) require `--include-review`. Reconcile output includes an added-entry diff.

`fixmem audit` walks a project (or every project under a workspace with `--recursive`, including projects without `.cache`) and reports known regenerable paths that are missing from `.cache`; `--write` merges safe suggestions into the file. `fixmem index PATH --json` maintains a persistent SQLite metadata index at `.fixmem/index.sqlite3` (ignored by `.fixmem/.gitignore`). Repeated scans reuse unchanged entries and update only changed, added or removed paths; a truncated or unreadable scan is reported as incomplete and never deletes previously indexed rows. `--max-files`, `--max-seconds` and `--max-memory-mb` stop a scan with a checkpoint and a `stoppedReason`; `--resume` continues from the saved pending directories and only removes unseen rows after a complete scan. `--reset` rebuilds the root entries, and the command exits non-zero when a scan is incomplete. `fixmem bench PATH --json` measures cold and warm index scans, throughput, peak RSS and removes its temporary benchmark database.

`fixmem analyze PATH --json` statically scans Python AST and JS/TS/shell source lines (read-only) for write/mkdir/remove operations referencing known cache names such as `.pytest_cache`, `__pycache__`, `build`, `node_modules` or `work`. Findings include file/line evidence, suggested disposition/cleanup and a review requirement; no file is modified.

`fixmem observe PATH -- COMMAND...` snapshots the tree before and after running a command (`--max-files`, `--max-seconds`, `--max-memory-mb` add scan budgets and `stoppedReason`) (skipping VCS internals) and reports created, modified and deleted paths. Newly created known cache directories/files and `CACHEDIR.TAG` markers become reviewable candidates; other new files stay in `unknownCreated` and are never treated as deletions. `--max-files` marks truncated snapshots as incomplete, and the command's exit code is returned. `fixmem repro PATH --remove REL -- COMMAND...` copies the project into a sandbox (skipping `.git`, `.fixmem`, `.worktrees`, `.subactor`), removes only the selected relative paths in the copy, runs the command and reports which paths were regenerated. The original project is untouched; `--sandbox-root` can place the copy elsewhere (or under `.fixmem/`) and `--keep-sandbox` retains it for inspection.

`fixmem optimize PATH --target-free 30GiB --strategy min-regeneration-cost --dry-run` is a read-only planner that selects cleanup candidates needed to reach the target free-space goal. It estimates regeneration cost heuristically from the cache/build class, reports selected paths, reclaimed bytes and estimated regeneration minutes, and never deletes anything; `--include-manual` adds reviewed `cleanup: manual` entries, `--allow-unverified-open-files` and `--image-root` work as for `clean` (without root the first one is needed to get any candidates), and `largest-first` is available as a simpler strategy. The command exits non-zero when the target cannot be achieved.

`fixmem xdg --json` resolves `XDG_CACHE_HOME`, `XDG_STATE_HOME`, `XDG_DATA_HOME` and `XDG_CONFIG_HOME` (with spec defaults) and lists cache entries as reviewable generated data; XDG state, data and config paths are reported as durable/protected and cleanup blocks them with `xdg-durable`. `fixmem discover PATH --recursive` lists project roots without requiring `.cache`; add `--include-nested` to include projects inside a monorepo or repository. Directories containing a valid `CACHEDIR.TAG` signature are reported as `source: cachedir-tag` cache candidates, require review before `.cache` is written, and are classified as `generated` / `cleanup: manual`. CLI commands recognize projects without `.cache` from standard repository manifests, while a directory that only groups nested projects is treated as a workspace. `--depth` counts the root as depth 0 and is exact.

When PATH has no root `.cache`, `fixmem clean`/`scan` discover descendant projects with a regular `.cache` (up to `--depth`, default 4) and process all of them together. Workspace cleanup planning takes one process/open-file snapshot and shares one Git index across all projects instead of repeating the work per project. Each project writes its own receipt under `.fixmem/receipts/`; matched directories are removed recursively with their contents, while symlinks, durable/protected/evidence entries and non-matching files are never touched.

`classify`, `explain`, `cache coverage` and `cache verify` are read-only diagnostics; they never delete or modify project data.

`fixmem clean` is a dry-run by default and `--dry-run`/`--apply` are mutually exclusive. `--apply` requires `--yes` and resolves only paths matched by `.cache` entries with `temporary` or `generated` disposition. A path stays, with the reason listed under `skipped`, when:

- `manual-review`: the entry says `cleanup: manual`; add `--include-manual` after reviewing the dry run;
- `success-unverified`, `run-failed`: a `temporary` entry with `after-success` needs a JSON file directly in the folder with `passed`, `ok` or `success` set to `true`, and none set to `false`;
- `disk-image-in-use`, `disk-image-unverified`: a qcow2 image elsewhere in the project uses a base from this path, or part of the project could not be read to rule that out;
- `database-file`: a database is anywhere inside (rebuildable tool caches such as `.mypy_cache` are exempt);
- `open-files-unverified`: open files of processes owned by other users cannot be read; by default cleanup is blocked until the operator explicitly acknowledges this with `--allow-unverified-open-files`;
- `git-tracked`, `nested-repository`, `protected-path`, `foreign-mount`, `symlink`, `unsafe-path`, `open-by-process`, `unreadable-content`;
- `contains-skipped-path`: something inside it has to stay.

Each cleanup plan includes a deterministic `planId`. Pass it to `--apply --expect-plan PLAN_ID` to prove that the operator reviewed exactly the current plan; a changed plan is rejected before any removal. Content and observation checks run again immediately before each removal.

Limits: overlays outside the project are found only below folders given with `--image-root`, formats other than qcow2 are not followed, and files opened by other users' processes are visible only to root. On platforms without `/proc`, open-file visibility uses `lsof` when available and otherwise fails closed (blocking cleanup until `--allow-unverified-open-files`). Removal uses descriptor-based `O_NOFOLLOW` traversal where available and a revalidated portable fallback otherwise. The plan lists such gaps it detects under `warnings`; if they affect open-file visibility, cleanup stays blocked unless `--allow-unverified-open-files` is given.

The receipt under `.fixmem/receipts/` is written before the first removal and completed at the end, so an interrupted run leaves the list of planned paths. If the receipt cannot be persisted, cleanup fails closed with `status: receipt-failed` unless the operator explicitly passes `--allow-unreceipted`; an optional `FIXMEM_EMERGENCY_DIR` provides a fallback journal on another filesystem. A receipt reports `status` (`finished`, `finished-unreceipted`, `completed-with-errors`, `interrupted`, `receipt-failed`, `receipt-update-failed`, `plan-mismatch`, `locked`) and `passed`; cleanup exits non-zero when any removal fails or a plan does not match.

An exclusive lock on the project folder (`flock`) prevents concurrent `fixmem clean --apply` runs. It needs no disk space and ends with the process, so a full disk or a killed run never leaves the project locked. Removal walks parent components with `O_NOFOLLOW` directory descriptors, deletes entries relative to those descriptors and rechecks inode/type, mount and content before deleting, so a symlink swap or cross-device traversal fails closed.

The Python package exposes `API_VERSION`, `api_info()` and the main analysis, diagnostics, index, observe, optimize, XDG and workspace functions from `fixmem`. Commands accept `--jsonl` (globally before a `--` command separator) for compact one-object-per-line JSON, suitable for logs and pipelines.

`fixmem integrations --json` reports whether sibling commands (`fixos`, `fixswap`, `hostguard`, `wellman`) are available on PATH and documents capability boundaries: cache schema, JSONL, advisory-only hostguard integration, and no LLM/network requirement.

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
