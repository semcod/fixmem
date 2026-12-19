# fixmem 0.1.0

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
```

`.cache` profiles include renewable caches (`__pycache__`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `.code2llm_cache`, `build`, `dist`, `*.egg-info`) and for artifacts the reproducible `cache/libguestfs` and `code2llm_output`.

`fixmem clean` is a dry-run by default. `--apply` requires `--yes`, resolves only
paths matched by `.cache` entries with `temporary` or `generated` disposition,
writes a receipt under `.fixmem/receipts/`, and never follows symlinks.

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
