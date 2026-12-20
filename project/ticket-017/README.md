# Shared workspace plan snapshots

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #15, integrated commit `95393ae979647605776566c67220fb379b93eb0d`.


Reduce repeated work when planning or applying cleanup for a workspace:

- take the open-file/process snapshot once and pass it to all project plans;
- share one Git index across projects in the workspace;
- keep per-project plans and receipts unchanged;
- add regression tests that verify single-snapshot behavior.
