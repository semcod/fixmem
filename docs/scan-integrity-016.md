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

## Compose safeguards

The standard compose and docker-compose YAML files and their override files
at the project root are inspected using PyYAML. A host bind protects its
source, descendants and enclosing directories, including during planning.
Named volumes and tmpfs mounts are counted separately. Unresolved bind
variables, aliases, includes, extensions via extends, unreadable files or
documents above 512 KiB block cleanup planning for that project. This is
static inspection. It cannot see arbitrary files supplied with docker compose
-f, live mounts or overrides outside the inspected project.

## Shared measurements

Schema v4 stores blocks in 512-byte units, ctime in nanoseconds, link count
and a mount ID from Linux mountinfo when available. Upgrading starts a new
scan instead of resuming a partial older generation. Inventory rows are
preserved until the new scan completes.

Use a completed scan explicitly when computing several reports.

```python
from pathlib import Path
from fixmem import audit_workspace, build_inventory_index, open_inventory

root = Path.cwd()
scan = build_inventory_index(root)
if scan["complete"]:
    with open_inventory(scan) as inventory:
        usage = inventory.unique_usage()
        report = audit_workspace(root, recursive=True, inventory=inventory)
```

The same inventory argument works with audit_project, classify_path,
cache_coverage and optimize_plan. The reader rejects incomplete or superseded
generations. It checks the measured path's inode, device and ctime before reuse.
A change deep inside a directory may leave that directory's ctime unchanged.
Refresh the index after writes. Discovery and safety checks still run live.
Apply builds its own plan. unique_usage groups regular files by device and
inode across the indexed tree. It measures disk usage, not reclaimable space.

### Million-file run

On Linux, two consecutive scans used 1,000 directories containing 1,000
distinct empty regular files each. The process ran at reduced priority with
max_files=1100000 and max_memory_mb=64. Both scans completed.

| Scan | Seconds | Reused entries | Peak process RSS (KiB) |
| --- | ---: | ---: | ---: |
| Initial | 14.935 | 0 | 24,776 |
| Repeat | 14.574 | 1,001,000 | 24,928 |

The data was freshly created and the OS cache was not flushed. The second
pass still traversed every directory. This measures the v4 scanner before
the later API integration. It does not establish a hard memory bound.
After integration through b9a576c, 117 tests passed on Python 3.12. The local wheel passed ZIP integrity, module inclusion and dependency metadata checks.
