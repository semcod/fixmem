# CI, outside disk images and a lock that survives a full disk

- **Status**: DONE

Historical integration recorded during native adoption. Historical tracked carrier introduced by integrated commit `8ba3333f751c7e8ec5323ae772bf5ce35b51761d`.


Follow-up to ticket-003 and ticket-006, requested by the owner on 2026-12-19.

- Tests run on every pull request and push to main.
- `clean --image-root PATH` also looks for overlays in another folder.
- The cleanup lock no longer writes a file. On a full disk the file lock failed
  with ENOSPC and stayed behind, so every later run reported `locked`.
- Tool caches do not trigger the disk image scan or its warnings.
