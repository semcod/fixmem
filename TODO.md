# TODO

- [x] Add optional read-only adapter calls to installed `fixswap` and `fixos`
      versions when available.
- [x] Add periodic host pressure reports outside the default path.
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
      generated, artifact and evidence classifications. Load explicit
      review-only profile files for unfamiliar paths.
- [x] Report actual matches and type mismatches per declaration. Guard concurrent
      fixmem edits of the declaration against lost updates.

### Shared inventory

- [x] Store allocated blocks, ctime, link counts and mount IDs. Deduplicate
      hard links across projects and benchmark one million files.
- [x] Share indexed size measurements across Python audit, coverage,
      classification and optimizer reports with an explicit inventory.
- [x] Reuse indexed directory listings and sizes during incremental audit.
- [x] Support explicit, read-only reuse of a completed index report across
      discovery, diagnostics, analysis, measurement and optimization.
- [x] Resume a wide directory within file, elapsed time and sampled RSS budgets.
- [x] Detect local in-place writes during a continuous Linux inventory watch.
- [x] Apply cooperative CPU and I/O budgets to indexing and incremental reports.

### Provenance and regeneration

- [x] Correlate likely producers from static writes, observed changes and verified rebuilds.
- [x] Attribute observed Linux writes to the traced command and its children,
      including writes to transient files. Report the scope and trace loss.
- [x] FM-012 uses measured command times from explicit, content-matched
      single-path reproduction reports with a labelled heuristic fallback.
- [x] Explain differences for every output and revalidate multi-output
      builds as a group when evidence is reused.
- [x] Support verified offline selections. Protect measured inputs and
      invalidate reviewed plans when inputs, tools or output contents change.
- [ ] Independently assess isolation for untrusted builds and account for
      network-dependent recovery, download costs and transitive dependencies.
- [x] Bind execution to exactly the approved optimizer selection under
      project locks. Recheck all selected entries before the first removal.
- [ ] Evaluate optional LiteLLM interpretation for ambiguous evidence only.

### Integration

- [x] Validate local operation events against wellmanifest/logs and replay
      them as Planfile and Koru records. Respect the hostguard sample interval.
- [ ] Check the actual receiving services and deployed hostguard policies
      in PLF-001 and PLF-004 before activating external delivery.
- [x] Check local wheel and source contents and the offline Linux CLI workflow
      using `tests/verify_distribution.py` in isolated installations.
- [x] Verify both archives against an independently supplied SHA-256 map before
      installation. Reject unexpected metadata, paths and entry points.
- [ ] Check the actual published artifacts against the approved release hashes.

### Follow-up audit of 617e311

- [x] FM-101/103 compare all original and regenerated targets through pinned
      directories and reject linked ancestors.
- [x] FM-102/305 isolate trusted commands with Bubblewrap, cap copies and
      output buffers and enforce a command deadline.
- [x] Verify optional cgroup v2 limits for a trusted worker, concurrent
      children and a timeout with a detached child on Linux.
- [ ] Independently evaluate isolation before considering untrusted commands.
      Review portable cleanup on each supported platform.
- [x] FM-206 report unknown literal write destinations as evidence. Resolve
      simple Python assignments and Path expressions.
- [x] Resolve simple dynamic paths and conditional environment defaults.
      Correlate sources with discovery, observe and repro.
- [x] Follow bounded Python control flow, working directories and standard
      library aliases. Keep conditional source findings review-only.
- [x] Bind simple local Python path settings to the script and recheck
      every contributing source when using the evidence.
- [ ] Resolve chained project settings and nonliteral build configuration.
- [x] Detect conflicting or redundant declarations and a .cache directory
      occupying the declaration path.
- [x] FM-104–107 persist directory errors, stage generations and lock the database.
- [x] FM-301 repeat the million-entry benchmark after generation changes.
- [x] Publish by generation pointer and reconcile bounded inotify batches.
- [x] Check mount-specific planning and deduplicate matching paths and
      shared inodes in project and workspace summaries.
- [x] FM-401 negotiate versions with trusted sibling tools. The installed
      fixswap 0.9.83 wheel passed the local read-only contract checks.

### Remaining acceptance checks

See the [per-ID report](docs/analysis/acceptance-617e311.md) for all 41 cases.

- [ ] FM-111, FM-306 and FM-407 need native macOS and Windows hosts for
      applicable cleanup, benchmark and E2E checks in PLF-003.
- [ ] FM-213 needs an agreed alternative declaration location from
      wellmanifest/cache for projects with a real `.cache` directory.
- [ ] FM-403 and FM-406 need an upstream revision, the approved version,
      CI artifacts and release verification in PLF-005.
