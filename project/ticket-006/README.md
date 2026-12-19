# Receipt resilience and cleanup locking

Harden cleanup execution around receipt failure and concurrent runs:

- fail closed when the initial receipt cannot be written, with an explicit
  `--allow-unreceipted` emergency mode and optional `FIXMEM_EMERGENCY_DIR`
  fallback journal;
- record whether the receipt was persisted;
- serialize cleanup per project with `.fixmem/cleanup.lock`;
- document and test both behaviors.
