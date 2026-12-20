# Ecosystem integrations and end-to-end workflow tests

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #19, integrated commit `c78a22b225578f0e9be22ff00126d1247b43887e`.


Add a read-only integration report and cover the complete CLI workflow:

- report availability of fixos, fixswap, hostguard and wellman;
- expose capability boundaries (cache schema, JSONL, no LLM/network requirement);
- add E2E tests from cache validation through scan, dry-run, apply, receipts,
  index, analyze, observe, XDG and JSONL output.
