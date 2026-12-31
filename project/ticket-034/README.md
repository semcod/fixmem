# Ticket 034: Prepare fixmem 0.3.1

- **ID**: ticket-034
- **Owner**: antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-31

## Goal and scope

Bump `fixmem` from `0.3.0` to `0.3.1` (`VERSION`, `pyproject.toml`, `uv.lock`)
to prepare a release containing `#31`–`#34` and `#39` (`ticket-033`, zRAM vs
non-zRAM swap and CPU PSI). Does not publish to PyPI or push tags.

## Acceptance criteria

- [x] AC-01: `VERSION`, `pyproject.toml`, and `fixmem` in `uv.lock` match `0.3.1`; `./project/governance-check.sh` and tests pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
