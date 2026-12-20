# Cleanup plan integrity and fail-closed checks

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #4, integrated commit `cb25fc290459d28e4d12cc2a1af41cac1cab458b`.


Harden cleanup around the P0 findings from the security audit:

- block cleanup candidates when open-file visibility is incomplete;
- revalidate directory contents immediately before removal;
- expose a stable plan identifier and require it on apply when requested;
- report partial failures and return a non-zero exit status.
