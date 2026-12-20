# Scan budgets and benchmark

Add resource budgets and repeatable measurements for scans:

- support time and memory limits in `observe` snapshots and `index` scans;
- report the stop reason (`max-files`, `max-seconds`, `max-memory`);
- add `fixmem bench PATH --json` measuring cold/warm index scans and throughput;
- keep benchmark databases temporary and remove them after measuring.
