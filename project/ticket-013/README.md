# Incremental SQLite inventory index

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #12, integrated commit `8ee560a60b7d5d9bde211e1fec57def400328245`.


Add a persistent per-project metadata index:

- store tree entries in `.fixmem/index.sqlite3` keyed by root and path;
- rescan incrementally, reusing unchanged entries and updating only added, changed or removed paths;
- keep the index safe when a scan is truncated or incomplete;
- expose `fixmem index PATH --json` with clear counters.
