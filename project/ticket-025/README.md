# Ticket 025: Support published alternate cache declaration location

- **ID**: ticket-025
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-20

## Goal and scope

Implement FM-213 from the operator-provided 617e311 audit and the published wellmanifest/cache 0.2.0 location contract. Explicit cache initialization may create `.cache.json` alongside a real `.cache` directory. Preserve both declaration names, report conflicts, and bind reviewed operations to the actual declaration location.

## Acceptance criteria

- [x] AC-01: Operator requested FM-213 and authorized publication of the alternate declaration contract.
- [ ] AC-02: Alternate location works across discovery, validation, updates and cleanup planning; ambiguous locations and aliases fail closed; regression suite passes.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 52/100 |
| Complexity | M |
| Estimated effort | 51 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
