# Observe command behavior

Add `fixmem observe PATH -- COMMAND...` as a read-only observer of command effects:

- snapshot the tree before and after the command;
- record created, modified and deleted paths;
- classify newly created known cache directories/files and CACHEDIR.TAG markers as reviewable candidates;
- keep unknown new files as evidence only, never as automatic deletions;
- report incomplete snapshots when the file limit is hit.
