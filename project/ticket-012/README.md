# Dry-run space recovery optimizer

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #11, integrated commit `a5d2fd368180784930220a2cb8362d9c4306e3ff`.


Add `fixmem optimize` as a read-only planner:

- compute reclaimable cleanup candidates across project/workspace;
- accept a target free-space goal (`--target-free 30GiB`);
- estimate regeneration cost heuristically and select a subset with
  `--strategy min-regeneration-cost` or `min-removed-bytes`;
- do not delete anything; report selected paths, achieved bytes and estimated cost.
