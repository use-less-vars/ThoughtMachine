## What this fixes

#556 made a stop kill its body and verify the death. That covers every body whose reference survives the stop. It cannot cover the case that started this: host pid **347906**, a live worker body that no registry instance referenced. The `ProcessWorkerRuntime` object was the only thing that knew that pid, and the stop path had discarded it. A reference is not a record.

This adds the record, and the boot sweep that consumes it.

## What lands

- `tools/workspace/worker_bodies.py` (new): one JSON file per body, written atomically (`tempfile` + `os.replace`) on the line after `process.start()` and **before** the handshake, so a body that fails its `hello` is still findable. Fields: pid, worker, instance, generation, incarnation_id, session_id, workspace_id, workspace_dir, started_at, boot_id (as evidence), and field 22 of `/proc/<pid>/stat` (starttime), which is what makes pid reuse decidable.
- `worker_runtime.py`: the record is removed only on a **verified** death. `WORKER-STOP-UNVERIFIED` deliberately keeps it, so an unverifiable stop leaves evidence instead of erasing the only pointer to a live process.
- `server.py`: the sweep runs from `lifespan` before any worker is adopted, in a thread, fully guarded. A diagnostic sweep must never stop a server from booting.

## The three rules, each a refusal before it is an action

**Ownership is this SERVER INCARNATION** (`server_pid` + its starttime), not the machine boot id. The first draft keyed ownership on `/proc/sys/kernel/random/boot_id`. That value does not change when a server restarts, so every body leaked by the previous run would have been classified "ours" and skipped: the sweep could only ever have acted after a machine reboot, which kills everything anyway, and it would have printed a clean summary while being structurally incapable of its job.

**Scope is the workspace, structurally.** Records live under the workspace's own directory, so one workspace cannot see another's, and a record naming a different workspace is refused rather than trusted. Without this, the ownership fix alone would have made workspace A `SIGKILL` workspace B's live worker bodies: the identity check passes for a legitimate foreign body, because its pid, cmdline and starttime are all genuinely true.

**Origin is a third state, not a boolean.** "I cannot tell whose body this is" (missing or unparseable server identity) refuses and keeps the record, exactly like "I cannot identify this pid" does. A test caught the first draft conflating it with "not ours" by killing a body of unknown origin.

Identity before the signal throughout: alive + cmdline carries `multiprocessing.spawn` + starttime matches the record. A pid we cannot identify is never signalled, because it may now belong to something else entirely. Killing it would be a worse bug than the leak being fixed.

## Receipts

- `pytest tests/test_worker_body_records.py -q` -> 14 passed, exit 0.
- `pytest tests/ -k worker -q` -> 1545 passed, 6 skipped, 7593 deselected, 1 xfailed, 14 subtests passed, exit 0.

Test coverage includes the regression that matters: a record written by an EARLIER server incarnation but the same machine boot is reaped (it fails on the first draft), plus foreign-workspace refusal, unknown-origin refusal, pid-reuse refusal, and refused-records-are-kept.

## Not claimed

This has not been exercised on a live server. The live receipt is a restart with a planted orphan record: it should be reaped and say so, in one INFO line, with the pid and the worker name.

## Follow-ups

- Surface `list_body_records()` (pid, worker, origin, ours, identity_ok, alive) in `CheckSystem`, so a leaked body is visible without a shell.
- The `/workers` (definitions) vs `/workers/active` (instances) divergence: a definition with no instance can currently hide a live body.
- Rename `worker_thread.py` -> `worker_handle.py`, `WorkerThread` -> `WorkerHandle` (aliased). The thread-first naming is why three generations of agents re-derived "workers are threads" from correct code.
