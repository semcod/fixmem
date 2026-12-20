# Descriptor-based cleanup removal

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #8, integrated commit `f1dc8e9e2b2b4d1f4ef99e6f840abf363329b3e2`.


Reduce the validation-to-deletion race in cleanup:

- walk parent components with `O_NOFOLLOW` and directory file descriptors;
- delete files and directories relative to an open parent descriptor;
- reject symlink swaps, inode changes and cross-device traversal;
- keep receipts and lock handling intact and add regression tests.
