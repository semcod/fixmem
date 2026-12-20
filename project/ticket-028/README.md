# Ticket 028: Fix native macOS and Windows 3.10 acceptance test portability

- **ID**: ticket-028
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-20

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION — PR #29 (`native-acceptance.yml` run
`50669951246`) caught three cross-platform portability bugs in the acceptance
tests before `0.3.0` publication:

1. `tests/test_budgets.py` and `tests/test_observe.py` stripped `os.environ`
   down to `PYTHONPATH`, removing `SYSTEMROOT`/`WINDIR` and causing Python 3.10
   on Windows to abort in `_Py_HashRandomization_Init`.
2. `tests/test_portable_adapter.py::test_missing_or_restricted_proc_listing_is_incomplete`
   patched only `safety.PROC_PATH`, so on macOS (`darwin`) `open_paths()`
   dispatched to real `lsof` instead of the mocked `/proc` path.
3. `tests/test_cache_contract.py` passed unresolved `Path(folder)` from
   `tempfile.TemporaryDirectory()` on macOS (`/var -> /private/var`), triggering
   symlink-ancestor rejection in `cachefile.validate_path()`.

## Acceptance criteria

- [x] AC-01: Subprocess test environments in `tests/test_budgets.py` and
      `tests/test_observe.py` retain host runtime variables (excluding
      `FIXMEM_*`) for Windows Python 3.10 initialization.
- [x] AC-02: `test_missing_or_restricted_proc_listing_is_incomplete` mocks
      `safety.sys.platform` to `"linux"` when exercising the mocked `/proc`
      path, and `tests/test_cache_contract.py` resolves temporary fixture roots.
- [ ] AC-03: All Linux, macOS (3.10/3.13), Windows (3.10/3.13), contract,
      governance, and OneDev checks pass on PR #30 before `0.3.0` publication.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
