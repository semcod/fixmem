# Audit and safety hardening

Fix four follow-up issues found in `fixmem 0.2.0`:

- `audit --write` must not write review-required suggestions (`build`, `dist`,
  `node_modules`, `target`, `work/*`) unless explicitly requested;
- Git tracking checks must use one snapshot per project instead of spawning
  `git ls-files` for every candidate;
- `cache init --pattern` must accept a plain pattern as documented;
- `.cache` writes must be readable (0644) and reconcile reports must include
  an explicit entry diff.
