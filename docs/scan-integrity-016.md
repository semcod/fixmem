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

## Project evidence

Audit and classification include a profile version, category, Git status,
evidence and regenerationVerified. The last field stays false until a rebuild
has actually been verified. Git ignore rules are queried only for paths already
identified through another signal. A tracked descendant protects the whole
candidate from suggestion writes, including writes with --include-review.

Discovery reads up to 512 KiB per root manifest and skips larger inputs.
Supported settings include Ruff cache-dir, mypy and pytest cache_dir,
Jest cacheDirectory and coverageDirectory, and package config.cacheDir.
Python 3.10 supports a subset of TOML with simple single-line literal settings.
Makefile analysis recognizes a single literal target followed by a tabbed
recipe and excludes explicitly phony targets. It never evaluates scripts or
expands variables. Custom output suggestions require manual review.

For example, a project with an existing .custom-engine/index directory and
the following pyproject.toml setting reports Ruff as a possible producer.

```toml
[tool.ruff]
cache-dir = ".custom-engine/index"
```

The declarationChecks array reports a count and invalid paths per pattern.
An absent optional output is allowed. A symlink, special file or wrong kind
fails semantic validation. Directory locks serialize cooperating fixmem
writers across atomic replacement. External editors can bypass these locks.

After integrating main through 95393ae, the local suite passed 98 tests,
including simultaneous merges of 24 declarations by eight workers.
