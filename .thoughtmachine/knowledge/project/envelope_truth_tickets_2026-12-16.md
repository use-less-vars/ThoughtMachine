---
tier: 2
title: Envelope-truth tickets - worker status, claims and waits
owner: infra
last_verified: 2026-12-16
verified_against: [tools/workspace/worker_thread.py, agent/agent.py, agent/state.py, agent/core/tool_executor.py]
expires_when: never
---

[MEASURED] Every line number below was read on branch docs/s2-m2-m3-d1 in tools/workspace/worker_thread.py; of the three field reports, (a) is contract and (b) and (c) are defects.

## a. `query` + `worker_query` "rejected" - contract, not a defect

[MEASURED] The worker description invites both spellings (worker_thread.py:8107-8112, 8132-8137, 8142-8149) and `_fold_query_into_context` (defined 8441) refuses only a CONFLICT - `Conflicting tasks: query=... but context['query']=...` raised at 8506-8512 (worker_query variant 8480-8487), caught into `{"error": ...}` at 8349-8352. Identical values are ACCEPTED (the guard is `if str(existing) != task`, 8506), so code and contract agree; the field report holds only when the two spellings differ.
[PLAN] No behaviour change. Reword the description at 8132-8149 to say the pair is rejected only when the two values disagree.

## b. `work_complete: true` beside a carried restriction - defect

[MEASURED] Telemetry carries `restriction_reason` (6942, read from `_turn_state.restriction_reason` at 6881) and `restriction_origin` (6943); the non-terminal rewrite branch 7014-7048 sets `producer_status_claim` 7037, `status="completed"` 7038 and `work_complete` 7039 = `str(_claim) in WORK_COMPLETE_CLAIMS`, which is frozenset({"final"}) at 2495. Nothing consults telemetry.restriction_reason, so `work_complete: true` is emitted alongside `restriction_reason: "token"`. A claim that is already terminal never enters that branch, so no `work_complete`/`producer_status_claim` is emitted at all. Agent side: agent.py:2582-2601; the restrictions are set at agent/state.py:336-339 (`token`), 401-403 (`timeout`), 496 (`turn`), and a follow-up is refused at agent/core/tool_executor.py:1277-1286.
[PLAN] Gate `work_complete` at 7039 on this turn's telemetry restriction_reason being None (emitting an explicit restriction-blocked completion warning otherwise), and emit `work_complete`/`producer_status_claim` on the already-terminal path too. The envelope (6957-6963) today warns about nothing.

## c. carried-restriction label and the ~120 s wait

[MEASURED] `_restriction_carried_in` is measured at 6574-6577 BEFORE the per-query clearing at 6578-6580 and is sticky per worker, so 6884-6888 labels ANY end-of-turn restriction `carried` and a fresh wall-hit in a later turn is mislabelled (measurement bug). The ~120 s is `def send_query(self, query: str, timeout: float = 120.0)` at 3248; action='query' derives its wait from the THREAD's spawn-time `_timeout_seconds` (10725-10728, fixed at spawn 2790-2808) and ignores the caller's `timeout_seconds` field (8172-8175); `_dispatch_budget` (8368-8377) is only stamped into the envelope (8415-8416). Bounds in play: DECLARED_CEILING=600 (thoughtmachine/timebudget.py:67), DEFAULT_REQUEST_SECONDS=300 (timeout_constants.py:28).
[PLAN] Re-measure the carried flag per turn (clear it when the previous turn ended unrestricted) and let action='query' honour `timeout_seconds`, bounded by DECLARED_CEILING.
