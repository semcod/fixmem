# Guards for destructive cleanup

- **Status**: DONE

Historical integration recorded during native adoption. Historical tracked carrier introduced by integrated commit `62d13a68dcdbf3ecd452f9ea80693eeb410428d7`.


`fixmem 0.2.1` could still remove data in `paxlet-com/artifacts`. Requested by
the owner on 2026-12-19 after a dry-run review. Each item has a regression test.

- A qcow2 base used by an image outside the matched path must stay.
- `cleanup: manual` needs `--include-manual`; `--apply --yes` alone skips it.
- `temporary` with `after-success` needs a recorded successful result.
- A database anywhere inside a matched directory blocks its removal.
- A symlink must never lead to removal of its target.
- Git protection uses the repository that encloses each path, also for folders
  that group repositories and for projects in a repository subfolder.
- Discovery descends into folders that only group repositories.
- The receipt exists before the first removal.
