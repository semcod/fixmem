# Cleanup plan integrity and fail-closed checks

Harden cleanup around the P0 findings from the security audit:

- block cleanup candidates when open-file visibility is incomplete;
- revalidate directory contents immediately before removal;
- expose a stable plan identifier and require it on apply when requested;
- report partial failures and return a non-zero exit status.
