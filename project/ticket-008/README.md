# Discovery: CACHEDIR.TAG, nested projects and project markers

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #6, integrated commit `2e6b415771b29044b83328f9b0a3475edd4d54cf`.


Extend read-only discovery and classification:

- recognize standard `CACHEDIR.TAG` declarations during audit and classification;
- allow nested/monorepo project discovery with `--include-nested`;
- let CLI commands recognize projects without `.cache` from repository markers;
- keep discovery and classification read-only and add regression tests.
