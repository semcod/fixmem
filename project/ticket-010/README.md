# XDG cache, state and data support

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #9, integrated commit `72f689724642970e0d03bcadb3f3c3bf2ffb1e5c`.


Add read-only XDG awareness:

- resolve `XDG_CACHE_HOME`, `XDG_STATE_HOME`, `XDG_DATA_HOME` and `XDG_CONFIG_HOME` with defaults;
- classify XDG cache entries as reviewable generated data and state/data/config as durable/protected;
- expose `fixmem xdg --json` for read-only inspection;
- block cleanup of durable XDG state/data/config paths and test environment overrides.
