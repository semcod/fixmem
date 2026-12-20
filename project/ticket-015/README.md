# Index checkpoint, resume and time budget

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #14, integrated commit `c384e261e082ef10a3cb36ad9e48f6715a5ef140`.


Extend the SQLite inventory index:

- stream directory scans and persist pending directory stack between batches;
- support `--resume` to continue an interrupted or budget-limited scan;
- add `--max-seconds` budget and report why a scan stopped;
- preserve previous rows until a complete scan, including after resume.
