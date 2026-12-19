# XDG cache, state and data support

Add read-only XDG awareness:

- resolve `XDG_CACHE_HOME`, `XDG_STATE_HOME`, `XDG_DATA_HOME` and `XDG_CONFIG_HOME` with defaults;
- classify XDG cache entries as reviewable generated data and state/data/config as durable/protected;
- expose `fixmem xdg --json` for read-only inspection;
- block cleanup of durable XDG state/data/config paths and test environment overrides.
