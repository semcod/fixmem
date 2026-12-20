# Stable Python API and JSONL output

Expose a stable public API and machine-readable stream output:

- export the main analysis, diagnostics, index, observe, optimize, XDG and workspace functions;
- add `API_VERSION` and `api_info()`;
- support `--jsonl` globally (before `--` separators) emitting compact one-object-per-line JSON;
- add API export and JSONL CLI tests.
