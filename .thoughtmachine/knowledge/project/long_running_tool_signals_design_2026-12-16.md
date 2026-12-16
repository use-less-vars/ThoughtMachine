---
tier: 2
title: Long-running tool signals - pause, stop and completion notification
owner: infra
last_verified: 2026-12-16
verified_against: [tools/cancellation.py, tools/sleep_tool.py, tools/host_bash_tool.py, thoughtmachine/host_port.py, infra/container_manager.py, tools/container_control.py, tools/docker_code_runner.py, tools/visual_tool.py, tools/workspace/worker_thread.py, tools/workspace/job_registry.py, tools/workspace/worker_runtime_process.py]
expires_when: when host_run_async is implemented, or when every long tool declares a signal class
---

[MEASURED] Every line number below was read on branch docs/long-running-tool-signals (off dev 6ca10860). This page carries NO contract id: no entry in `docs/CONTRACTS.md` names pause/stop delivery for long-running tools.

## 1. The problem: Pause only lands where the tool polls for it

[MEASURED] Pause is ONE shared `threading.Event` the controller owns and binds onto the executing tool thread: `tools/cancellation.py:65` (`bind_pause_event`), read back through `pause_requested()` at `tools/cancellation.py:82-85`. Polarity is normal cancel polarity - cleared = running, set = pause requested (`tools/cancellation.py:68-70`) - and it is a shared reference rather than a thread-local token precisely because the pause is raised on the controller's thread while the tool is blocked on a different one (`tools/cancellation.py:8-13`).

[MEASURED] Three wait sites poll it, each a hand-rolled slice loop: containers (`infra/container_manager.py:2745-2759` imports `pause_requested` and sets `_WAIT_SLICE_SECONDS = 0.5`; `:2987-3009`, inside `ContainerManager.exec` at `:2639`, joins in slices and returns `_interrupt("paused", ...)` at `:2997-3009`); `Sleep` (`tools/sleep_tool.py:182-196`, returning `reason == "paused"`); and the worker join/query wait (`tools/workspace/worker_thread.py:3204-3221`, `_join_cancel_check` at `:11638`). The container tool boundary rebuilds the same predicate (`tools/container_control.py:1110-1122`).

[MEASURED] `host_bash` polls nothing. It calls the synchronous port - `tools/host_bash_tool.py:317-330` -> `thoughtmachine/host_port.py:639` `host_run` - and the wait is one uninterruptible `proc.communicate(timeout=timeout)` at `host_port.py:887-905`, whose only escape is SIGTERM then SIGKILL after `_KILL_GRACE_SECONDS = 5.0` (`:154`), reporting `exit_code = TIMEOUT_EXIT_CODE = -9` (`:157`). The timeout comes from `HOST_BASH_TIMEOUT`, default 120 s (`tools/host_bash_tool.py:57`, read at `:313`).

[MEASURED] So a Pause during `host_bash` is recorded by the controller and observed by nobody: it lands only when the command ends or the timeout expires - the next boundary, up to 120 s by default. The same gap applies to any long opaque call, and the async port that would let a tool wait in slices does not exist yet: `host_run_async` (`thoughtmachine/host_port.py:936-963`) raises `NotImplementedError`, and `HostRunHandle` (`:188-215`) declares `poll()` (`:196`), `wait(timeout=None)` (`:203`) and `kill()` (`:210`), all of which raise. The handle has no `stdin`/`stdout`/`stderr` surface.

## 2. Three classes, and the measured tools in each

[PLAN] **Short synchronous** - no poll needed, because the call is bounded by the caller's own deadline: `read_file`, `glob`, file search, `directory_tree`, `field_viewer`, `file_summary`, `datetime`, `thought`, `apply_edits`, `working_document`. `sleep` is already pollable and cheap either way.

[PLAN] **Long pollable** - blocks for seconds to minutes and MUST accept pause/stop, and is in this class only if it DECLARES so (section 3): containers via `DockerCodeRunner` (`tools/docker_code_runner.py:141-144` timeout default 30, `:453-459` `manager.exec`) and `visual` (`tools/visual_tool.py:72`, `:488-493`, `:517-522`); `sleep`; and any future `host_bash` command the tool itself judges long.

[PLAN] **Long opaque** - the blocking happens inside something with no poll hook, so it must expose detach/attach, or run as a JOB with an id, and never be waited on inline: `host_bash` today (`tools/host_bash_tool.py:321`), the MCP stdio connect/call paths, the `git_write` push/clone paths, and any solver-style subprocess added later. `host_bash` is the only member of this class measured with a blocking tail today.

## 3. The minimal contract per class

[PLAN] A pollable tool DECLARES exactly three things and nothing else: `signal_class = "pollable"`, a slice length (`poll_slice_seconds`, 0.5 matching `infra/container_manager.py:2746`) and whether an interrupt KILLS the in-flight work (`interrupt_kills = True`, matching `container_manager.py:2997-3009`). The runtime provides ONE event to poll - `bind_pause_event` (`tools/cancellation.py:65`) - plus the existing turn token, both reached through `pause_requested()` / `is_interrupted()`. A tool that declares `pollable` and never reads the event becomes a findable defect instead of a silent 120 s stall.

[PLAN] An opaque tool DECLARES `signal_class = "opaque"` and must offer detach/attach: a JOB ID plus a state query. For `host_bash` the minimal move is either to give the synchronous wait a pause/stop event to poll, or to move long commands onto `host_run_async`'s `HostRunHandle` (`thoughtmachine/host_port.py:188-215`), which already names `poll`/`wait(timeout)`/`kill` - so the PORT owns the slice loop and the kill receipt, not each tool.

[PLAN] One cancel path, shared. Stop is the existing turn token (`tools/cancellation.interrupt`); pause is the shared event; a tool must not invent a third. Killing is the reaction to Stop, never to Pause (pause is a cooperative wind-down, `infra/container_manager.py:2998-3000`), except in the tools that declare `interrupt_kills`.

## 4. Completion notification: a job id and a waiter wake

[MEASURED] The model already exists for workers and should be reused, not reinvented. `submit_query` returns a job id (`tools/workspace/worker_thread.py:11273`) which is the `query_id`; `WorkerJobRegistry` (`tools/workspace/job_registry.py:60-66`) holds one record per job id and is event-fed (`:104-135`: `worker_running`, `worker_partial_result`, `worker_timeout`, `worker_error`, `worker_completed`), with terminal transitions recorded via `_apply_terminal_event` (`:194`). `_action_job_status` (`worker_thread.py:11382`) reads it non-blocking; `_action_join` (`worker_thread.py:11450`) is the shared handler for BOTH `join` and `wait_for_job`, waking on a terminal record, on `partial`, or on the caller's own pause/cancel (`:3204-3221`), polling in 0.25 s slices (`:11636`).

[PLAN] A resource that finishes on its own (a container job, an async host run) publishes the same two facts: a job id the caller holds, and one terminal event in the same registry shape. The waiter is woken BY that event rather than asked to sleep-poll, and a pause while waiting is proxied to the ONE job being waited on - the scope rule already written at `tools/workspace/worker_thread.py:1401-1409` (`_pause_join_target`). A cross-process job already has the waiter half: `_pause_requested` as a latch in the waiting process (`tools/workspace/worker_runtime_process.py:837`, checked in the dispatch loop at `:1204`, set BEFORE the control frame at `:1399` because the child cannot reach a dispatch parked on this side, `:1371-1380`). Local latch first, frame second is the shape an async `HostRunHandle` waiter should copy.

## 5. First chokepoint and receipt per class

[PLAN] **Short synchronous**: no chokepoint, no receipt. The class is the default by omission: no tool in it declares `pollable`.

[PLAN] **Long opaque**: the chokepoint is `thoughtmachine/host_port.py` - one port, so one place to add the pause/stop event to the synchronous wait (`:887-905`) or to route long commands onto the stub at `:936-963`. Receipt: a test that starts a `sleep 30` through `host_bash`, sets the bound pause event, and asserts the call returns `reason == "paused"` well under the timeout - plus its mirror, asserting a host run with NO poll hook still returns only at the boundary, so the residual is recorded as fact rather than hope.

[PLAN] **Long pollable**: the machinery already works, so the receipt is a declaration test rather than a behaviour test - every tool whose `execute()` can exceed the slice sets `signal_class = "pollable"` and references `pause_requested`, checked statically in the shape of the inventory check at `thoughtmachine/host_port.py:11-15`. Residual, named honestly: a pollable tool that ignores the event degrades to opaque and Pause then lands only at the next boundary; that must fail the declaration test rather than pass silently.

[PLAN] **Completion notification**: the chokepoint is the registry at `tools/workspace/job_registry.py:60-66` and the shared join at `worker_thread.py:11450`. Receipt: a test where a job id crosses the boundary, the terminal event wakes a `join` inside its slice, and `job_status` on that id reads terminal without the caller ever sleeping.

## 6. What NOT to do

[PLAN] Do not add a parallel pause mechanism per tool: `tools/cancellation.py` is the one primitive (`:65`, `:82-85`) and a second event is a second thing to forget to set. Do not fake pause by killing: pause is a wind-down (`container_manager.py:2998-3000`) and a kill dressed as a pause makes `reason` lie. Do not make every tool async - the short class exists because a bounded call needs no signal. Do not duplicate the slice loop in each tool; it belongs to the port or the manager, which is why `ContainerManager.exec` owns it (`infra/container_manager.py:2745-3009`). Do not let a waiter sleep-poll a resource that can publish an event.

## 7. Not measured here

[UNVERIFIED] The MCP stdio call path (`tools/mcp_server_connect.py`, `tools/mcp_client.py`; the client still spawns its own `Popen`, per `thoughtmachine/host_port.py:18`) was not re-read, so its class in section 2 is classification by shape, not a measured block tail.
[UNVERIFIED] The `git_write` push/clone wait was not traced to a line.
[UNVERIFIED] None of the receipts in section 5 exists as a test yet; they are named, not written.
[UNVERIFIED] Whether any path other than the controller and `Bridge._paused_event` (named at `tools/workspace/worker_thread.py:2985`) sets the shared pause event was not read.
