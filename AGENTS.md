# AGENTS.md

Runtime owner: `semcod/fixmem`. This package owns RAM/storage inspection and
project `.cache` lifecycle management. It consumes `semcod/fixswap` memory
policy semantics and contains storage rules/retention extraction from
`semcod/fixos`.

Never delete data without an explicit operator-authorized apply operation.
Default all commands to read-only or dry-run and preserve receipts.
