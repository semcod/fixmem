# Ticket 027: Release fixmem 0.3.0 with published cache 0.2.0 pin and native CI

- **ID**: ticket-027
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-20

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION — operator authorized continuation of the
atomic `fixmem 0.3.0` release sequence (`FM-111`, `FM-306`, `FM-403`, `FM-406`,
`FM-407`; central plans `PLF-38114`, `PLF-38115`) against the integration scope
admitted in `ticket-026` (`0436b1a13a8f800d5533db40bee496f811c9d33c`):

1. Bump `VERSION`, `pyproject.toml`, `uv.lock`, `README.md`, and `CHANGELOG.md`
   to `0.3.0`.
2. Pin `.wellmanifest/adoption.json` and `src/fixmem/contracts/cache-sources.json`
   to published `wellmanifest/cache` `0.2.0` (`7336398ba2c4ced7a28a4a21c48db1c51fc09aa6`)
   and `wellman` `0.27.0` (`e4f12817e56c8b904e7c31c564d69c59442feaa3`), and
   align `src/fixmem/cachefile.py` + `tests/test_cache_contract.py`.
3. Add native macOS/Windows acceptance & contract CI workflows
   (`.github/workflows/native-acceptance.yml`, `.github/workflows/inventory-benchmark.yml`)
   and regenerate `.governance/required-checks.json`.

## Acceptance criteria

- [x] AC-01: Release metadata, changelog, and published `cache 0.2.0` / `wellman 0.27.0` source pins prepared atomically within `ticket-026` integration scope.
- [x] AC-02: Native CI workflows and regenerated `.governance/required-checks.json` pass local contract, distribution, governance, and Wellman checks.
- [ ] AC-03: Independent protected CI (`test`, `native`, `contract`, `governance`, `onedev/local-verify`) and `ifuri-validator-agent` approve and merge before PyPI/GitHub publication.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
