# Index checkpoint, resume and time budget

Extend the SQLite inventory index:

- stream directory scans and persist pending directory stack between batches;
- support `--resume` to continue an interrupted or budget-limited scan;
- add `--max-seconds` budget and report why a scan stopped;
- preserve previous rows until a complete scan, including after resume.
