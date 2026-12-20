# Observe command behavior

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #10, integrated commit `5fb5727ee22bc7116f3b07062c70814c7542f249`.


Add `fixmem observe PATH -- COMMAND...` as a read-only observer of command effects:

- snapshot the tree before and after the command;
- record created, modified and deleted paths;
- classify newly created known cache directories/files and CACHEDIR.TAG markers as reviewable candidates;
- keep unknown new files as evidence only, never as automatic deletions;
- report incomplete snapshots when the file limit is hit.
