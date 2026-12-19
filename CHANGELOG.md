# Changelog

## [Unreleased]

### Added
- `clean --image-root PATH` also looks for disk images outside the project
- Tests run on pull requests and pushes to main
- `CACHEDIR.TAG` cache declarations are discovered, classified and require review before `.cache` writes
- `discover --include-nested` and `audit --include-nested` support monorepo/nested project discovery
- CLI project-root detection recognizes repository manifests without requiring `.cache`

### Fixed
- The cleanup lock is held on the project folder: the 0.2.4 lock file could not be written on a full disk and then blocked every later run
- Tool caches no longer trigger the disk image scan and its warnings
- Commands treat a folder that has a manifest but only groups repositories as a workspace

## [0.2.4] - 2026-12-19

### Fixed
- Cleanup fails closed when the initial receipt cannot be written; `--allow-unreceipted` is an explicit emergency mode and `FIXMEM_EMERGENCY_DIR` provides a fallback journal
- Concurrent cleanup applies are blocked by `.fixmem/cleanup.lock`
- Cleanup fails closed when open files of other users' processes cannot be verified; `--allow-unverified-open-files` is an explicit acknowledgment
- Cleanup revalidates path type, content and run result immediately before removal
- Partial removal failures are reported with `status: completed-with-errors` and a non-zero exit code

### Changed
- Cleanup plans include a deterministic `planId`; `--expect-plan PLAN_ID` rejects a changed plan before removal

### Docs
- Update README.md

## [0.2.3] - 2026-12-19

### Fixed
- `clean` keeps qcow2 bases used by other images, folders holding databases, and runs that failed or have no recorded result
- `clean` no longer follows a symlink and removes its target
- Git protection uses the repository enclosing each path
- Discovery descends into folders that only group repositories
- The receipt is written before the first removal

### Changed
- `clean --apply` skips `cleanup: manual` entries unless `--include-manual` is given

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
