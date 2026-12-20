# Portable filesystem and process adapter

Make safe cleanup work beyond Linux dir_fd support:

- add a validated portable removal fallback when `dir_fd`/`O_NOFOLLOW` is unavailable;
- keep lstat/content/run-result checks and reject symlink swaps/cross-device traversal;
- add a non-/proc open-file fallback using `lsof` when available and fail closed otherwise;
- test the portable removal with a simulated non-dir_fd platform.
