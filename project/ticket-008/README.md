# Discovery: CACHEDIR.TAG, nested projects and project markers

Extend read-only discovery and classification:

- recognize standard `CACHEDIR.TAG` declarations during audit and classification;
- allow nested/monorepo project discovery with `--include-nested`;
- let CLI commands recognize projects without `.cache` from repository markers;
- keep discovery and classification read-only and add regression tests.
