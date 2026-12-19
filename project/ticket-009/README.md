# Descriptor-based cleanup removal

Reduce the validation-to-deletion race in cleanup:

- walk parent components with `O_NOFOLLOW` and directory file descriptors;
- delete files and directories relative to an open parent descriptor;
- reject symlink swaps, inode changes and cross-device traversal;
- keep receipts and lock handling intact and add regression tests.
