# Shared workspace plan snapshots

Reduce repeated work when planning or applying cleanup for a workspace:

- take the open-file/process snapshot once and pass it to all project plans;
- share one Git index across projects in the workspace;
- keep per-project plans and receipts unchanged;
- add regression tests that verify single-snapshot behavior.
