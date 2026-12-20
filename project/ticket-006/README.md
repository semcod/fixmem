# Receipt resilience and cleanup locking

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #5, integrated commit `27e818285505b80390d164828dabf4bd3524ae03`.


Harden cleanup execution around receipt failure and concurrent runs:

- fail closed when the initial receipt cannot be written, with an explicit
  `--allow-unreceipted` emergency mode and optional `FIXMEM_EMERGENCY_DIR`
  fallback journal;
- record whether the receipt was persisted;
- serialize cleanup per project with `.fixmem/cleanup.lock`;
- document and test both behaviors.
