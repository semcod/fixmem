# Usable optimize for a normal user

`fixmem optimize` had no counterpart to `clean --allow-unverified-open-files`.
Without root it therefore always planned zero paths, and the text output did
not say why.

- `optimize` accepts `--allow-unverified-open-files` and `--image-root`.
- The text output prints the plan warnings.
