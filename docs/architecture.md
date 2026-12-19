# fixmem architecture

`fixmem` has three layers:

1. `memory.py` reads `/proc/meminfo`, `/proc/pressure/memory`, swappiness and
   per-process `VmSwap`; it computes the same reserve/hysteresis preference as
   `semcod/fixswap` but never writes kernel settings.
2. `storage.py`, `storage_rules.py` and `state_retention.py` measure paths,
   classify large files, discover date-partitioned stores and produce safe
   cleanup plans. The latter two are extracted from `semcod/fixos`.
3. `cachefile.py` reads and writes the root `.cache` file defined by
   `wellmanifest/cache`; `cli.py` exposes read-only status/scan commands,
   `.cache` management and an explicit, receipted cleanup command.

`fixmem` is intentionally dependency-free so it can inspect a host before
installing anything. `.cache` is declarative; `clean` only plans by default.
