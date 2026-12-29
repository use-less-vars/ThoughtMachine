# Async control: one wait, one gate, no mode-shaped capability

Status: design note, 2026-12-26. Proposals below are marked `[PLAN]`. Everything
not marked `[PLAN]` is described from code in this tree (paths and symbols are
the receipts).

Label: none.

---

## 1. What exists today, and why it is not one thing

### 1.1 The worker wait loop is sliced, and interruption has a fixed precedence

`tools/workspace/worker_thread.py::send_query(self, query, timeout=120.0)`
(line ~3318) blocks on the worker in slices of
`QUERY_WAIT_SLICE_SECONDS: float = 0.5` (line 135), re-reading the
interruption signals on every slice. The precedence lives in ONE place,
`_wait_interrupt_reason(self)` (line ~3253):

1. **stop** — `tools.cancellation.active_stop_event()`. Checked FIRST, so a
   STOP wins even when a pause and a turn cancel are also set.
2. **paused** — `tools.cancellation.pause_requested()`.
3. **turn cancel / turn timeout** — the bound turn token
   (`_tls.event is not None and is_interrupted()`), reported as
   `cancel_reason() or "turn_cancelled"`.

`_interrupted_reply(self, query_id, reason, started)` (line ~3296) turns that
reason into a reply JSON string with `status='interrupted'` — the same
vocabulary the join and sleep paths use. The same precedence is mirrored in
`tools/container_control.py` (~1120), `tools/sleep_tool.py` and
`tools/workspace/worker_runtime_process.py` (~1176).

### 1.2 The signals are process-/task-scoped, not call-scoped

`tools/cancellation.py` is the single binding surface:
`bind_turn_cancel` (28), `unbind` (41), `bind_pause_event` (66),
`active_pause_event` (78), `bind_stop_event(event)` (100),
`active_stop_event()` (118), `pause_requested()` (130),
`interrupt(reason="interrupted")` (151), `reset`, `is_interrupted`,
`cancel_reason` (168), plus `publish_exec_interrupt` / `take_exec_interrupt`.
A wait does not invent its own cancellation source; it reads these.

### 1.3 The caller-side wait

`tools/workspace/worker_query.py::strict_wait_for_reply(thread, query,
timeout_seconds=None, fallback=300.0, grace=None, worker_name=None)` (~167)
is the blocking call sites use; `deliver_query_and_block` (379) is the send
half. Neighbours: `_normalize_reply`, `_resolve_terminal`, `WorkerBusyError`
(226), `build_timeout_envelope`, `is_timeout_envelope`, `validate_query_reply`,
`envelope_status`, `REQUIRED_REPLY_KEYS`.

This is the seat of the follow-up described in
`.thoughtmachine/pr/stop-wait-followups.md`: a wait that STOP interrupted used
to hand back `"status": "ok"`.

### 1.4 Busy re-query already refuses, loudly

`WorkerBusyError` (`tools/workspace/worker_query.py`, 226) is raised before
any wait starts, pinned by
`tests/test_worker_busy_requery_refuses.py` (see §5).

### 1.5 The session STOP → worker edge

`web_ui/backend/bridge.py::_stop_session_workers` (2534) calls
`request_worker_cooperative_stop(thread)` (`tools/workspace/worker_thread.py`,
~8259; imported at `web_ui/backend/bridge.py` 132, invoked 2582) from the
session-stop path (~2667). That is the only wire today from a session-level
STOP to a cooperating worker.

### 1.6 The job registry wait is GLOBAL, and the one per-job wait is solver-specific

`tools/workspace/job_registry.py::WorkerJobRegistry` (60) offers `register`,
`update`, `terminalize`, `complete`, `job(job_id, *, session_id=None)`,
`jobs(worker_name=None, status=None, instance_id=None, ...)`,
`completions_since`, `waiting()` (490), singleton
`_get_worker_job_registry()` (606), and — the problem —
`wait_for_change(timeout) -> bool` (471): "Block until the registry mutates".
It is ONE condition-variable wake per registry with **no per-job key**: every
waiting caller wakes on every mutation and has to re-read the whole registry
and re-decide.

The single per-job wait in the tree is
`tools/host_solver_tool.py::wait_for_solver_job(job_id, registry=None,
session_id=None, timeout=None, slice_seconds=SOLVER_WAIT_SLICE_SECONDS)`
(410, `SOLVER_WAIT_SLICE_SECONDS = 0.5` at 84). It is the shape to
generalise: it waits on the `tools/signal_bus.py` channel `job:<id>:done`
(`wait(...)` method 91 / module-level 225), reads the cursor BEFORE the first
record read, re-reads the record after every wake, passes the
`pause_event`/`stop_event` from `tools.cancellation`, and returns the last
record on timeout or interrupt. Its neighbour `release_session(workspace_id,
session_id)` (468) is the per-session cleanup it needs. The tool reads only
the executor-injected `self.effective_permissions` (671-674) — the pattern
§2 leans on.

---

## 2. P1 `[PLAN]` — the offered toolset comes from the permissions gate, not from `mode`

**Today.** Capability is selected by a string. `agent/config/session_config.py`
carries `mode: Optional[str]` ("agent" / "engineer" / "custom", 164), and the
validator `enforce_mode_presets` (255) fills `enabled_tools` from
`agent/config/presets.py::get_tools_for_mode(mode)` (43 =
`PRESETS.get(mode, AGENT_TOOLS)`) whenever the caller did not supply tools;
`agent/presenter/state_bridge.py` 267 does the same assignment. `update_tools`
and `update_prompt` then apply in every mode.

There IS already an enforced intersection: `agent/config/models.py` declares
`enabled_tools: List[str]` (382) and
`resolved_tool_names: Optional[FrozenSet[str]]` (388, "when set, the runtime
tool list becomes the INTERSECTION of `enabled_tools` and this set"),
consumed by `get_filtered_tool_classes` (638) and pinned by
`tests/test_capability_registry_intersection.py`
(`test_enabled_but_not_allowed_is_dropped`,
`test_allowed_but_not_enabled_is_never_granted`,
`test_empty_enabled_tools_stays_empty_even_if_allowed`,
`test_build_agent_config_carries_resolved_tool_names`). But the *offered*
surface is still rooted in an authored list, and the gate enforces something
else entirely: `security/security_gate.py::get_effective_permissions` (1079)
and `security/resource_catalog.py`'s generated views
(`RESOURCE_CATALOG`, `ENTRY_VOCAB` 155, `WORKSPACE_CEILING_VOCAB`,
`ENTRY_POLICIES = ("deny","ask","allow")`, `_deny_entries`,
`coerce_resource_permissions` 712, `normalize_session_grant` 523), built
fail-closed at import from `thoughtmachine/resource_definitions/*.json` via
`thoughtmachine.resource_definitions.loader`.

The enforcement point already does the right thing and says so:
`agent/core/tool_executor.py` calls `get_effective_permissions` (875, 889),
injects the result as `tool_args['effective_permissions']` (962), and on
refusal goes through `_record_tool_refusal(tool_name, reason, allowed_tools)`
(1392) rendering `Allowed:` from `agent/core/state.py::get_allowed_tools()`
(rendered at 1351-1367, single display source per `describe_allowed_tools`
153), while enforcement is `is_tool_allowed` (fail-closed; `get_allowed_tools`
679 is display-only). The gate's refusal names its layer:
`_denial_layer_label(effective, ceiling_level)`
(`security/security_gate.py` 687), clause `(denied by: <layer>)` (726).

**Proposal.** Offer exactly what the gate would allow: compute the offered
tool list at dispatch time from the same gate the executor enforces
(`get_effective_permissions` + the restriction rule from
`agent/core/state.py`: `RESTRICTION_RULES`, `resolve_restriction_rule`,
`allowed_tools_for_rule` 97), so the model's tool list and the executor's
verdict are literally the same function applied to the same inputs.
Consequences:

- `mode` stops being a capability selector. It survives only as a UI/UX
  naming of a bundle; the preset contributes prose (`system_prompt`) and
  nothing that can widen or narrow what the gate allows.
- `enabled_tools` / `resolved_tool_names` stop being the source of capability.
  `[PLAN]`: keep an explicit operator allowlist that can only NARROW
  (`offered = gate ∧ allowlist`), so no existing deployment widens silently.
- One function decides; the offered list is derived, never authored.

**Receipt `[PLAN]`.** A sweep test over permission states (workspace ceiling
× session grant × restriction rule) that, for each state, asserts
`offered == allowed` AND `len(offered) > 0` for at least one state (a gate
that allows nothing must not pass as "consistent"), plus one assertion that a
refused call still names its layer (`(denied by: <layer>)`). The nearest
existing precedent is `tests/test_capability_registry_intersection.py`, which
pins the `enabled_tools` ∩ allowlist half only. Non-goal: the UI mode buttons
stay; only what they *mean* changes.

---

## 3. P2 `[PLAN]` — one job-keyed wait, returning a named outcome

**Problem.** `WorkerJobRegistry.wait_for_change` (471) is global, so every
waiter wakes on every mutation and re-derives its own outcome; each call site
that needs a stop-observable wait has re-implemented a slice loop
(`worker_thread._wait_interrupt_reason`, `tools/sleep_tool.py`,
`tools/container_control.py`, `worker_runtime_process.py`,
`wait_for_solver_job`). Five copies of one loop is five chances to forget the
stop check.

**Proposal.** One wait primitive, keyed on the job, returning a named outcome
in the vocabulary the tree already uses:

```
wait_for_job(job_id, *, session_id=None, timeout=None) ->
    done | timeout | stopped | paused | cancelled | refused
```

- Same slice loop (`0.5s` default, matching
  `QUERY_WAIT_SLICE_SECONDS` / `SOLVER_WAIT_SLICE_SECONDS` /
  `PAUSE_SLICE_SECONDS`), same interrupt sources (`tools/cancellation`), same
  precedence **stop > paused > turn cancel** — taken from ONE function, not
  copied.
- Per-job wake (the `wait_for_solver_job` shape: signal_bus channel
  `job:<id>:done`, cursor read before the first record read, record re-read
  after every wake) so a wait wakes on its own job.
- **A wait that cannot observe stop must REFUSE, or be declared
  non-pollable.** A handle with no stop path may not present itself as a
  waitable job: the call refuses and names the layer (the handle kind / the
  missing signal binding), rather than blocking somewhere STOP cannot reach.
- `wait_for_solver_job` becomes a thin call into the primitive, or is
  documented as the one named exception — not silently left as a second
  implementation (`[PLAN]`, ruling 6.3).

**Receipts `[PLAN]`.** (a) A stop during a join returns `stopped` within one
slice (assert the wall-clock bound, not just the returned value); (b) an
unknown handle is refused and the message names its layer; (c) the precedence
test: stop + pause + cancel all set returns `stopped`.

---

## 4. P3 `[PLAN]` — a worker's `ask` reaches the parent as an identifiable envelope

**Today.** There is no worker → parent `ask` forwarding path in this tree: no
`asker` field and no ask-escalation branch in `tools/workspace/*.py`. A worker
therefore cannot ask its parent anything; whatever the worker is denied is
denied outright. (`ENTRY_VOCAB` already carries `ask_meaningful` per entry —
`security/resource_catalog.py` 155 — so the catalog knows which requests a
human answer is meaningful for; nothing worker-side consumes it.)

**Proposal.** An ask envelope, carrying the asker's identity:

```
{ asker: <worker_name> + <instance id>,   # both, not just the name
  resource: "<resource>:<entry>",
  reason: <why the ask is being made>,
  question: <the text put to the human> }
```

- The parent's wait for the answer is sliced and stop-observable — §3's
  primitive, or it does not ship.
- The early worker-side deny may be removed ONLY after all three hold:
  (1) the asker id is on the envelope (`worker_name` + instance id), (2) one
  audit row per ask, (3) **an ask can never escalate permission** — the reply
  is text; the gate still decides whether anything happens afterwards.
- `ask_meaningful` from `ENTRY_VOCAB` is the eligibility input: an entry that
  is not ask-meaningful has no ask path.

**Receipt `[PLAN]`.** A test proving a reply to an ask cannot grant anything:
answer an ask affirmatively and assert the subsequent call is still decided by
`get_effective_permissions` (and refused when the grant denies it), with no
permission mutation observed.

---

## 5. P4 — busy re-query semantics (landed; a queue variant is `[PLAN]`)

**Landed.** The re-query refusal stands as the default and stays:

- a re-query to a busy worker is REFUSED, by default, forever;
- `WorkerBusyError` (`tools/workspace/worker_query.py` 226) is raised BEFORE
  any wait begins;
- the worker never sees the query — a refused query leaves no trace in the
  worker's history;
- receipt: `tests/test_worker_busy_requery_refuses.py`.

**Queue variant `[PLAN]`.** Add a bounded queue ONLY when ALL four hold; miss
one and the answer stays "refuse":

1. **Explicit opt-in** — `queue=True` on the call; never implicit, never the
   default.
2. **Bounded** — at most 1 pending query per worker; a second queued query
   gets the same refusal as today.
3. **Visible** — the queued state is readable from `status` and emits an
   event, so no caller has to guess.
4. **Stop-observable** — the wait for the queued query runs through §3's
   primitive, and a wait that is stopped REMOVES the pending entry (no orphan
   query fires later into a session that was stopped).

Non-goal, permanently: implicit queueing. A silent queue would be a
permission-shaped decision made by a scheduler.

---

## 6. Rulings needed

1. **P1 scope.** Does the gate-derived offered set REPLACE `enabled_tools`
   outright, or is `enabled_tools` kept as an operator allowlist that can only
   narrow (`offered = gate ∧ allowlist`)? (§2 assumes narrow-only.)
2. **P1 mode.** Once `mode` only contributes prose, do the existing
   `enforce_mode_presets` paths (`agent/config/session_config.py` 255,
   `agent/presenter/state_bridge.py` 267) stop writing `enabled_tools`
   entirely, or keep writing it as a narrowing allowlist?
3. **P2 migration.** Is `wait_for_solver_job` retired into the shared
   primitive, or kept and documented as the one named exception?
4. **P2 refusal wording.** What layer name does "this handle is not pollable"
   print? It must name a layer, like every other refusal in the gate.
5. **P3 envelope transport.** Which channel carries the ask envelope and its
   answer — the existing query reply path, or a new one — and who is the audit
   row's actor (worker instance or parent session)?
6. **P3 removal criterion.** Is "one audit row per ask" the minimum bar, or
   does removal of the worker-side early deny also require the ask to be
   visible in the UI before it can be answered?
7. **P4 queue.** Ship the four-condition queue at all, or leave the refusal
   as the permanent answer?
8. **Precedence.** Confirm stop > paused > turn cancel
   (`_wait_interrupt_reason`) as the single tree-wide precedence, so the
   shared wait cannot drift from the worker loop.

---

## Rulings (operator, 2026-12-26) — accepted, implementation order below

1. **P1 scope** — `enabled_tools` stays an operator allowlist that can only NARROW: `offered = gate ∧ allowlist`. The gate-derived set is the base; no silent widening.
2. **P1 mode** — `enforce_mode_presets` stays, but its meaning changes: a mode contributes a default narrowing allowlist plus prose only; it can never widen. Update docs and tests accordingly.
3. **P2 migration** — `wait_for_solver_job` becomes a thin wrapper over the shared job-keyed primitive; no second slice loop. If the migration is too large for the first slice it stays as the ONE named exception with a pinning test, then retires.
4. **P2 refusal wording** — name the layer in the existing vocabulary: `(denied by: job_handle_nonpollable — <why>)` (handle kind / missing signal binding).
5. **P3 envelope transport** — reuse the existing worker→parent reply channel, tagged as an `ask` envelope; audit actor = worker instance id, with the parent session id on the row. No new channel.
6. **P3 removal criterion** — strict: asker id (worker name + instance) on the envelope, one audit row per ask, a test proving a reply cannot grant anything, AND UI visibility of the pending ask, all BEFORE the early worker deny is removed. Until then worker ask stays denied.
7. **P4 queue** — do not ship the queue now; explicit refusal stays the default forever. The four-condition bar stands if a queue is ever added.
8. **Precedence** — confirmed tree-wide: stop > paused > turn cancel. Refactor the duplicated slice loops to call the one `_wait_interrupt_reason`.

Implementation order: **P1 first** (gate-derived offered toolset), then P2, then Contract 10 slice 1. P3 stays deferred until ask UI visibility exists.

