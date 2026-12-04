# Inner Signalling — What Actually Carries a State Change, and What Should

**Status:** audit + design. Document only; no production code changes.
**Audit base:** commit `fcf9dae` (`origin/dev` tip at the time of writing), branch `docs/inner-signalling`.
**Method:** read-only inspection (`git_read`, file search, file read). No process was started, no
worker was spawned, no socket was opened. Every MEASURED claim below is therefore a claim about
**the code as written**, not about observed runtime behaviour.

## Reading conventions

Every claim carries a `file:line` anchor. Where a range is given, the anchor is the range, not one
line. Quotes are verbatim, so a reader can locate a claim even if later edits shift the numbers by a
line or two — the number is the convenience, the quote is the evidence.

Every claim is tagged:

- **MEASURED** — read directly out of the tree at `fcf9dae`.
- **MEASURED (derived)** — read out of the tree, but the conclusion is an inference from two or more
  measured facts rather than a single quotation. The inference is stated so it can be attacked.
- **UNMEASURED** — cannot be settled by reading. The instrument that would settle it is named.

The attempt to measure produced a finding that contradicts the task's own briefing, and it is
recorded in §0 rather than buried.

---

## §0 One correction to the record before anything else

The briefing for this audit asserted that two pause fixes — `6bccf147` and `fb30fc1e` — are
"CURRENT design" and that a design written against the current tree must assume them.

**MEASURED, and they are not:**

- `git merge_base` reports `6bccf147` **is** an ancestor of the local `dev` ref, but **is not** an
  ancestor of `origin/dev` (`fcf9dae`). `fb30fc1e` is an ancestor of neither `dev` nor `origin/dev`.
- The symbols those fixes introduce — `DISPATCH_PAUSE_POLL_SECONDS`, `WorkerQueryPaused`, and
  `request_pause` on `ProcessWorkerRuntime` — **are absent from the tree at `fcf9dae`**
  (repository-wide search, 858 files, zero hits).

So at the audit base the pause-to-blocked-worker defect is **live**, not fixed, and the fixes are
parked on a local branch only. This is the accidental-commit trap the briefing warned about,
observed from the other side: work that exists, is correct in intent, and is not in the tree the
product ships from.

**Consequence for this document:** §1–§4 describe the tree as it is at `fcf9dae`, without assuming
either fix. Where a fix from `dev` would change a §4 riddle, that is stated at the riddle, not
assumed away. Nothing in this document is written against `dev`.

---

## §1 INVENTORY — every state change, its carrier, and its consumers

The inventory is organised by *family* of signal, because the families do not share a carrier, a
delivery guarantee, or an honesty standard. That lack of a shared spine is the finding.

### 1.1 Control verbs (pause / stop / kill / cancel / resume) — worker-scoped

**MEASURED — there are four distinct write paths for one verb (`pause`), and they do not agree.**

| # | Producer | Carrier | Consumer | Guarantee as written |
|---|---|---|---|---|
| P1 | `Bridge.pause()` — the session Pause button | in-process method call on the registry's `WorkerThread` | `WorkerThread.pause()` | counter incremented and ledger `record(... outcome="applied")` **regardless of outcome** |
| P2 | `POST /api/workspace/{ws}/workers/{name}/pause` | fenced `command.json` write, **then** in-memory call | `_poll_command()` in the body / `WorkerThread.pause()` | route returns `{"status": "accepted"}` unconditionally |
| P3 | `WorkerThread.pause()` itself | sets `_park_event`, writes `command.json`, calls `enter_reading_mode`, pushes `_PARK_SENTINEL` | body loop | none; returns `None` |
| P4 | `WorkerRuntimeHandle.pause()` → `ProcessWorkerRuntime.pause()` | `control` frame over the ack channel | `_handle_control()` → `worker.pause()` | acked; `ok` bool, bounded by `ACK_TIMEOUT_SECONDS` |

Anchors. P1: `web_ui/backend/bridge.py:2103-2156` — the fan-out loop calls
`thread.pause(manual_only=True)` inside `try/except Exception` (`bridge.py:2145-2150`), and the
ledger entry that follows is written with `outcome="applied"` (`bridge.py:2151-2156`). P2:
`web_ui/backend/workspace_routes.py:1813-1940`; the file write is at `:1901-1907`, the in-memory
fast path at `:1927-1933` (`thread.pause(manual_only=True)` in a `try/except Exception: pass` whose
comment reads `# File-based pause will still work`), and the unconditional response at `:1935-1939`.
P3: `tools/workspace/worker_thread.py:3438-3513`. P4: `tools/workspace/worker_runtime.py:1865-1877`
(`if self._mode == MODE_PROCESS: return self._ensure_process_runtime().pause()`) and
`tools/workspace/worker_runtime_process.py:1111-1113` (`self._control("pause", timeout=timeout).ok`).

**MEASURED (derived) — P1/P2 never reach P4.** `WorkerThread.pause()` contains no mode branch and no
reference to `_runtime_handle`/`_process_runtime` (whole method read, `worker_thread.py:3438-3513`).
The registry holds `WorkerThread` objects (`tools/workspace/worker_thread.py:9172`
`_worker_registry[(session_key, self.worker_name, spawn_iid)] = thread`, and
`tools/workspace/worker_registry.py:296`). The handle is attached to that thread as an attribute
(`tools/workspace/worker_runtime.py:2101-2103`: `worker._runtime_handle = handle`), and the source
itself admits the two-surface split at `worker_runtime.py:135-138`: *"A miss is still an ordinary
answer — it means 'there is no in-process handle for this worker, **use the command file**'"*. So
the acked `control` transport (P4) exists, is fenced, and is **not on the Pause button's path**.

**MEASURED — the two other verbs are one-liners onto the same primitives.** `stop` is an alias for
`detach()` (`worker_thread.py:3250-3255`: *"``stop`` is an alias for :meth:`detach`"*); `kill` is the
only terminating verb (`worker_thread.py:4300-4309`, the channel `kill` branch, which delegates to
`self.kill()` so the stop event, the `WORKER_STOPPING` publish and the container teardown stay in one
place); `cancel` is deliberately *not* a verb of this family — it has its own frame and its own ack
ladder, and only its first rung (``accepted``/``refused``) is implemented
(`tools/workspace/worker_runtime_main.py:519-552`, which says so explicitly: *"Only this first rung
is emitted in stage S3"*).

**MEASURED — `resume` is the one verb with an honest receipt.** `WorkerThread.resume()` returns
`bool` and refuses a killed worker without touching state (`worker_thread.py:3515-3545`), and the REST
route distinguishes *delivery* from *effect*: `workspace_routes.py:1955-1975` documents
`{"status": "resumed"}` for a confirmed in-process revive versus `{"status": "queued",
"resumed_command_written": true, "in_process": false}` for a channel-only write, with the reason
stated — *"That is delivery, not a confirmed revive, so the body does not claim 'resumed'."*

That contrast is the whole document in one sentence: **`resume` tells the truth about the difference
between delivery and effect; `pause` does not.**

### 1.2 The worker body's own signal set

**MEASURED — the body holds four Events with four different meanings, one of which is overloaded.**

`worker_thread.py:2765-2782`, quoting the source's own table:

```
#   _stop_event   = terminal kill latch (never cleared; guards resume)
#   _park_event  = park flag (driven by detach()/resume())
#   _turn_cancel  = in-flight cancellation token consulted by tools
```

and, immediately above, `worker_thread.py:2769`:

```
# PARK primitive (driven by detach()/resume()) -- deliberately NOT the user-facing pause
```

**MEASURED — that comment is false in two places, and both are load-bearing.**

1. `WorkerThread.pause()` sets `_park_event` (`worker_thread.py:3462` `self._park_event.set()`,
   with `self._resume_event.clear()` on the next line).
2. The turn-running thread *binds* `_park_event` as the tool-facing pause signal
   (`worker_thread.py:4726-4739`, `_bind_pause_event(self._park_event)`), so `Sleep` and
   container `exec` wake on it (`tools/sleep_tool.py:178-201`, `tools/cancellation.py:58-78`).

So one Event is simultaneously (a) the park/detach flag, (b) the user-facing pause request, and
(c) the interrupt token a blocked tool waits on. `resume()` clears it once
(`worker_thread.py:3568-3570`: `self._park_event.clear(); self._resume_event.set()`) and therefore
cannot distinguish which of the three requests it is releasing. This is riddle **R1** in §4.

### 1.3 Turn/disposition signals (the reason a turn ended)

**MEASURED.** `agent/core/turn_demand.py:85-143` `compose_demand(*, kill, stop, timeout, paused)`
composes one `TurnDemand` with `demand`, `source`, `disposition`, `detail`, `reasons`, from
**four** keyword booleans — not six. Precedence is stated in the docstring and implemented in that
order: kill → stop → timeout → pause, and `reasons` keeps *every* live input in that order so a
receipt can name them all rather than only the winner.

Dispositions are a closed set (`turn_demand.py:60-66`): `resumable`, `terminal_with_report`,
`terminal_with_receipt`, `destroyed`. The mapping is semantically deliberate and documented in the
branches: stop is `RESUMABLE` because it detaches (`:125-133`), timeout is
`TERMINAL_WITH_RECEIPT` because *"No user can resume a timer, so the turn must leave evidence
instead"* (`:134-141`), kill is `DESTROYED` (`:117-124`).

**MEASURED — the composition is called at one point in the turn loop** (`agent/core/agent.py:2032`,
inside `stream_demand`), and the receipt surfacing is at `agent/core/agent.py:2574-2580`.

**MEASURED (derived) — the four inputs are gathered by different authorities.** `kill`/`stop`/`paused`
are set by operator paths (`agent/controller/__init__.py:582-587` `pause()` sets `pause_event`;
`agent/core/agent.py:1626-1634` `request_pause` as an alias of `enter_reading_mode('pause')`), while
`timeout` is set by the turn's own timer. Nothing forces those four authorities to agree, and
`compose_demand` is the only place they meet. That is the existing, partial precedent for a bus —
and its limitation is that it is *pull*-shaped (composed at the moment a question is asked) rather
than *push*-shaped (recorded when the event happened).

### 1.4 Config updates

**MEASURED — the mailbox is a single slot, not a queue.**
`agent/core/agent.py:681-683` declares `self._pending_config: Optional[AgentConfig] = None` with the
comment *"Mailbox pattern: pending config update to be applied at next process_query()"*.
`agent.py:786-798` `request_config_update()` assigns the slot (`self._pending_config = new_config`)
and logs the queueing. `agent.py:800-840` `_apply_pending_config()` drains it at the start of
`process_query()`, hot-swaps when `_can_hot_swap(new_config)` (`:832-840`), and otherwise falls to the
restart path; **on failure it deliberately preserves the slot** so the change can be retried
(`:808-810`).

**MEASURED (derived) — a second update inside one turn window silently destroys the first.** The
slot holds one value and `request_config_update` overwrites it with no comparison, no counter and no
log line naming the overwrite. *Last writer wins, first writer vanishes, and nobody is told.*

**MEASURED — the worker path is deliberately the same mailbox.** `worker_runtime_main.py:553-660`
`_handle_config_update()`: with an agent present it calls `agent.request_config_update(new_config)`
(*"the SAME mailbox the in-process path uses … A second way to reach an agent would be a second set
of semantics, which is exactly what this frame avoids"*); with no agent yet it rebinds
`worker._agent_config_dict` and the first turn is built from the new values, so *"nothing has to be
replayed"*. The ack carries a tier derived from `config_requires_respawn`, and the frame is answered
`ok=False` on every failure path rather than raising. This is the **best-behaved signal in the
system** and §3 uses it as the reference shape.

**MEASURED — the documented contract is that config never extends a running loop.**
`docs/agent-core-spec.md:402`: *"a config update picked up from the mailbox applies to the next query
and never extends an already running loop"*.

### 1.5 Permission changes

**MEASURED — there are two planes, and they have different guarantees.**

*Enforcement plane (the truth).* `thoughtmachine/permission_store.py:79-86`: the gate re-reads grants
through `read_session_permissions` on **every tool call**, so a write *"takes effect immediately — no
respawn and no in-process refresh. This holds for worker sub-agents too: a worker's effective
permissions are min(declared worker footprint, live session grants − workspace ceiling)"*.
`security/security_gate.py:1113` is that per-call read; `:1106` shows the `session_id is None` case
falling back to a designed-default `SessionPermissions()` (not deny-all), still capped by the
workspace ceiling at `:1114`.

*Notification plane (the courtesy).* `web_ui/backend/session_routes.py:509-542`
`_notify_permissions_changed()`: the docstring states the policy — *"Best-effort … every failure is
logged as a WARNING and swallowed"*; the fan-out is `live = _live_bridges(session_id); if not live:
return` (`:526-527`, silent); each live bridge gets
`bridge.inject_system_notice(text, kind=_PERMISSIONS_CHANGED_KIND)` (`:535`) with **the returned
`bool` discarded**; the whole body is inside `except Exception` → `log(WARNING)` (`:536-541`).

**MEASURED — the notice can be *unroutable* by construction.** `web_ui/backend/bridge.py:3588-3625`
`inject_system_notice(text, *, kind) -> bool`: if neither the live session nor the loaded session
exists it logs at DEBUG and `return False` (`:3612-3614`) — *no queue, no retry, no record*. Otherwise
it appends via `session.add_message` (bumping `conversation_version`), sets `_history_version`,
broadcasts `conversation_changed` and returns `True` (`:3617-3624`).

**MEASURED — two call sites, both fire-and-forget.** `session_routes.py:599` inside
`PUT /{session_id}/permissions` (route at `:544`), immediately followed by
`EventForwarder.broadcast_permissions_changed(...)` at `:604` — which reaches **UI tabs over the
websocket, not the agent's context**. And `web_ui/backend/workspace_routes.py:2306` (workspace-level
fan-out), wrapped in `except Exception` at `:2307-2310`.

**MEASURED — this asymmetry is already on the record.** `docs/respond-render-audit.md:214-224` pins
it and names the same primitive (`bridge.py:3596-3599`): no queue, no replay, no worker fan-out.

### 1.6 UI / observer signals

**MEASURED.** `conversation_changed` is broadcast by the bridge (`bridge.py:3617-3624`);
`EventForwarder.broadcast_permissions_changed` fans out to tabs (`session_routes.py:604`); worker
events go out through a per-worker `EventBus` and the global bus
(`tools/workspace/worker_thread.py:3072-3078` `_publish_global_event(EventType.WORKER_TIMEOUT, …)`;
`:3297-3300` the `WORKER_STOPPING` publish on detach). These are **observer-plane**: nothing in the
control plane waits on them, and their loss changes no decision.

### 1.7 The inventory's shape, stated once

**MEASURED (derived).** There are five carriers for six families of signal:

1. **in-process method call** (P1, P3, controller pause, worker fan-out);
2. **fenced file channel** `command.json` (P2's `_write_worker_command`, P3's `write_command`,
   `_poll_command`'s four branches);
3. **`control` frame + ack over a socket** (`worker_runtime_process.py:1111-1120`;
   `worker_runtime_main.py:479-541`);
4. **a single-slot in-memory mailbox** (`agent._pending_config`);
5. **websocket broadcast to observers** (`conversation_changed`, permissions-changed,
   worker global events).

The same product-level verb (pause a worker) uses carriers 1, 2 and 3, and only carrier 3 has an ack.
No component owns the mapping from *verb* to *carrier*.

---

## §2 THE DROPS — where a signal is lost, and whether the loss is OPEN or CLOSED

**The distinction this section exists to draw.**

A **CLOSED** drop is one the system survives without noticing: the signal is discarded, the caller is
told something encouraging (or nothing), and no record exists that a decision was requested and not
delivered. A **OPEN** drop is one that either refuses the request, or records the loss where an
operator can act on it, or makes the caller's next step depend on it. CLOSED drops are cheap to
write and expensive to debug; they are the only class of defect that can persist across a whole
release without a single failing test.

Severity is graded: **S1** = terminal effect with only a log line; **S2** = lost state change with a
misleading success to the caller; **S3** = lost state change, correctly reported or harmless.

### 2.1 The table

| # | Site | What is lost | Class | Sev |
|---|---|---|---|---|
| D1 | `worker_thread.py:9865-9902` | the worker itself: timeout → `thread.kill()` inside `try/except: pass` | **CLOSED** | **S1** |
| D2 | `bridge.py:2145-2150` + `:2151-2156` | a worker's pause; ledger still says `outcome="applied"` | **CLOSED** | **S2** |
| D3 | `session_routes.py:535` | the authority's answer from `inject_system_notice` (return value discarded) | **CLOSED** | **S2** |
| D4 | `session_routes.py:526-527` | the permission notice, when no bridge is live | **CLOSED** | **S2** |
| D5 | `bridge.py:3612-3614` | the notice, when no session is attached (DEBUG + `return False`) | **CLOSED** | **S2** |
| D6 | `workspace_routes.py:1929-1933` | the in-memory pause; comment asserts a fallback that may not apply | **CLOSED** | **S2** |
| D7 | `agent.py:786-798` | a superseded config update (single slot) | **CLOSED** | **S2** |
| D8 | `worker_thread.py:4309-4322` | the operator-ness of a pause (`manual_only`) | **CLOSED** | **S2** |
| D9 | `worker_thread.py:4270-4282` | a command judged superseded by a *different process's* counter | **CLOSED** | S2 |
| D10 | `worker_thread.py:3496-3502` | reading-mode entry when `_agent` is `None` (routine under MODE_PROCESS) | **CLOSED** | S2 |
| D11 | `worker_runtime_main.py:519-541` | an unknown/failing control verb — but answered `ok=False` | **OPEN** | S3 |
| D12 | `workspace_routes.py:1955-1975` | nothing: delivery vs effect is distinguished in the body | **OPEN** | — |
| D13 | `worker_thread.py:3418-3436` | un-reaped children on teardown — ERROR log with the names | **OPEN** | S3 |
| D14 | `worker_runtime.py:242-269` | an unanswerable liveness probe answers `True` (never read as death) | **OPEN by design** | — |

### 2.2 The S1 — pause's failure mode is kill

**MEASURED.** The synchronous dispatch path ends in `except TimeoutError` at
`tools/workspace/worker_thread.py:9865`. The handler:

- closes the job record first, as `"timeout"` (`:9877-9892`), then `_record_dispatch_expiry(...,
  stage="query_timeout")` (`:9893-9898`);
- then, quoting the code at `:9900-9902`:

```python
            try:
                thread.kill()
            except Exception:
                pass
```

- then reclaims the worker's containers, again `except Exception: pass` (`:9904-9911`), then waits for
  thread exit (`_wait_for_worker_exit`, `:9915-9921`).

The comment above the kill states the intent plainly (`:9866-9876`): *"Cooperative stop: the query
deadline elapsed with no reply … PHASE 2.1a: this path must TERMINATE — stop() only detaches now (it
would leave the thread parked, alive and un-drained), so the query timeout calls kill()."*

So the terminal disposition of a late worker is **destruction**, and the only trace of that decision
is a log line plus an envelope whose prose tells the caller to re-spawn (`:9919-9922`: *"Worker did
not respond in time and was stopped cooperatively (its containers were reclaimed). Re-spawn the worker
before querying it again."*).

**MEASURED (derived) — a pause can *cause* this.** A paused worker still holds an in-flight query
(the pause parks the loop; it does not answer the query), and `compose_demand` gives pause
`RESUMABLE` disposition (`turn_demand.py:134-141` is timeout; the pause branch at `:142-149` is also
`RESUMABLE`). If the pause outlives the caller's budget, the caller's timeout fires and the worker is
killed **for being paused correctly**. The pause signal and the timeout signal never meet: pause is
recorded in the worker's `_park_event`, timeout is decided in the *supervisor's* dispatch frame, and
nothing in the timeout path asks whether a pause is in flight (the handler at `:9865-9921` consults
no pause state).

This is the deepest instance of the document's thesis: **the system has no place where all live
signals about one turn can be seen at once**, and the settlement of that gap is that the loudest
timer wins and destroys the thing the other signal was trying to protect.

Classification: **CLOSED**. The kill failure is swallowed (`except Exception: pass`), the pause state
is never consulted, and no receipt says "this worker was paused and you killed it".

### 2.3 D2/D6 — "accepted" is not a delivery

**MEASURED.** `bridge.py:2145` calls `thread.pause(manual_only=True)` inside
`try/except Exception`; the handler appends the name to `workers_failed` and logs a WARNING
(`:2148-2150`). Immediately after the loop, `record("pause", …, outcome="applied", …,
extra={"workers_paused": workers_paused, "workers_failed": workers_failed})` (`:2151-2156`). The
ledger therefore records `applied` **even when the list of failures is non-empty** — the failures are
recorded as *data inside a success*, which is exactly the shape that defeats later forensics.

`workspace_routes.py:1929-1933` is the same policy with a comment that asserts the fallback:

```python
    for thread in matched:
        try:
            thread.pause(manual_only=True)
        except Exception:
            pass  # File-based pause will still work
```

The comment is *sometimes* true (the file write happens first, at `:1901-1907`) and *sometimes not*
(if the write's fence is refused, `_poll_command` quarantines it — `worker_thread.py:4236-4265` — and
the worker never pauses). The route then returns `{"status": "accepted", "name": name}`
(`:1935-1939`) **in both cases**.

Contrast, in the same file, `resume_worker` (`:1955-1975`), which documents a `"queued"` status
precisely so it does not have to lie. **The codebase already knows how to write an open receipt for
this verb. `pause` was not given one.** That is the single cheapest fix in this document (§5, S1).

### 2.4 D3/D4/D5 — the permission notice is a courtesy with no receipt

**MEASURED.** Three independent silent exits on one path:

1. `session_routes.py:526-527` — no live bridge → bare `return`, no log, no record.
2. `bridge.py:3612-3614` — no session and no loaded session → `log(DEBUG)` + `return False`; the
   caller (`:535`) does not read the return value.
3. `session_routes.py:536-541` — any exception → `log(WARNING)` and swallow, per the documented
   policy in the docstring at `:509-518`.

**MEASURED (derived) — this is a CLOSED drop with a bounded blast radius, and that bound is worth
stating because it constrains the fix.** The *enforcement* plane re-reads grants on every tool call
(`security_gate.py:1113`, `permission_store.py:79-86`), so a lost notice never grants a tool the
operator did not grant: the agent's *permissions* are correct, only its *knowledge of them* is stale.
The cost is a turn spent attempting a tool that will refuse, plus an operator who believes the agent
was told.

**MEASURED — the two planes have no shared identity.** The notice is built from `(session_id,
effective)` (`session_routes.py:500-506`), while enforcement resolves grants from
`read_session_permissions(...)` at call time (`security_gate.py:1113`). Nothing links "notice N was
delivered" to "call M was authorised". §4 R9.

### 2.5 D7 — a slot pretending to be a queue

**MEASURED.** `agent.py:682` (`Optional[...] = None`), `:797` (assignment), `:808-810` (preservation
on failure). Two updates in one window: the first is gone, silently, permanently. There is no
coalescing rule, no counter and no log.

**MEASURED — the "preserved on failure" behaviour is a second, subtler hazard.** A config the operator
has already replaced (in the UI, in their head) will be re-applied on a later turn because it was
preserved. The mailbox cannot distinguish *retry* from *stale*.

### 2.6 D8/D10 — the channel branch has no operator latch

**MEASURED.** `WorkerThread.pause(manual_only=True)` sets `self._manual_only_pause = True` and records
a session-scoped latch (`worker_thread.py:3484-3499`), whose docstring says it marks the pause
*"OPERATOR-OWNED: only an explicit :meth:`resume` releases it, not a later query"* (`:3441-3447`).

**MEASURED — the channel's `pause` branch has no such concept.** `worker_thread.py:4309-4322`, in
full effect: `discard(claimed); self._park_event.set(); p_agent = …; if p_agent is not None:
enter_reading_mode("pause"); self._input_queue.put(_PARK_SENTINEL)`. The comment above it explains
the duplication (*"Deliberately duplicated instead of calling self.pause()"*) but says nothing about
the latch, because the latch is not implementable there: nothing in the channel payload carries
`manual_only`.

**MEASURED (derived) — under MODE_PROCESS this is the branch the body sees.** The child holds its own
`WorkerThread` with its own `_agent` and its own `_park_event`; the supervisor's P1 call mutates the
*supervisor's* copies (`worker_runtime.py:270-280` states the supervisor `WorkerThread` is deliberately
never started). Therefore an *operator* pause arrives at the body as a plain channel pause, and the
very next query releases it — the exact regression `manual_only` was added to prevent.
**UNMEASURED:** that the body is reached by this branch *rather than* by P4 in production — the fence
and counter questions (R6, D9) sit in between. Instrument: §6.2.

### 2.7 D9 — the supersede check compares two processes' counters

**MEASURED.** `_next_control_seq()` bumps `self._control_seq` on the `WorkerThread` instance
(`worker_thread.py:3879-3900`), and `_current_control_seq()` reads it back (`:3902-3908`). The poller
discards a command whose stamp is older than *its own* counter (`:4270-4282`):

```python
        issued_seq = data.get("control_seq")
        if type(issued_seq) is int and issued_seq < self._current_control_seq():
```

The rationale immediately above (`:4255-4269`) assumes exactly one writer process: *"NO stamp means
another process wrote it … so it behaves exactly as it always has."* But the supervisor **does** stamp
(`pause()` at `:3480-3483`, `resume()` at `:3566-3569`, `detach()` at `:3305-3310` all pass
`control_seq=control_seq`), and under MODE_PROCESS the supervisor and the body are different instances
with independent counters.

**MEASURED (derived).** A supervisor-issued command can therefore be *newer in wall-clock and older in
counter*, and will be discarded as superseded with an `INFO` log (`:4280-4282`). Classification
**CLOSED**: the discard is correct-looking and the signal is gone. **UNMEASURED**: whether this fires
in practice (it needs two surviving writers with monotonically diverging counters). Instrument: §6.2.

### 2.8 What the OPEN ones look like, so the bar is visible

Three sites already meet the standard the rest of this document proposes, and they are the templates:

- **`worker_runtime_main.py:479-541`** — a control verb that does not exist, or that throws, is
  *answered* `ok=False` with the exception type and message in the ack (`:519-541`). It never raises
  and never swallows; the comment says *"answered, never swallowed"*.
- **`worker_runtime.py:242-269`** — `_body_is_alive()` answers `True` when it cannot tell, and the
  comment states the reason: *"'I cannot see the body' is not evidence of death."* An unanswerable
  probe is escalated, not defaulted to the convenient answer.
- **`workspace_routes.py:1955-1975`** — `queued` versus `resumed`.

---

## §3 THE BUS — one spine, typed signals, receipts

The design goal is narrow and it is worth stating negatively: **the bus is not an event system.** It
carries *decisions about control*, it owes the publisher an answer, and its failure modes must be
OPEN. Observer traffic (§1.6) may ride it, but nothing in the control plane may ever depend on
observer traffic having arrived.

### 3.1 The envelope

```python
@dataclass(frozen=True)
class Signal:
    kind: SignalKind            # closed enum; see 3.2
    scope: Scope                # workspace_id / session_id / (worker_name, instance_id, epoch)
    payload: Mapping[str, Any]  # kind-specific, schema-checked at publish
    origin: Origin              # actor + principal + pid + component
    issued_at: float            # monotonic_ns at publish
    seq: int                    # allocated BY THE BUS, per scope (see 3.4)
    delivery: DeliveryClass     # INTERRUPT | TURN_BOUNDARY | DISPLAY  (3.3)
    binding: Binding            # BINDING | ADVISORY (3.5)
    idempotency_key: str        # per (kind, scope, causal id)
```

Two fields do most of the work:

- **`delivery`** answers *"may this signal wait for a boundary?"* Today that question is answered
  implicitly by which carrier a caller happened to reach for, and that is why pause has four writers.
- **`binding`** answers *"does the receiver's next action depend on this?"* Permission notices are
  `ADVISORY` (the gate re-reads grants anyway — `security_gate.py:1113`); a pause is `BINDING`
  (the worker's next action *is* the pause). This is the field whose absence produces D3/D4/D5: the
  code treats a BINDING fact as advisory and therefore accepts losing it.

### 3.2 Kinds

A closed enum, each kind owning its schema and its `coalesce_key`:

| Kind | Binding | Delivery | Coalesce |
|---|---|---|---|
| `PAUSE_REQUESTED` | BINDING | INTERRUPT | no — two pauses are two facts |
| `RESUME_REQUESTED` | BINDING | INTERRUPT | no |
| `STOP_REQUESTED` (= detach) | BINDING | INTERRUPT | no |
| `KILL_REQUESTED` | BINDING | INTERRUPT | no |
| `CANCEL_REQUESTED` | BINDING | INTERRUPT | close/latest-wins (it is an event — the existing
  comment at `worker_runtime_main.py:519-527` is right) |
| `CONFIG_UPDATE` | BINDING | TURN_BOUNDARY | **yes**, by field: last-writer-wins is the documented
  semantic (`agent-core-spec.md:402`) but the *loss of the first* must be recorded (3.6) |
| `PERMISSIONS_CHANGED` | BINDING to context, ADVISORY to effect | TURN_BOUNDARY | yes, but a
  coalesced notice must state how many it absorbed |
| `TURN_DISPOSITION` | ADVISORY (it is a receipt, not a request) | TURN_BOUNDARY | no |
| `OBSERVER_*` | ADVISORY | DISPLAY | free to drop |

`TURN_DISPOSITION` is the existing `compose_demand` output (`turn_demand.py:85-143`) put on the wire.
It does not change the demand logic; it stops the demand from being a local, pull-only computation
that each authority re-derives.

### 3.3 Delivery classes, and why pause needs `INTERRUPT`

**MEASURED basis for the 3-way split.** The three carriers that exist today differ in exactly this
way: a tool blocked in `Sleep` wakes within `SLICE_SECONDS = 0.1` because the pause event is a shared
`Event` it is *waiting on* (`tools/sleep_tool.py:49-51`, `:178-201`) — that is INTERRUPT; the command
file is claimed at the next poll (`_poll_command` call sites: per streamed event at
`worker_thread.py:4836-4838`, and at the loop head at `:5489-5491`) — that is TURN_BOUNDARY; the
websocket broadcast is DISPLAY.

**MEASURED — the gap this closes.** The body polls the channel *per streamed event* (`:4836-4838`), so
a pause is visible while the turn is producing events, and **invisible while the body sits inside a
single long tool call or a long model call**. INTERRUPT is the class that fixes that, and the
mechanism already exists — `bind_pause_event` + a shared `Event` (`tools/cancellation.py:58-78`) —
it is just not reachable from the supervisor's carriers (P1/P2 do not send a frame; P4 does, and P1/P2
do not use P4).

### 3.4 One seq allocator, per scope, in the bus

`control_seq` today is per-`WorkerThread`-instance (`worker_thread.py:3879-3908`) and its own comment
(`:4255-4269`) shows the author assumed a single writer process. Under MODE_PROCESS there are two
instances per worker. The bus allocates `seq` per **scope** (workspace/session/worker+epoch), and
every writer — supervisor, REST route, child body — asks the bus. Where a writer must exist in
another process, the allocator is a durable counter in the worker directory, read-modify-written under
the same fence that already exists (`CommandFence`, `worker_thread.py:3936-3960`).

**Why this must be in the bus and not in each writer:** any scheme where two processes each own a
counter and compare them (D9) is a scheme that silently discards the older-looking of two live
signals. Ordering has to be a property of the sequence space, not of the reader's opinion.

### 3.5 Receipts as values

```python
Receipt = (
    Delivered(at, to_whom, seq)            # the subscriber applied it
  | Refused(reason, at)                    # a policy said no; nothing was applied
  | Unroutable(reason)                     # nobody could be found; ESCALATED, never DEBUG
  | Deferred(until, reason)                # accepted, deliberately not applied yet
  | Superseded(by_seq)                     # accepted then overridden by a newer signal
)
```

Hard rules:

1. **`publish()` always returns a `Receipt`.** Not `None`, not `bool`. A discard is a value.
2. **`Unroutable` and `Superseded` are recorded where an operator can see them.** D3/D4/D5/D9 all
   become `Unroutable`/`Superseded` receipts count-known-to-someone, instead of a DEBUG line and a
   `False` nobody reads.
3. **`BINDING` + `INTERRUPT` publishes are at-least-once with acks**; `DISPLAY` is at-most-once. This
   is the existing frame/ack shape (`worker_runtime_main.py:479-541`) generalized, not invented.
4. **A publisher may refuse a weak receipt.** The Pause button's owner (the bridge) should be able to
   say "I have 3 workers, 2 delivered, 1 unroutable" and the route should report `207`-shaped
   partial success instead of `accepted` (D2/D6).

### 3.6 The mailbox becomes a queue with a stated loss policy

`_pending_config` (`agent.py:682`) becomes a bounded queue keyed by `coalesce_key`. Coalescing is
allowed — `agent-core-spec.md:402` says the next query wins — but a coalesce **emits a record naming
what it absorbed** (`Signal` `config_update` superseded by N), so D7 stops being silent. On overflow,
the queue refuses at publish time (`Refused("mailbox full")`) rather than dropping the oldest, because
the operator who is told "no" can retry and the operator who is told nothing cannot.

### 3.7 The single `apply`

The largest mechanical win: `WorkerThread.pause()` (`:3438-3513`) and the channel `pause` branch
(`:4309-4322`) are two implementations of one verb, kept in sync by a comment that documents their
divergence in the *same breath*. The bus replaces both with one `apply(PAUSE_REQUESTED, worker_state)`
function, called by:

- the in-process carrier (P1/P3), with the operator latch as part of the **payload** (`manual_only`);
- the frame carrier (P4), where the child calls the *same* function;
- the file carrier (P2), where `_poll_command` deserializes into the same `Signal` and calls it.

The divergence at D8 (operator-ness lost over the channel) becomes unrepresentable: the latch is in
the payload, so a carrier that cannot carry it cannot carry the verb.

### 3.8 What the bus deliberately does NOT do

- It does not serialise the turn. `compose_demand` stays the arbiter of precedence
  (`turn_demand.py:85-143`) — the bus feeds it facts instead of replacing it.
- It does not carry tool results, model output or conversation content.
- It does not make observer traffic load-bearing.
- It does not remove the file channel. That channel is the only carrier that survives two OS processes
  with no socket (`worker_runtime.py:135-138`), and it is the right answer for a worker whose
  supervisor has restarted. It becomes *one transport under the bus*, not a second control plane.

---

## §4 ROUTING RIDDLES — questions the current code cannot answer

Each riddle is stated as a question the code must be able to answer and cannot, with what the code
says instead.

**R1 — Which request did `resume()` just release?**
`_park_event` is documented as *"deliberately NOT the user-facing pause"* (`worker_thread.py:2769`)
and is set by `pause()` (`:3462`), by `detach()` (`:3273`), and by the channel's `stop` (`:4290`) and
`pause` (`:4311`) branches; it is *also* the tool-facing interrupt token (`:4739`). `resume()` clears
it once (`:3568-3570`). So resume cannot tell a pause from a detach, and a tool waking on it
(`sleep_tool.py:191`) cannot tell either.

**R2 — Which polarity is `_park_event`?**
`tools/cancellation.py:58-66` and `tests/test_control_plane_contract.py:114-128` both document
*"cleared = running, set = paused"*. `WorkerThread.pause()` sets it (`:3462`) — conforming. But
`Bridge.pause()` **clears** it (`bridge.py:2126`) while `Bridge.resume()` **sets** it
(`bridge.py:2166`, in the no-controller branch). Two classes, one field name, opposite polarity. A
future reader who trusts the name is wrong half the time.

**R3 — Which transport is authoritative for a control verb?**
The source admits both: `worker_runtime.py:135-138` says a missing handle means *"use the command
file"*, while `worker_runtime.py:1521-1526` says the handle's verbs are the fenced, re-evaluated path.
They are different code with different guarantees and different failure modes (D9 vs none).

**R4 — What does `{"status": "accepted"}` promise?**
Nothing checkable. Compare `pause_worker` (`workspace_routes.py:1935-1939`, unconditional
`accepted`) with `resume_worker` (`:1955-1975`, `queued` vs `resumed`). One route is a receipt, the
other is a hope.

**R5 — Who owns an operator pause?**
`manual_only` exists only on the in-process path (`:3441-3447`, `:3484-3499`). The channel payload
has no field for it (`:4309-4322`). The frame path drops the kwarg entirely: `_CONTROL_VERBS` maps
`"pause" -> "pause"` and calls `getattr(worker, verb)()` with **no arguments**
(`worker_runtime_main.py:479-484`, `:511`). So across a process boundary the operator's ownership of
their own pause does not exist.

**R6 — Whose counter decides supersession?**
The reader's (`worker_thread.py:4274`), on a stamp written by the writer's (`:3879-3900`). Two
processes, two counters, one comparison.

**R7 — Is reading mode entered on the body, or only on the supervisor's ghost?**
`pause()` guards on `getattr(self, "_agent", None)` (`:3496-3502`). Under MODE_PROCESS the supervisor
thread never ran, so its `_agent` is `None` (`worker_runtime.py:270-280`; the agent is built lazily in
`run()`, per `worker_thread.py:2744-2746`). The guard therefore skips silently — MEASURED that the
guard exists and that `_agent` is supervisor-`None`; **UNMEASURED** whether the child's channel branch
compensates in every case (§6.2).

**R8 — Does anyone consult pause before killing a timed-out worker?**
No. `:9865-9921` reads no pause state. So a correctly paused worker that has not answered is killed,
and the receipt says it "did not respond in time".

**R9 — Is the permission notice a fact or a courtesy?**
Both, and nothing says which. `permission_store.py:79-86` (enforcement, per call) versus
`session_routes.py:509-542` (notice, best-effort). The agent can hold a stale belief about its own
grants for an unbounded time and there is no counter of how often that happens.

**R10 — How many config updates were lost between turn N and turn N+1?**
Unknown and unknowable: a single slot (`agent.py:682`) with no counter and no overwrite log.

**R11 — When pause and timeout are both live, which disposition reaches the operator?**
`compose_demand` has the answer *if it is asked* (`turn_demand.py:85-143`: timeout outranks pause),
but the kill path (`:9865`) never asks it. The precedence rule exists and is not consulted at the one
place where it decides whether a worker lives.

---

## §5 MIGRATION — ordered, each step shippable alone

Ordering rule: **receipts first, unification second.** A unified bus with closed drops is worse than
four carriers with open ones, because it moves the failure somewhere nobody is looking.

### S1 — Make `pause` honest (no new structure) — 1 route, 2 files

Change `POST /workers/{name}/pause` (`workspace_routes.py:1813-1940`) to report what happened, copying
the vocabulary its sibling already uses (`:1955-1975`): `{"status": "paused"}` only when an in-memory
`thread.pause()` actually ran; `{"status": "queued", "pause_command_written": true, "in_process":
false}` when only the file was written; and record the `except` at `:1929-1933` instead of `pass`.
Change `Bridge.pause()`'s ledger entry (`bridge.py:2151-2156`) to `outcome="partial"` when
`workers_failed` is non-empty.

*Pinning test:* a route test with no in-memory thread asserts `status == "queued"` and **not**
`"accepted"`; a bridge test with a thread that raises asserts the ledger outcome is not `"applied"`.
*Reversible:* pure response/record shape. *Kills:* D2, D6 halves.

### S2 — Make the timeout path consult the disposition

At `worker_thread.py:9865-9876`, before the kill, compose the live demand — the inputs already exist.
If the reason is `PAUSE` (not timeout-driven), the envelope must say `paused_then_timed_out`, the
worker must **not** be killed, and the pause must be released so the queued query can run. This is a
behavioural change and needs the design decision in §4 R11 signed off first; it is listed as a step
because it is the S1-severity item and it is small.

*Pinning test:* a fake body that parks on pause and never answers; the dispatch envelope must not be
`timeout`, the worker must still be alive, and the pause must be observably released.
*Kills:* D1.

### S3 — One `apply()` per verb

Introduce `apply(signal)` for `PAUSE_REQUESTED`/`RESUME_REQUESTED` with `manual_only` in the payload;
route `WorkerThread.pause()` (`:3438-3513`), the channel branches (`:4309-4322`, `:4323-4372`) and
`_handle_control` (`worker_runtime_main.py:479-541`) through it. `_CONTROL_VERBS` gains argument
plumbing so the frame can carry `manual_only`.

*Pinning test:* the same `Signal` applied through all three carriers produces byte-identical worker
state, including the `_manual_only_pause` latch; a channel pause with `manual_only` survives a
subsequent query.
*Kills:* D8, D10, R1, R5, and half of R3.

### S4 — Queue the mailbox, record the coalesce

`_pending_config` → bounded queue keyed by field; every coalesce emits a record naming what it
absorbed (`agent.py:682`, `:786-798`, `:800-840`; the worker side needs no change — it already calls
the same mailbox, `worker_runtime_main.py:564-571`).

*Pinning test:* two updates in one window → both visible in the receipt, the survivor applied, the
absorbed one named.
*Kills:* D7, R10.

### S5 — Escalate the permission notice

`inject_system_notice` returns a `Receipt` rather than `bool` (`bridge.py:3588-3625`); the caller at
`session_routes.py:535` **must** consume it (`Unroutable` → WARNING + counter, not DEBUG); a
per-session counter of unrouted notices becomes observable. No enforcement change — the gate is
already right (`security_gate.py:1113`).

*Pinning test:* a session with no bridge produces an `Unroutable` receipt, one WARNING, and increments
the counter; a delivered notice returns `Delivered` with the bridge identity.
*Kills:* D3, D4, D5, R9 (partially — R9's staleness window needs S6).

### S6 — Allocate `seq` in the bus

Move ordering out of `_next_control_seq` (`:3879-3908`) into the bus, per scope, with a durable
counter for cross-process writers. The supersede comparison (`:4270-4282`) then compares one sequence
space.

*Pinning test:* a supervisor-stamped and a body-stamped command interleaved in both orders — the newer
always wins and the older is `Superseded(by_seq)` in the receipt, never a silent discard.
*Kills:* D9, R6.

### S7 — `TURN_DISPOSITION` on the wire

Publish the `compose_demand` result (`turn_demand.py:85-143`) at the point it is currently computed
(`agent.py:2032`) so every receipt can name all live reasons, not only the winner. This is the step
that makes §2.2's failure mode expressible rather than fixable case by case.

Ordering note: S1–S2 are independent of the bus and should ship first; S3 depends on S1's vocabulary
existing; S6 depends on S3 (one writer surface); S7 is last because it only adds fidelity.

---

## §6 NOT MEASURED — and the instrument for each

Honesty section. Everything here is a real gap in this audit, not a modest framing.

**6.1 Does the Pause button actually pause a MODE_PROCESS worker's body?**
UNMEASURED. The mechanism says it does not reach the acked transport (§1.1, derived), and the fallback
is a fenced file the child polls. Whether the supervisor shim's `_fence()` (`:3936-3960`) and
`control_seq` match the child's is not determinable by reading: `epoch` is `_fence_epoch`, not
`_generation` (`:3944-3950`), and where `_fence_epoch` is assigned for a MODE_PROCESS child is not
established here.
**Instrument:** `scripts/prove_worker_pid.py` already boots a real child and attaches a handle
(`:105-115`, `:415-420`). Extend it: spawn in MODE_PROCESS, call `bridge.pause()`, then inspect
`<worker_dir>/command.json`, `command.json.rejected-*`, and `command.json.claimed-*` plus the child's
log. One run answers 6.1, 6.2 and D9's practical rate.

**6.2 How long does a pause actually take to reach a busy body?**
UNMEASURED. The route docstring claims *"within 2 seconds"* (`workspace_routes.py:1836-1838`) and the
poll sites are per-streamed-event (`:4836-4838`) and per-loop (`:5489-5491`), so the latency is a
function of what the body is doing, which reading cannot bound.
**Instrument:** timestamped probe — a worker parked inside `Sleep(seconds=60)`, a pause published, and
the delta between publish and the body's `_park_event.is_set()` measured from the child's own log.

**6.3 How often does a permission notice go unrouted in a live session?**
UNMEASURED. The three exits (§2.4) are individually certain; the *rate* is a property of how often an
operator changes permissions while the session has no bridge, which is a runtime fact.
**Instrument:** a counter on the `Unroutable` receipt from S5, read after a normal working day. Until
that exists the honest statement is "the drop is real and its frequency is unknown".

**6.4 Is the single-slot mailbox loss reachable?**
UNMEASURED. It requires two config updates inside one `process_query` window. Reachability depends on
UI debouncing, which is outside this audit's scope.
**Instrument:** a test that calls `request_config_update` twice without a turn, plus a counter at
`agent.py:797`.

**6.5 Do the four `compose_demand` inputs ever disagree in a way the precedence masks?**
UNMEASURED. The precedence is measured (`turn_demand.py:85-143`); whether a real session produces
`timeout AND paused` simultaneously — the D1 trigger — is a runtime observation.
**Instrument:** publish `TURN_DISPOSITION` (S7) with all `reasons` and grep production logs for
multi-reason receipts.

**6.6 Anything about the `dev`-only pause fixes.**
UNMEASURED by construction — they are not in this tree (§0). This document intentionally does not
predict what they do beyond the symbol names the briefing supplied.

**6.7 Cost of the migration.**
UNMEASURED. No line-count or test-count estimate is offered, because a number invented here would be
the exact kind of unsupported claim this document refuses elsewhere.
