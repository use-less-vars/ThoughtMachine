## What was wrong

A stopped worker's OS process survived the stop. Measured on a running dev server (1034b46c):

- `pgrep -af multiprocessing.spawn` showed two live bodies, both children of the server (`ppid 285811`): pid 292185 (01:43:22) and pid 347906 (02:03:05).
- `Worker(inspect)` accounted for only 292185. 347906 was referenced by no registry instance, and its start time matches no worker spawn we made.
- The registry reported the worker `stopped`. The OS disagreed. Nothing reconciled the two.

## Why

Under `MODE_PROCESS` the supervisor `WorkerThread` is deliberately never started (`tools/workspace/worker_runtime.py:917-921` documents it), so `handle.is_alive()` is `False` for a perfectly healthy child. Every path that gated on that predicate either skipped the body or dropped the only reference to it:

- `WorkerRegistry.shutdown_workers` (predicate at `worker_registry.py:459-466`) `continue`d past exactly the process-mode workers, so `ProcessWorkerRuntime.close()` — the only SIGKILL — never ran.
- `WorkerManager.stop_all` used the same predicate.
- `kill()` dropped the reference in `finally: self._process_runtime = None` without checking whether the child died.
- `close()` nulled `_process_runtime` *before* calling `runtime.close()`.
- `detach()` sent a control frame and discarded its verdict; `unregister_worker` then popped the row and logged `stopped`.

## What changes

- `_reap_body()`: shutdown frame -> bounded grace (`TM_WORKER_STOP_GRACE_MS`, default 2 s) -> `close()`/SIGKILL -> verify death by pid -> drop the reference only then. `ProcessWorkerRuntime.close()` already sends `Shutdown`, which is the frame the child returns on, so no new frame was needed; the death check is repeated from the outside because a stop that cannot prove the child died must not report success.
- An unverified death retains the reference, logs `WORKER-STOP-UNVERIFIED` at ERROR with name/pid/generation, and makes `stop()`/`kill()` answer `False`.
- `detach()` raises `WorkerBodyNotStopped` instead of returning as if parked.
- `stop()` no longer goes through `_ensure_process_runtime`: a stop must never spawn the body it is asked to end. Pause semantics are untouched — pausing still never kills.
- `kill()`: the verified death is the verdict; a missing ack is a warning, because `kill()` answers `False` on the path where the runtime dies mid-frame, which is the outcome the call exists to produce.
- The sweeps ask the body, not the thread: `worker_body_is_alive()`, and an unanswerable probe FAILS CLOSED (`WORKER-BODY-PROBE-FAILED` at ERROR) because "I cannot see the body" is not evidence of death.
- `unregister_worker` refuses while a body is alive: no pop, no `stopped` event.

## Receipts

- `pytest tests/ -k worker -q` -> 1531 passed, 6 skipped, 7593 deselected, 1 xfailed, 14 subtests passed, 270.38s, exit 0, 0 failed / 0 errors.
- `pytest tests/test_worker_stop_kills_body.py -q` -> 4 passed, exit 0.
- `pytest tests/test_worker_control_plane_paths.py -q` -> 6 passed, exit 0.

The control-plane fake runtime now models death (`close()` sets `closed`, `alive` reads it) instead of reporting `alive=True` forever. Under verified-stop semantics an immortal fake is correctly retained, so the existing `cleared` assertion would have failed for the wrong reason. The assertion itself is unchanged.

## Not in scope (follow-ups)

- **L3** persist the child pid + boot_id at spawn and reap bodies at boot. Until this lands, a body whose reference is already lost (the 347906 case) still cannot be reaped.
- **L4** surface child pids and unknown-but-live bodies in `CheckSystem`/`inspect`, and surface the `/workers` vs `/workers/active` divergence so a definition with no instance cannot hide a live body again.
- **L5** rename `worker_thread.py` -> `worker_handle.py`, `WorkerThread` -> `WorkerHandle` (aliased). The thread-first naming is why three generations of agents re-derived "workers are threads" from correct code.
- **U1/U2/U3**: worker-side pause produces no system message and tool restriction is unreceipted; the main agent does not stop on a paused worker's report; pausing mid-generation discards the partial text.

## Verification note

Green tests are not proof that a stop kills a body. The live receipt is: restart a server on this branch, stop a worker, and confirm the body's pid is gone *and* the registry row is gone. That has not been run yet.
