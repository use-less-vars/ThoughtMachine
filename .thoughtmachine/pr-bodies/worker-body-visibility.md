## What this adds

The operator found a leaked worker body only because he ran `pgrep` in a shell. Nothing inside the machine could see it: the registry had no reference to it and `CheckSystem` had no process surface. L3 gave us durable body records; this exposes them.

`CheckSystem(query="worker_bodies")` now returns, read LIVE at query time, this workspace's body records - pid, worker, instance, generation, started_at, alive, ours, origin, identity_ok, reason, path - plus the two derived fields that would have made the leak visible:

- `definitions_without_instance`: worker definitions with no live instance.
- `bodies_without_instance`: bodies that are alive, still identifiable, and referenced by no live instance. This is the leak detector.

## Isolation, deliberately

Records live in a per-workspace directory, and the query keeps the other half of the rule: a record whose `workspace_id` is not ours is COUNTED and never described - no pid, no worker, no path - exactly as the reaper refuses to signal it. With no resolvable workspace id the query refuses with a reason instead of listing everything. An unreadable record is reported, never swallowed, because a record nobody can read is still evidence that a body was spawned.

## Refusals over guesses

- The query is a live read, never a cached first answer. This codebase already documents that trap for `version` / `my_config` / `runtime_commit`.
- `registry_available: false` plus `bodies_without_instance: None` when the liveness predicate cannot be evaluated. `[]` would read as "nothing missing", which is a claim about the machine rather than an absence of data.
- `bodies_without_instance` requires `alive` AND `identity_ok`: records are only dropped on a verified death, so a cleanly stopped worker's record lingers with a dead pid, and a live pid whose cmdline/starttime no longer match belongs to someone else now. Neither is a leak and neither is named as one.
- Matching is by worker NAME against live registry rows, and the payload says so: registry keys carry `session_id`, not `workspace_id`, and the match deliberately errs towards FINDING an instance, because a false negative would hide the leak this field exists to reveal.

## Receipts

- `tests/test_check_system_worker_bodies.py` -> 10 passed, exit 0.
- `pytest tests/ -k "worker or check_system" -q` -> 1601 passed, 6 skipped, 7546 deselected, 1 xfailed, 14 subtests passed, exit 0.

## Not claimed

Not exercised against a live server, and it cannot detect a body whose record was never written (an unwritable record directory is a WARNING at spawn, not a failed spawn). The live receipt is a restart with a planted orphan record: `CheckSystem(query="worker_bodies")` should list it under `bodies_without_instance` and the boot sweep should reap it in one INFO line.
