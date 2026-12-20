# Usable optimize for a normal user

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #13, integrated commit `837b82a7804239117b7149bd28e2197fc4aaac3c`.


`fixmem optimize` had no counterpart to `clean --allow-unverified-open-files`.
Without root it therefore always planned zero paths, and the text output did
not say why.

- `optimize` accepts `--allow-unverified-open-files` and `--image-root`.
- The text output prints the plan warnings.
