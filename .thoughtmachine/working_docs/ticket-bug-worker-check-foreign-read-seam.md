# Ticket: bug/worker-check-foreign-read-seam

**Filed:** 2026-12-08, from the read side of the F18 relay, at dev `0b041e95`.
**Verified at:** `0b041e95` by reading `tools/workspace/worker_thread.py`; not exercised at runtime.
**Source:** the same gen-47 pen-test relay that produced `ticket-bug-checksystem-running-workers-global-leak.md`, plus the operator ruling recorded as Infra 69 (2026-12-08).
**Severity:** MEDIUM — cross-workspace existence and cardinality disclosure; the task-text disclosure itself was closed at #603. Carries a transcription seam of the §1.2 class.
**Status:** open; count-only shipped at `2a28feb4`, not dispatched. The close is gated on `machine_state(scope)`, which does not exist yet.

## Read-side companion, not a duplicate

This is the **read-side companion** of `ticket-bug-checksystem-running-workers-global-leak.md`. That ticket owns the write-side `CheckSystem query='running_workers'` leak; this one owns only the `Worker` tool's `check` fallback. Neither subsumes the other, and both close on the same missing primitive, so they must be sequenced together — not closed independently.

## Defect

`_action_check` on the `Worker` tool class (`tools/workspace/worker_thread.py`) carries a fallback branch. It runs **only** when `_resolve_worker_thread` fails with `is not running` for the *caller's* session and `_find_all_worker_threads(name)` then finds instances elsewhere. It is therefore reachable only for a name the caller does not own in its own session — i.e. exactly the cross-workspace read that a scoped system should either refuse or answer with "no such worker here".

## What the fallback said, and what it says now

The pre-image `b52d17ee` (before merge #603) **described the foreign worker**: `status` (`t.status`), `current_task` (`t.current_task` — the foreign worker's in-flight query text, i.e. another workspace's prompt content), `last_heartbeat`, `error`, `alive` (`worker_is_live(t)`). With several instances it returned a list carrying all six fields per instance.

Merge #603 (`2a28feb4`, whose first-parent dev before it is `b52d17ee`) replaced that with **count-only**: a single foreign instance returns `{worker_name, session_id, note: 'Worker is from a different session'}`; several return `{worker_name, note: 'Worker instances found across multiple sessions', instances: [{session_id}...], count}`. Verified present in dev `0b041e95`.

## Ruling — keep it, do not revert

Operator ruling, 2026-12-08 (Infra 69): keep the count-only implementation, do **not** revert. Reverting would restore `current_task`, which leaks a foreign worker's prompt text — an F4 violation ("one workspace's authority must never reach another"). A cross-tenant leak is not knowingly reintroduced to save a ticket, and this ticket does not ask for it.

## Honest residual

Count-only is not yet the truth, and it still discloses.

1. **Existence and cardinality are still cross-workspace facts.** `count` and `session_id` still tell a caller that a same-named worker exists in another session, and how many. "How many strangers are over there" is not the caller's data.
2. **It still transcribes.** The method reads `_find_all_worker_threads` — a registry sweep — instead of a single state authority. That is the same defect class as `docs/DESIGN_NERVOUS_SYSTEM.md` §1.2: *"the real defect: transcription, not absence"*.

The sibling `ticket-bug-worker-stop-reset-unscoped-to-session.md` calls this report block **"the model answer"** for what `stop`/`reset` should do instead. That judgement is about destructiveness and it stands — `check` reads, it does not mutate. It is not a claim that count-only is finished: the model answer is still a transcription of another scope's state.

## Acceptance gate (the close condition)

Once `machine_state(scope)` exists (`docs/DESIGN_NERVOUS_SYSTEM.md` §5), `_action_check` reads it instead of transcribing. The test that closes this ticket:

- For a scope the caller does not own, **no foreign-derived key leaves the method — including `count` and `instances`** — while the answer stays truthful: the name's absence is reported as absence, not as a described foreign worker.
- Mutation that must turn the test red: **re-add any single foreign field** (e.g. `current_task`) and the test must fail.

## Sequencing warning

`running_workers` reports `current_task: null` for **exactly** the unscoped population, so the null-field bug currently *hides* the F18 leak: a `null` reads as "nothing to see" while the row carrying it is itself the cross-workspace disclosure. Scoping must be fixed **before** nulls. Fixing the nulls first would make the leak look benign without closing it — and would leave this read-side seam as the only remaining evidence of the same population.

## MUST NOT TOUCH

- The count-only branch (`note`/`session_id`/`count` shape) until the gate above is met. No interim "just add the status back" changes: each field restored is a leak restored.
- The two `note` strings — they are the only reason the residual disclosure is visible to the caller rather than silent.
- `_find_all_worker_threads`'s default name-only shape, and the compatibility note about one-argument wrappers and test doubles: `_action_check` depends on it, and so do `stop`/`reset` until that ticket lands.
