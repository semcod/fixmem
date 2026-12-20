# TODO

- [ ] Add optional read-only adapter calls to installed `fixswap` and `fixos`
      versions when available.
- [ ] Add periodic host pressure reports outside the default path.
- [ ] Publish the package and adopt `wellmanifest/cache` with a pinned revision.

## 0.2.7+ follow-up from the December audit

Ticket 016 covers FM-001 through FM-010 and streams index entries for FM-011.
The release sequence below is proposed. Keep cleanup opt-in and retain receipts.

### Discovery and evidence

- [x] Combine tracked, ignored and untracked Git status with Makefile targets,
      selected pyproject.toml and package.json settings. Ignored
      paths alone never prove that data can be regenerated.
- [x] Protect host bind paths from project Compose files and report tmpfs mounts.
- [x] Version technology profiles and record evidence for cache, dependency,
      generated, artifact and evidence classifications.
- [x] Report actual matches and type mismatches per declaration. Guard concurrent
      fixmem edits of the declaration against lost updates.

### Shared inventory

- [x] Store allocated blocks, ctime, link counts and mount IDs. Deduplicate
      hard links across projects and benchmark one million files.
- [x] Share indexed size measurements across Python audit, coverage,
      classification and optimizer reports with an explicit inventory.
- [x] Reuse indexed directory listings and sizes during incremental audit.
- [x] Resume a wide directory within file, elapsed time and sampled RSS budgets.
- [ ] Detect deep in-place changes without a new full inventory traversal.
- [x] Apply cooperative CPU and I/O budgets to indexing and incremental reports.

### Provenance and regeneration

- [ ] Identify producers using filesystem events and static analysis of writes.
- [x] FM-012 uses measured command times from explicit, content-matched
      single-path reproduction reports with a labelled heuristic fallback.
- [ ] Add OS-level isolation for untrusted builds and account for downloads,
      network availability, missing dependencies and toolchain changes.
- [ ] Bind execution to exactly the approved optimizer selection.
- [ ] Evaluate optional LiteLLM interpretation for ambiguous evidence only.

### Integration

- [ ] Align events with wellmanifest/logs, apply hostguard budgets and
      integrate Planfile/Koru with the adapters and reporting tasks above.
- [ ] Verify end-to-end workflows and published package contents before release.
