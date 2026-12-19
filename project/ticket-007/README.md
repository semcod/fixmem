# CI, outside disk images and a lock that survives a full disk

Follow-up to ticket-003 and ticket-006, requested by the owner on 2026-12-19.

- Tests run on every pull request and push to main.
- `clean --image-root PATH` also looks for overlays in another folder.
- The cleanup lock no longer writes a file. On a full disk the file lock failed
  with ENOSPC and stayed behind, so every later run reported `locked`.
- Tool caches do not trigger the disk image scan or its warnings.
