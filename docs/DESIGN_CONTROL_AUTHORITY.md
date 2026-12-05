# Design: one authority for pause, stop, timeout and detach

Status: PROPOSAL, 2026-12-04, branch `feat/pause-policy-seam`, based on `dev` `0c2d7d25`.

Every claim below is marked either FACT (measured, with the commit or tool that measured it) or HYPOTHESIS (a row with an expiry, not a belief). A design that cannot tell those apart is a wish.

## 1. These are one category, and we have built them four times

Pause, stop, detach, timeout and kill are all "who decides that a unit of work stops, and what verdict comes back". Today each has its own vocabulary, its own owner and its own failure mode.

FACT (this branch, `c8c8193e`): before that commit, a single pause existed in four independent spellings -- a copied latch in the supervisor (`_pause_requested`), a bound `Event` held by the caller (`tools/cancellation.py`), a park level in the worker body (`_pause_event`), and a reading-mode plus queue sentinel in the input queue. Any two of them could disagree, and for one version they did: the supervisor abandoned a query the body had not yet been told about.

FACT (`3d9fb0e4`): the same event -- "paused" -- was being reported as two different verdicts depending on spelling: `ok=True` with a pause status was handed back to the caller as a successful ANSWER, while `ok=False` with a pause status became `WorkerRuntimeLost`. Both were lies; one was silent.

FACT (session measurement, 2026-12-04): a worker's own turn budget is capped at ~120 s regardless of the `timeout_seconds` the caller asked for. Two spawns requesting 200 s and 300 s were cut at 120 s and 139 s with `cut_by: agent_turn_restriction`; one spawn that reported success had run 326 s against a 200 s request and returned a result shaped like a soft timeout. The number is measured; WHERE it comes from is UNMEASURED. Locating it is step 1 of any work on this.

## 2. The model: one authority object per dispatch

The repo already says the right thing about containers: the envelope is a birth certificate, not a setting. A dispatch needs the same: one `DispatchAuthority`, created at dispatch, carrying

- the deadline (one wall-clock instant, derived once),
- the soft deadline (derived FROM it -- see 4),
- the kill deadline (derived FROM it, strictly later),
- the pause reference (a reference to the caller's event; never a copy),
- the receipts already emitted (so a second verb cannot lie about the first).

Nothing downstream may invent its own deadline, latch or copy. A layer that needs to know time reads the authority at the moment it needs it.

## 3. Four layers, and only one of them may kill

| layer | owner | may | must never |
| --- | --- | --- | --- |
| L0 hard maximum | operator config | cap every request | be overridden by the agent |
| L1 request | the agent, per dispatch | ask for <= L0 | exceed L0, or be silently clamped |
| L2 soft | core, derived from L1 | warn into the worker's context, restrict its tools | produce the dispatch VERDICT |
| L3 hard kill | the runtime process | end the process | be reached while a pause is in flight |

Only L3 kills. A pause is not a deadline: it is a state transition with its own verb and its own receipt.

## 4. Does the soft timeout become obsolete?

Recommendation: keep it, but DERIVE it -- do not leave it as an independent knob.

L2 is the only layer that can degrade a LIVE worker gracefully: it can put a message in front of the model and take its tools away, which is the difference between "conclude now with what you have" and "your work is gone". A hard kill cannot do that. So it is not obsolete; it is the graceful half of a two-stage deadline.

What is obsolete is the idea that L2 has its own budget. Today a worker can be warned at a moment unrelated to what its caller asked for, and the warning then reads as the caller's deadline running out. L2's budget must be a function of L1 (for example: the fraction of the request left, or `min(fixed, remaining - grace)`), and the policy must be one named constant read at one site -- the same shape `PAUSE_WHILE_IN_FLIGHT_QUERY` now has, for the same reason: so it can be changed in one line and cannot break silently.

HYPOTHESIS (expires 2026-12-18): the 120 s cap observed above is L2 imposing itself where L1 should have decided. Falsified by locating the cap in code and showing it reads a caller-supplied value.

## 5. Invariants (each one has, or needs, a test)

1. A pause never becomes a timeout. A timeout's answer is to kill; a pause means "stop working", not "stop existing". (Pinned: `tests/test_pause_in_flight_policy.py`.)
2. A pause never becomes a LOST runtime, and never becomes an ANSWER. (Pinned: verdict table in the same file.)
3. Only L3 kills. (Pinned structurally by the terminating-verb recorder in three test files.)
4. No snapshot outlives its moment: no copied latch, no cached deadline, no summary standing in for the thing it summarised.
5. A refusal names its layer. `host_bash:banned (denied by: session grant)` is the shape to copy -- the layer that refused is in the string.
6. A skip is never a pass, and a scoped run is not a repo-wide one. (Both were violated by this branch's first commit and caught by the `-k pause` sweep.)
7. The verdict set is CLOSED: answer, paused, timeout, lost, refused. Anything else is a bug, not a new case.

## 6. The reject rule (the operator's question, answered)

An over-large request must be REJECTED, not clamped, because a clamp is a control that silently becomes a different control:

- `timeout > L0` -> refuse, naming the requested value, the maximum and the config key.
- `timeout <= 0` -> refuse.
- a worker whose own cap is lower than L1 -> refuse AT DISPATCH, naming both numbers, rather than letting the worker's cap quietly win 120 s later. This is the exact defect measured above: the caller asked for 300, the machinery delivered 120, and nothing said so.

## 7. Open, in the order I would do it

1. Locate the 120 s cap. Measure, do not guess. (L2 vs L3 vs a thread-pool default.)
2. Wire L0 into config and make L1 reject against it, with the refusal text quoting both numbers.
3. Derive L2 from L1 through one named constant, one read site, tests on both values.
4. Delete any surviving copied latch; make every reader observe the bound reference.
5. Then -- and only then -- the operator-facing surface: one control panel where pause/stop/detach/kill/timeout are states of one authority rather than four buttons with four meanings.

## 8. Non-goals

This is not a scheduler and not a queue policy. It does not change how many workers may exist, and it does not decide what a worker should do when warned -- only who may decide, and what verdict comes back.
