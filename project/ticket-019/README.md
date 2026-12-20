# Static write-operation analysis

- **Status**: DONE

Historical integration recorded during native adoption. GitHub PR #17, integrated commit `9fe8850003df28a74cda2b7cd44da22bef557c68`.


Add read-only source evidence for cache discovery:

- parse Python AST for write/mkdir/remove calls referencing known cache names;
- scan common JS/TS/shell source lines for write operations referencing cache names;
- report file/line evidence, suggested entries and review requirements;
- never modify source files or project data.
