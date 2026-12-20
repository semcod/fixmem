# FIXMEM-OPERATION-001: A fixmem operation was blocked, interrupted or unsuccessful

## Error DSL

```log-error-dsl
{"category":"RUNTIME","causes":["Approval was absent or the live plan changed","A resource limit, storage failure or command error stopped the operation","A producer failed to regenerate the reviewed contents"],"code":"FIXMEM-OPERATION-001","doNot":["Do not infer approval from events","Do not rerun an interrupted command until its effects are known","Do not edit recorded events"],"meaning":"Fixmem could not confirm completion. Effects may already exist when a command or cleanup began.","owner":"service:fixmem","relatedEventTypes":["validation_failed","error_raised"],"remediation":["Inspect the local command result and any project receipts","Resolve the reported blocker before requesting a fresh plan"],"schema":"wellmanifest.logs/error/v1","severity":"ERROR","title":"A fixmem operation was blocked, interrupted or unsuccessful","verification":["Verify the event chain with fixmem integrations --replay LOG --json","Compare completed and active paths in the local receipt before making a new plan"],"version":1}
```

## Situation

A fixmem command was blocked, stopped or could not verify its result.

## Meaning

The event identifies the request and outcome. A failed operation may have
written a checkpoint, changed files or completed part of the reviewed plan.

## Safe resolution

Read the local report. For cleanup, inspect the receipt and its progress
record. A nonempty active path has an uncertain outcome. Resolve the cause
and request a new plan before reviewing any further changes.

## Verification

Run `fixmem integrations --replay LOG --json` and compare the latest event
with the local report and receipts. Check the original files independently.

## Do not

Never derive permission from an event, rewrite a failed stream or repeat
an interrupted command automatically.

## Related events

A rejected precondition corresponds to `validation_failed`. A failure
during execution corresponds to `error_raised`.
