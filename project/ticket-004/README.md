# Read-only diagnostics: classify, explain, coverage, verify

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #3, integrated commit `a6a60b5ca74e788644cb9ae8b75e69cb0a02c5d0`.


Add non-destructive inspection commands from the fixmem roadmap:

- `classify PATH...` classifies files and directories using storage rules and
  known cache names without touching them;
- `explain PATH` explains declaration matches, audit candidates, safety blocks
  and size for one path;
- `cache coverage PATH` reports declared/undeclared coverage and dangerous
  rules, optionally recursively across projects;
- `cache verify PATH` runs structural plus semantic validation.
