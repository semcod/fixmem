# Static write-operation analysis

Add read-only source evidence for cache discovery:

- parse Python AST for write/mkdir/remove calls referencing known cache names;
- scan common JS/TS/shell source lines for write operations referencing cache names;
- report file/line evidence, suggested entries and review requirements;
- never modify source files or project data.
