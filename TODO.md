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
- [ ] Protect persistent Compose volumes and identify temporary mounts.
- [x] Version technology profiles and record evidence for cache, dependency,
      generated, artifact and evidence classifications.
- [x] Report actual matches and type mismatches per declaration. Guard concurrent
      fixmem edits of the declaration against lost updates.

### Shared inventory

- [ ] Store allocated blocks, ctime, link counts and mount IDs. Deduplicate
      hard links across projects and benchmark one million files.
- [ ] Share indexed metadata across audit, discovery, coverage, classification
      and optimization, with invalidation and a shared process snapshot.
- [ ] Limit work inside very large directories. Measure and enforce RAM, CPU
      and I/O budgets and support incremental traversal and resumable audit.

### Provenance and regeneration

- [ ] Identify producers using filesystem events and static analysis of writes.
- [ ] Verify reconstruction in isolation and measure cost (FM-012), including
      downloads, network availability and missing dependencies.
- [ ] Bind execution to exactly the approved optimizer selection.
- [ ] Evaluate optional LiteLLM interpretation for ambiguous evidence only.

### Integration

- [ ] Align events with wellmanifest/logs, apply hostguard budgets and
      integrate Planfile/Koru with the adapters and reporting tasks above.
- [ ] Verify end-to-end workflows and published package contents before release.
