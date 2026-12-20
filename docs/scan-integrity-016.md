# Scan integrity validation

Ticket 016 builds on c384e26. The regression suite covers interrupted and
unreadable scans, reset and resume, unsafe index paths, special files, links,
file age, visibility, declaration coverage, nesting and tag signatures.

A local Linux smoke test created 50,000 names for one empty inode in a single
directory. Two calls to build_index in one Python process took 0.626 s and
0.655 s. The second reused all 50,000 entries. Process peak RSS was 24,888 KiB
after each call. This sample covers wide directory traversal. It does not
establish a memory bound, cold-cache throughput or million-file performance.

Schema v3 keeps pending directories in SQLite. An older JSON checkpoint
requires a fresh scan. Budgets are checked between directories. The scanner
retries a failed directory on resume and leaves previous rows in place until
the generation completes. Concurrent filesystem replacement after index path
validation remains outside the guarantees of the SQLite path checks.
