# fixmem 0.1.5


## AI Cost Tracking

![PyPI](https://img.shields.io/badge/pypi-costs-blue) ![Version](https://img.shields.io/badge/version-0.2.2-blue) ![Python](https://img.shields.io/badge/python-3.9+-blue) ![License](https://img.shields.io/badge/license-Apache--2.0-green)
![AI Cost](https://img.shields.io/badge/AI%20Cost-$0.10-orange) ![Human Time](https://img.shields.io/badge/Human%20Time-1.1h-blue) ![Model](https://img.shields.io/badge/Model-openrouter%2Fqwen%2Fqwen3--coder--next-lightgrey)

- 🤖 **LLM usage:** $0.0973 (7 commits)
- 👤 **Human dev:** ~$113 (1.1h @ $100/h, 30min dedup)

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
fixmem clean ~/github --dry-run              # discover all projects with .cache
fixmem clean ~/github --apply --yes          # clean all matched temporary/generated paths
fixmem scan ~/github --json                  # workspace scan
fixmem audit [PATH] --json                   # find undeclared cache/build paths
fixmem audit [PATH] --write                  # merge safe discovered entries into .cache
fixmem audit [PATH] --write --include-review # also write build/dist/node_modules-style review entries
```

`.cache` profiles include safe renewable caches (`**/__pycache__`, `**/*.pyc`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `.code2llm_cache`) and for artifacts the reproducible `cache/libguestfs` and `code2llm_output`. Broad `work/*`, `build`, `dist` and `node_modules` rules are intentionally not written by default; `fixmem audit` reports them for review and `--semantic` validation flags them.

By default `--write`/`reconcile --apply` adds only safe cache suggestions; review-required suggestions (`build`, `dist`, `node_modules`, `target`, `work/*`, etc.) require `--include-review`. Reconcile output includes an added-entry diff.

`fixmem audit` walks a project (or every project under a workspace with `--recursive`, including projects without `.cache`) and reports known regenerable paths that are missing from `.cache`; `--write` merges safe suggestions into the file. `fixmem discover PATH --recursive` lists project roots without requiring `.cache`.

When PATH has no root `.cache`, `fixmem clean`/`scan` discover descendant projects with a regular `.cache` (up to `--depth`, default 4) and process all of them together. Each project writes its own receipt under `.fixmem/receipts/`; matched directories are removed recursively with their contents, while symlinks, durable/protected/evidence entries and non-matching files are never touched.

`fixmem clean` is a dry-run by default and `--dry-run`/`--apply` are mutually exclusive. `--apply` requires `--yes`, resolves only paths matched by `.cache` entries with `temporary` or `generated` disposition, writes a receipt under `.fixmem/receipts/`, and applies hard safety blocks for Git-tracked files, nested repositories, protected paths, foreign mounts, database files, symlinks and paths open by running processes.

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
