---
tier: 0
title: Lessons learned - the rule each past mistake bought
owner: housekeeping
last_verified: 2026-12-05
verified_against: []
expires_when: never
---

# Lessons Learned — index (2026-10-29)

Hot file. The full lesson log (2025-04-11 to 2026-10-29) was archived on
2026-10-29 to `personal/lessons_learned_archive_2026-10-29.md` (569,256 B,
2,671 lines, 393 `## ` headings). This file is the index and the live append
area; the archive is the source of truth. Do NOT rename or move either file:
`tools/knowledge_base.py` hard-codes `personal/lessons_learned.md`, and
`_mode_status` reads the first Current Status section from
`personal/task_tracker.md`.

**Pointer format.** `archive:LNNNN` = line NNNN of the lessons archive **as it
exists today**. A 4-line header was prepended during the restructure, so
**archive line = original line + 4**; every number below is already post-shift.
Re-check any pointer with `sed -n "NNNN,NNNN+6p"`.

> Older entries (63 of 120) archived verbatim to personal/lessons_learned_archive_2026-11-05.md. Do not rewrite those entries here.

## SUBSTRATE-AUDIT STANDARD: verify symbols against ASSIGNMENT sites, not grep hits

Promoted from a one-off finding to a standing rule after the S3b audit (engineer concurred; this is not a single bug, it is a class).

### The defect class: **ghost status / ghost symbol**
A name that appears in a comment, docstring, type stub, test, or design doc, and therefore reads as real, but is **never assigned** (for a status), **never called** (for a function), or **never constructed** (for a class) in production code.

Confirmed instance: worker status `stopped`. It appears in the declaration comment at `worker_runtime.py:1103`, so it looks like part of the vocabulary. It is **never assigned at any of the 16 status-assignment sites**. The real vocabulary is `ready, busy, paused, completed, error, detaching, detached, killed`. There is also no validation tuple anywhere, so nothing would have caught a predicate keyed on `stopped` — it would simply never fire, forever, silently.

Related instances found in the same audit:
- `WorkerRuntimeHandle(...)` — looks like production infrastructure; constructed **only** in `tests/test_worker_runtime_protocol.py` (3 sites).
- `resolve_runtime_mode` / `WORKER_RUNTIME_MODE_ENV` / `MODE_PROCESS` — look like the mode-routing surface; **zero production references** outside the runtime files themselves.

### The rule
Before citing any symbol in a brief, spec, predicate, or edit:

1. **Definitions are not evidence.** `grep -rn "symbol" --include=*.py` returning hits proves the name *exists*, not that it is *reachable or meaningful*.
2. **For a status/enum value:** grep for **assignments** (`= "value"`, `state =`, `.status =`), not for the string. A value with zero assignment sites is a ghost.
3. **For a function/class:** grep for **call sites outside `tests/`**. If every hit is a test, the thing is a test fixture that escaped into production vocabulary.
4. **For a config/env flag:** grep for **readers** and **writers** separately. A flag with a resolver and no readers outside its own module is not a feature, it is a placeholder.
5. **Comments and docstrings are the primary source of ghosts.** They are written when someone *intends* the vocabulary and never updated when the intent is dropped. Treat a name that appears only in prose as unverified.

### Why this is a substrate standard and not a gotcha
Ghost symbols are worse than missing symbols. A missing symbol fails loudly at import or call time. A ghost **type-checks, imports, lints, and runs**, and simply never matches, never fires, never routes. The failure is silent and unbounded in time. Every predicate, dispatch table, and state machine in this codebase should be read with this rule in hand.

### Corollary for brief-writing
If a brief's implementation plan names a symbol and step 3 above fails, the brief is describing work at stage N+1 wearing stage N clothes. Push it back to staging rather than letting a worker discover the absence mid-edit. (Three such briefs so far: S4-in-S2, S4-in-S2 again, S4-in-S3b. All caught pre-dispatch by audit, none by authoring care.)

## S3b dispatch: what worked, and two tooling defects hit live

### Verification pattern that earned its cost
S3b was dispatched as one long `query` (~465 s, 128 tool calls, 74 k tokens) and then **independently re-verified by a second worker** (spawn, 81 s, 64 calls) before commit. The second worker only ran greps + the pytest gate and reported raw output. That is the right split: the implementing worker is allowed to be optimistic; the verifier is not allowed to fix anything. Checks that actually caught risk:
- re-run the gate and confirm the exact pass count + exit code (not "tests pass"),
- `grep -n "skip\|xfail\|\.only"` on the new test files — a *grep exit 1* is the passing result,
- `grep -rn` the new constant to prove **one definition**, not a copy per module,
- `grep -n "^def \|^class "` to see definition order (a function may legally reference a later global; I wanted to *see* the order rather than assume it).

### TOOLING DEFECT 1 — `git_read` `diff` returns EMPTY for a single-element `file_path` list
`operation="diff"` with `file_path=["web_ui/backend/workspace_routes.py"]` returned **only the two trailer lines and no diff**, while `git status` showed the file as ` M`. The same call with a 2-element list worked, and with no `file_path` at all it worked. So: **single-element list ⇒ silently empty diff.** Silently, as in "looks like the file didn't change". That is a dangerous false negative for an agent whose whole verification story is "I read the diff". Workaround: omit `file_path` and read the whole diff, or pass ≥2 paths. Worth fixing in the tool.

### TOOLING DEFECT 2 — `spawn` reports `spawned: false` for a worker that ran
The `default2` spawn returned `"spawned": false, "status": "ready"` in the envelope while the worker had in fact executed all five checks and returned a full report (80.8 s, 64 tool calls). The content was correct; the envelope's `spawned` flag was simply wrong/false-negative. Don't infer "it didn't run" from that flag — read `content` and `telemetry`.

### Other measured notes
- `query` on a warm worker ran **465 s**; the earlier belief that ~454 s was the ceiling is fine but 600 s `timeout_seconds` did not trigger a soft timeout, so budget ~475 s of real work per query.
- The implementing worker still lost budget to path confusion: my brief said `tools/web_ui/backend/routers/workspace_routes.py`, the real file is `web_ui/backend/workspace_routes.py`. **Verify exact paths in the brief before dispatch** — same failure class as the ghost-symbol problem, one layer out.
- DockerCodeRunner's default timeout is 30 s, so any pytest invocation must pass `timeout=300` explicitly; the 5-file gate takes ~36 s.
- A worker will quietly retire *more* old tests than the brief names when behaviour changes: S3b retired **two** tests encoding the old "must be busy" rule (control + protocol), and only one was named in the brief. Ask explicitly: "list every existing test that encodes the contract you are changing."

### On scope discipline
Three consecutive briefs from the engineer pulled S4 work into an earlier stage; all three were caught pre-dispatch by auditing the tree, none by the brief being careful. The audit is the control, not the author's diligence. Cost of the audit: 104 s. Cost of not doing it: a worker editing toward a target that does not exist.

## S4 audit: the frame surface has no transport seam, and six brief claims are false

Audit of the engineer's S4 brief (`design-worker-runtime-process.md` §10) against the tree @ `32173f5a`. Read-only, 118 s. Verdict: **not clean — do not dispatch as written.**

### The architectural gap (brief does not mention it at all)
The brief says `_publish_event` / `_publish_global_event` / `_heartbeat_tick` / the status writer "must emit Event frames in process mode". **They cannot, and there is no "in process mode" branch to take.**

- `WorkerThread` has **zero transport capability**: greps for `_outbox|sendall|self._sock|FrameEmitter|encode_frame` in `worker_thread.py` → **zero hits**. `__init__` (972-990) has no socket/outbox/emitter/mode parameter.
- `_Outbox` (`worker_runtime_main.py:91`) lives **exclusively** in the child runtime; `put()` (113) is a non-blocking `queue.Queue.put` and the ONLY `sendall` is in its single writer thread (`_run`, 117-133). So the §4.6 single-writer guarantee is intact and emitting from a worker thread would be safe — but nothing hands the worker that queue.
- **No spawned-child signal exists** in `worker_thread.py`: zero hits for `os.environ|sys.argv|getenv|WORKER_RUNTIME_MODE_ENV|MODE_PROCESS|_runtime_mode`.

⇒ S4 must **first add the sink** (a `frame_sink` kwarg threaded through `_build_worker(factory, kwargs)` at `worker_runtime_main.py:444/458`, which passes opaque kwargs to `WorkerThread(**kwargs)`). Injection is cleaner than a mode flag: `if self._frame_sink is not None` *is* the mode test, and it needs no new global.
⇒ Likely **pre-existing** indirection worth checking before adding anything: `self._worker_bus_adapter` (1170, 2317, 2326, 2442-2445, 2565-2566) and the `emit_*` adapter methods (424/430/436/442/448/462). If events already funnel through those, the sink belongs in the adapter, not in `_publish_event`.

### Good news the brief did not know
`_write_status_file` (`worker_thread.py:3757`) is **ONE choke point** — a single def writing 10 keys atomically (tmp + `os.replace` under `FileLock`, 3779-3793) with **21 call sites** (1548, 1574, 1594, 1767, 1948, 2058, 2117, 2385, 2400, 2734, 2892, 2948, 3061, 3134, 3222, 3277, 3411, 3450, 3812, 3868, 6035/6060). So the brief's claim 3 ("writes status.json at many points") is right about the *call sites* but wrong about the *implementation*: hooking it is a ~20-line job, **not** a refactor of 21 sites.

### False claims (quote these)
1. **`worker_bus` does not exist.** Only the log tag `'pipeline.worker_bus'`, `_worker_bus_adapter`, `EventLogger.attach_worker_bus`, and `bridge._worker_bus_subs`. The real per-worker bus registry is `WorkerRegistry._worker_event_bus_registry` (`worker_registry.py:62`) via `register_event_bus`/`unregister_event_bus`/`get_event_bus`/`get_event_buses_for_session` (151/158/165/172). `bridge.py` (`web_ui/backend/bridge.py`) already discovers buses through `get_event_buses_for_session` (800-801) and `_worker_bus_is_stale` → `get_worker_event_bus` (765-788) — so "bridge needs no change" is **achievable, with the right names**.
2. **`paused_manually` is not a `WorkerThread` attribute.** Derived from `_manual_only_pause` by design (`worker_runtime.py:338-340`, used at 357).
3. **`_heartbeat_tick` does NOT write `status.json`.** It publishes to the *global* bus only, interval-gated on `HEARTBEAT_INTERVAL_S` (30 s), and its docstring says file writes are the other machinery's job. So claim 2's premise is wrong.
4. **`status` vs `runtime_status`.** The status file key is `runtime_status` (`worker_thread.py:3768`); the `WorkerState` frame field is `status` (`protocol:508`). The protocol docstring's "field names match status.json verbatim" is only 3/4 true.
5. **`Heartbeat` frame has no `current_task`** — fields are `at, status, current_context_tokens, max_context_tokens` (protocol:486-489).
6. **`_heartbeat_age` is not one function — there are three staleness implementations**: `worker_thread._heartbeat_summary` (5204, `HEARTBEAT_STALE_AFTER_S`), `worker_manager._heartbeat_age` (336, reads `last_heartbeat` then `_last_heartbeat_monotonic`), `worker_lifecycle._heartbeat_age` (130, own dict, `_is_stale` 143/`_is_hung` 148). ⚠️ The first two take a *thread object* — the supervisor has no local thread in process mode, so **process mode needs its own clock owner**. This is a design decision, not a code edit.

### Confirmed TRUE
Protocol `Event` (protocol:457), `Heartbeat` (471), `WorkerState` (493) all exist, all `@dataclass(frozen=True)`. **`Event` frames have zero production construction sites** (only `threading.Event()`/`asyncio.Event()`/`BaseEvent(`) — claim C2 holds. `WorkerRuntimeHandle.state()` process-mode really does `raise NotImplementedError` (347, message points at §10). `CANCEL_TERMINAL_STATUSES` still `frozenset({"killed","detached","error","completed"})` at `worker_runtime.py:85-86`. `web_ui/backend/event_forwarder.py` **does exist** (but not under `tools/workspace/`).

### Method note
The audit worker lost the verbatim text of five claims (C1/C3/C4/C5/C7) to context summarisation and said so instead of guessing — correct behaviour, but it means **long numbered claim lists should be re-supplied in a second batch**, or the audit should be split so no single query carries more claims than survive a summarisation. Ask for "the FALSE list" explicitly and early, not at the end.

## Substrate-Audit Standard

## Live tooling / orchestration problems observed (reported to engineer)

Session where S5-A was committed (`w8/p3s5` @ `a7adf6af`). These are defects in the
agent/worker harness, not in the product code, and each one cost real time.

1. **`Worker(action="spawn")` without an explicit `worker_name` errors.**
   The tool prompt states the default worker is used when no name is given, but the
   schema/call fails without one. Prompt and schema disagree. Workaround: always pass
   `worker_name="default"` explicitly.

2. **Spawn with `force=True` returned `spawned:false` / `status: busy` and my dispatch
   never reached its target.** Worse: worker `default2` was found holding a FOREIGN
   context ("D3+D4 per-worker EventBus registry") from another assignment under the
   same session_id. Instance-level dispatch appears to alias/misroute between workers.
   Lesson: never trust that the context you get back is the one you sent; verify with a
   known-answer probe (ask the worker to echo a unique nonce) before relying on output.

3. **`action="stop"` detached a worker while a pytest run was in flight**; the in-flight
   result was lost, and the detached instance still occupied instance 1, blocking a
   clean respawn. Detach is not free even though it is "recoverable": it can eat a
   pending result.

4. **Calling timeout ceiling is ~420s regardless of `timeout_seconds`.** Passing
   `timeout_seconds=900` still soft-killed a coding worker at 374s mid-task. Budget
   sub-tasks at well under 300s of worker wall clock, and check
   `elapsed_seconds >= timeout_seconds` on every envelope to spot soft timeouts.

5. **Running the whole `tests/` directory HANGS with no protection** (no pytest-timeout
   plugin). Two workers were destroyed on it. Always enumerate named test files
   explicitly; never `pytest tests/`.

6. Minor git-tool ergonomics: `git_read diff` requires >=2 paths; `show_file` cannot
   read untracked files and ignores line ranges on large files; `branch_create` does
   not move HEAD (a separate `checkout` is required); `WorkingDocument create` ignores a
   supplied `doc_id` and `read` returns nothing without an explicit `section=`.

## Reproducing macOS-class path bugs on Linux + reading CI reds correctly (macOS CI red on w8/p3s6b / PR #281)

1. **TMPDIR-symlink trick (reusable):** macOS runners hand out `/var/folders/...` which is itself a symlink to `/private/var/folders/...`, so `realpath() != abspath()`. Reproduce that class on Linux in one line:
   `mkdir -p /tmp/tmreal && ln -sfn /tmp/tmreal /tmp/tmlink`
   then run the test with `TMPDIR=/tmp/tmlink`. Identical failures/warnings to the macOS CI log. Plain `TMPDIR` passes — proving the bug is symlink-shaped, not logic-shaped.

2. **`str(AttributeError(name))` on a pydantic v2 model renders as the BARE name, no quotes.** `ModelMetaclass.__getattr__` raises `AttributeError(name)`, so a log line reading `Could not backfill ... from_agent_config` looks exactly like an arbitrary "config source" label. Do not be fooled by swallowed-exception log text: grep the called method and confirm it exists. `SessionConfig` (pydantic v2) only has `from_factory` / `to_agent_config` — `from_agent_config` does not exist anywhere in the repo, so `web_ui/backend/bridge.py:2592` and `agent/presenter/session_lifecycle.py:105` are dead/unguarded calls respectively. A blanket `except Exception` mislabelled the regression as a registry failure.

3. **Read the job name for "(advisory)" and the workflow's `runs-on:` BEFORE believing a red check is a merge blocker.** `platform-matrix.yml` → `macos-suite` (job display name literally `macOS - full test suite (advisory)`) carries `continue-on-error: true` — it cannot fail the workflow. `python-version-matrix.yml` has no macOS runner at all. Verify the workflow/runner/Python version from the log itself rather than trusting the reporter's framing; here the report said "Py 3.12 / 1 failure" while the log said "Python 3.14.10 / 3 failed".

4. **Frozen caches break fallbacks:** `_build_workspace_id_cache` early-returns `if _workspace_id_cache:`, so a just-registered workspace is permanently absent, and the fallback path (`registry.resolve_by_root`) compares a `realpath(abspath())` query against abspath-only-normalised stored roots → mismatch → `None`. When a lookup "sometimes" returns None, check whether one side normalises more aggressively than the other.

## Post-restart smoke probe: thread→process worker migration (runtime f4324ecf, dev)

First worker call after the migration to process-based workers succeeded and was FAST/normal:
- `Worker(action="spawn", force=True, timeout_seconds=90)`, trivial 4-command probe → `status: final`, `confidence: high`, **18.6 s**, 4 tool calls, 18 095 tokens, `timeout_triggered: false`. No degradation, no heartbeat freeze, no `meta.blocked_by`. So the process model is healthy on a canary.

Environment facts observed (useful and non-obvious):
- Worker container reports **Python 3.12.15** and `pwd = /workspace`. CI's macOS job ran **3.14.10** — local/container runs therefore CANNOT catch 3.14-only failures. Keep that in mind before declaring "passes locally".
- `/workspace/.git` inside the worker container is a **0-byte regular FILE** (not a directory, not a valid `gitdir:` worktree pointer). So the container workspace is effectively git-less by construction: no git binary, no usable repo metadata. Never trust worker-quoted repo state; all git archaeology stays with the orchestrator's `git_read`/`git_write` tools (which report `execution_mode: containerized` and DO work — they clearly use a different container than the worker's shell).
- `CheckSystem(runtime_state)`: `worker_limits` all `null` (`max_workers_per_session`, `worker_timeout_seconds`, `worker_max_retries`) → no enforced caps visible from the agent side; `enabled_tools_count: 0` even though tools are clearly working, so don't read that field as "no tools"; `session_sandbox_status: stopped`, `container_status: stopped` even though a containerized command then ran fine → **both statuses are reported before lazy start, not a fault indicator.**
- Effective perms at restart: filesystem `write`, container true, git `write_on_feature_branch`, network/host_bash/ci/mcp/credential/visual all `banned`.

## Epoch fencing landed (S7a-1) — patterns worth reusing

**1. "Fail open on TYPE, never on ORDER."** When threading a version/epoch through an existing API, coerce at ONE choke point (the registry), not at 10 call sites: `_coerce_epoch = epoch if isinstance(epoch, int) and not isinstance(epoch, bool) else None`. Mocked objects are everywhere in tests; their `_generation` is a `MagicMock` and it silently reaches int comparisons. One helper beat ten `isinstance` guards.

**2. Coercion at the choke point does NOT cover RAW writes to the same data.** Worker_thread's spawn path wrote straight into `_worker_epochs` (bypassing `register_worker`, because calling it would deadlock on a non-reentrant lock), so the MagicMock slipped past `_coerce_epoch` and poisoned the shared singleton map — causing 3 test failures that PASSED individually (ordering-dependent, because the poison persisted between tests). Lesson: whenever a guard lives in a method, audit every path that touches the underlying state directly. Symptom of a poisoned singleton map = "passes alone, fails in module order".

**3. Exact-match CAS on a pop is nearly right, but misses self-ownership.** If an incarnation's own generation is re-allocated upward mid-life, an exact-match pop refuses and the entity leaks its own entry. `stored <= epoch` (refuse only when `stored > epoch`) is both safe (records are monotone, so only a strictly newer owner can look newer) and tolerant. ALSO: raise the record on a successful pop to `max(stored, epoch)` — otherwise `register(e=5) -> unregister(e=7) -> register(e=6)` re-admits the stale writer.

**4. Mutation-check wiring tests.** A test that asserts "the production call passes an epoch" is worthless if a future refactor drops the kwarg and the test still passes. Prove deletion-provability: apply the mutation in a single shell invocation with a `trap` restore, watch the test FAIL, then confirm the file is byte-identical (`git diff`). Turns a claim into evidence, costs ~1 min.

**5. Test doubles are the real compatibility surface of a Registry API.** Adding one additive keyword-only arg broke 11 tests across 4 modules purely via local `_FakeRegistry` classes. Budget for this: grep `tests/` for the method names BEFORE changing the signature so the blast radius is known up front.

## Tooling complaints (live)
- `git_write` has no `branch_delete` — cannot clean up dead branches; must ask the engineer.
- `git_read` has no `diff_stat` / `--stat` operation, so getting a commit's file-by-file line counts needs a full `diff` read (expensive on multi-file commits).
- Worker container: `git` is absent (exit 127) AND `/workspace/.git` is a 0-byte file, so a worker can never verify repo state or produce its own diff. All git is on me. A worker asking to "check `git diff`" will fail confusingly.
- `DockerCodeRunner` default timeout is 30 s — a normal pytest module run exceeds it; every test ask needs an explicit large timeout.
- `FileSearchTool` refuses repo-wide search and renders matched phrases in bold, which the worker then copied verbatim into `ApplyEdits` find-strings (needed two retries). Cosmetic but wastes a turn.
- `ReadFile` ignores line ranges on large files; `sed -n` is the only reliable window.

## Live tooling fault: `Worker(spawn)` returned an empty envelope ("Unknown error") on a healthy worker (2026-11-03, S7a-2)

**Symptom.** `Worker(action="spawn", force=True, timeout_seconds=600, purpose=coding, context={query, briefing})` on the default worker returned `{"content": "Unknown error", "status": "error", "confidence": null, "meta": null, "telemetry": {"elapsed_seconds": 151.3, "tool_call_count": 4, "token_usage": 80108}}`. No `timeout_triggered`, elapsed 151 s against a 600 s budget, so this was NOT a soft or hard timeout.

**The worker was fine.** `Worker(action="check")` immediately after: `status: ready`, `alive: true`, `error: null`, `last_heartbeat_age_s: 0.5`, `conversation_length: 127`, 80 108/128 000 context tokens. A follow-up `query` answered in 3.9 s and confirmed **nothing had been applied** — it was mid-probe (4 read-only `sed`/`grep` calls) when the dispatch died.

**So the failure is in the dispatch/reply path, not in the worker or the task.** Two concrete observations for whoever owns the worker plumbing:
1. The reply envelope was dropped or unparseable while the worker kept its full context and its liveness. **My task state survived; only the answer did.** Nothing about `force=True`, `purpose`, `style` or the timeout value looked implicated — the one unusual input was a very large `context` (query + briefing ≈ 9 KB of text).
2. The recovery `query` came back with a **doubly-encoded envelope**: the tool's `response` field held a JSON *string* `{"content": "...", "status": null, "confidence": null, "meta": null, "telemetry": {...}}` — i.e. `status`/`confidence`/`meta` were `null` inside the inner document rather than the `final`/`high` the outer call would normally report, and `query_id` appeared at the inner level. Two different serialisation paths for the same envelope shape, and the spawn path's one can evidently emit a null body.

**What saved the work.** Treating the error envelope as "unknown, not failed": `check` then `query` (the worker's context is not lost on a failed dispatch), then re-issuing the *continuation* rather than a fresh spawn. A fresh `spawn` would have thrown away 80 k tokens of probe work.

**Operational rule now in force.** After any non-`final` spawn envelope: `action="check"` first (is it alive? how much context?), then `action="query"` asking for *state only, in under 250 words, do not restart* — never re-spawn before establishing whether edits were applied.

## S7a-3 slice: orchestrating a worker through summarisation + soft timeout (commit 8e68447b)

**The failure that mattered:** I handed the worker a ~4 KB spec inline. It received it, then its own context summarisation pruned it, and it continued with only the *constraints* left — the spec itself was gone. It then had to reconstruct intent, which is exactly where unrequested design decisions appear. Fix that worked: pin the canonical spec as a section in a `WorkingDocument` and send the worker only a short pointer + the 3-4 rulings it must obey. This also survived a mid-task soft timeout, because the spec lived outside the worker's context entirely. **Pattern to reuse: spec in the doc, rulings in the briefing, evidence in the response.**

**Soft timeout:** one worker hit ~568 s against a 600 s budget, reported progress honestly on the way out, lost nothing. Detect it by `elapsed_seconds` ~= budget rather than `timeout_triggered` (that stays false for soft timeouts). Chunk by *verifiable unit* (one file + its tests), not by "half the feature".

**Reviewing a worker's own deltas:** the worker volunteered 5 deltas from spec. Three were sound and I sanctioned them; one (`test_worker_runtime_seam.py`: replacing a `registered_handles: 0` world-state literal with an agreement check) needed an explicit ruling *plus* an explicit prohibition of the obvious alternative (unregister on every exit), because the alternative would have looked like a leak fix while silently breaking parked-worker resume. **When you rule on option A, name the rejected option and why — otherwise the worker re-derives it later and "fixes" it.**

**Source-grep tests:** the worker's "pin the spawn site" test greps `_action_spawn`'s source because a real spawn needs an agent definition, vault and LLM turn. Accepted as a *tripwire* (fails loudly when the pinned lines move) rather than a behavioural guarantee. Cheap and honest when the docstring says which it is; unacceptable when it masquerades as behaviour.

**Verification order that caught things:** read non-test diffs before test diffs (they carry the risk); re-`md5sum` the tree *after* mutation-restore but *before* commit (cheap 10 s worker task, proves the tree matches the tested bytes); then commit. Do not trust "restored, md5 identical" without re-checking when mutations happened mid-session.

### Tooling faults hit this session (engineer-visible)
- `Worker(action="spawn")` **requires `worker_name`** — the tool description says it defaults to the default worker; it does not. Costs a wasted call and a confusing error, and it contradicts the docs.
- `query` envelopes arrive **doubly encoded** (`response` is a JSON *string*), so consumers must parse twice.
- `git_read show_file` silently ignores `line_start`/`line_end`.
- No `branch_delete`, no `diff --stat` in `git_read`, so the agent must ask a worker for md5/stat facts the tool could report itself.
- One spawn returned `{"content": "Unknown error"}` on a healthy worker; recovery was `check` -> state-only `query` -> continue on the same instance.
- `.worktrees/` mirrors pollute every grep (use `--exclude-dir=.worktrees`); `ReadFile` ignores line ranges, so `sed -n` is the only way to read a slice.

## S7b session — live tooling problems (for engineers)

1. **`Worker(action="query")` returns `status: null` and `confidence: null`** in its envelope, while `action="spawn"` populates both. The documented triage rule ("check `status`; check `confidence`; treat `elapsed_seconds >= timeout_seconds` as a soft-timeout") is therefore unusable on follow-up queries — the exact call where I most want to know whether the worker finished or was cut off. Please populate both on `query`, or document that query envelopes never carry them.
2. **`host_bash` unavailable to the worker** ("Tool requires host_bash:allow"). Every test run goes through `DockerCodeRunner`, ~8s of container overhead per invocation, so workers batch everything into one giant shell line and lose cheap iteration. Not blocking, but it distorts worker strategy and inflates `tool_call_count`.
3. **`elapsed_seconds` can exceed the `timeout_seconds` I set without `timeout_triggered: true`** (565.5s against a 540s budget, with a fully coherent final report and verified checksums). Either the soft-timeout fires late or the budget is advisory. I now treat "coherent report + matching md5s + matching suite counts" as the real signal, but the field is not trustworthy as a cutoff.
4. **`tool_call_count` accumulates across `spawn` + subsequent `query` calls** (334 → 340 → 344) instead of being per-call, so it cannot judge whether a single dispatch flailed.
5. **No search/grep or read-range primitive on the orchestrator side**, and `git_read cat_file` returns a whole file. Vetting two functions inside a 790-line module meant either reading all 790 lines or asking the worker to paste them — i.e. asking the party under review for the evidence. A grep/read-range tool for the orchestrator would materially improve review quality.

## Lesson: the orchestrator cannot review what it cannot read

I verified the most safety-critical property of S7b-2b (`clear_inflight` refusing a foreign record instead of unlinking it) only by asking the worker to paste the source. That is circular; it happened to be honest and consistent with the checksums, but the fallback should not be "trust the worker". Mitigation actually used: cross-check the worker's claims against signals it cannot fake cheaply — md5 + line-count stability across turns, a re-run suite count that must match the previously reported count, and reading the diff myself where the file is tracked and the diff is small.

## Lesson: fail-closed primitives make a write point safe by construction

Because `clear_inflight` and `write_inflight` are both fence-aware and refuse rather than displace, the S7b-2b write points inherit safety without any logic of their own: an incarnation that could not claim the directory at turn start is also refused at the park and at the clear, so it can never erase a successor's evidence. Worth designing for: put the safety in the primitive, so every future call site is safe by default rather than by discipline.

## Silent envelopes from Worker spawn/query (seen twice, S7b-3)

On long dispatches the `Worker` envelope can come back ABSENT or with `status: null` while the worker is perfectly healthy. `spawn` reported "did not respond within 660.0s (last heartbeat 339s ago)" and `action=query` hit the same wall twice — yet in every case the worker had ALREADY finished and written its files to disk; a follow-up short query on the same instance answered in 15s ("DONE").

**Act on it:** never conclude "the worker failed" from a missing envelope. Check the WORKSPACE first (`git_read status`, file mtimes, `git_read diff`). Then re-ask with a tiny status-only query (<=15 lines: "paste md5s and test counts") before re-spawning. Re-spawning `force=True` while the old instance is mid-write risks a half-written file. Also, `status: null` / `confidence: null` happens on *spawn* too, not just query — so `status` is uninformative in both directions and evidence must come from the workspace.

**Budget:** `elapsed_seconds` 410.6 against a 420s timeout is one breadth-run from a soft timeout. A `-k worker` breadth run alone costs ~323s; budget ~2x that when a brief includes one, or split "implement" and "verify" into separate dispatches (a pure measurement brief needs only ~5 tool calls).

## `git_read blame` is the read-range workaround (no grep, no sed)

I have no grep and `cat_file` returns whole files (worker_thread.py is 6869 lines). But `blame` accepts `line_start`/`line_end` and prints `<sha> (<author> <date> <lineno>) <source line>` — so it doubles as **the only way to read an arbitrary line range**. Use it to verify a specific claim by line number (this caught real behaviour at 5145 and 5215-5235 in one call each). Cost: ~1 line of output per source line, so read 15-70 lines, not 700. Complain to the engineer: a plain `read_range` would remove this hack.

**Corollary:** `git_read diff <file>` on an `AM`-status file shows working-tree-vs-index, i.e. ONLY what changed since I staged — the cheapest way to review a delta after a silent dispatch.

## S7c phase A: independent verification caught a false invariant (2026-11-04)

**The lesson, in one line:** a worker's report of its own safety invariant is not evidence of that invariant. Verify the claim, not the summary.

The implementer reported "announce-only, nothing in the tree can terminate anything" and shipped a plausible guard test (source-level AST scan for `kill`/`cancel`/`terminate_*` verbs). A fresh verifier worker traced the *call graph* instead of the verbs and found the invariant false: `check_stale_transitions()` publishes `worker_timeout` on the **global** event bus (`worker_lifecycle.py:255`), `EventBus.publish` is *synchronous* (`agent/events.py:486`), and `worker_thread`'s own lifecycle observer subscribes to that type with `stale_callback=_on_worker_stale`, which calls `terminate_executions()` / `terminate_all()`. So driving the shared scan from a background thread would have terminated in-flight executions of any worker silent >600s — precisely the hazard the phase split existed to avoid.

Why the guard test missed it: it injected a fake observer, so the real `check_stale_transitions() -> bus -> _on_worker_stale` chain was never exercised; the verb list also omitted `pause`/`stop`, and string dispatch (`getattr(handle, "kill")`) would have passed it. Fix: give the announce observer a private `EventBus()` + `stale_callback=None`, closing both the direct edge and the *published* edge. Lesson for future slices: **in a codebase with a synchronous global event bus, "this thread calls no terminating function" is not the invariant. The invariant is "nothing this thread publishes can reach a terminating subscriber."** Any background thread that drives a publisher needs its own bus.

Second defect the implementer missed and the verifier caught: dedupe bookkeeping that only ever grew (keys of departed workers leaked; a worker that vanished while announced and returned stale was silenced for the process lifetime, because `age is None` skipped the re-arm). Class of bug worth grepping for: **"seen-once" sets must be pruned against the live population each tick**, not only mutated on the happy path.

### Tooling win: staging is the agent's only read path to new files
The agent has no file-read tool and `git_read show_file`/`cat_file` need a committed ref, so a *new untracked* file was unreadable — previously solved by making the worker echo content back (34k–69k tokens per review round). Discovered this session: `git_write stage` the file, then `git_read diff_cached` with a single `file_path` prints it as an all-`+` diff. Read a 441-line new module for ~6k tokens, verified the fix myself, *then* committed. Do this instead of asking a worker to quote its own code — the whole point is to read it without the worker as intermediary. (Note: `show_file` rejects `:` in ref, so `:0` index syntax is unavailable; `diff_cached` is the way.)

### Other observations
- Implementer instance economics: implement → verifier (fresh, 69k) → fix on the *verifier's* instance (it already held the analysis; 54k total). Re-querying the instance that found the bug is far cheaper than briefing a fresh one, and the fix stayed narrowly scoped. Watch the 65k warn / 85k critical thresholds; a fix round on an instance at ~70k is fine, a full re-review is not.
- Spawn window is ~450s; a 6-question review with two pytest runs took 215s, a 5-part fix with tests took 351s. Both fit, but multi-part fixes at 350s+ are the edge.
- Workers still cannot run `git` (no binary) and `host_bash` is banned. Always verify branch state yourself with `git_read status`. Also: a worker will happily report pytest summary lines from *piped* runs; ask for unpiped runs explicitly, and this instance self-reported that it had piped, then re-ran correctly — asking for deviations explicitly is what surfaced that.


## Live tooling friction — gen57, S7c session (reported, not worked around silently)

These cost real tokens/time this session and are worth fixing in the harness.

1. **`Worker(action="query")` demands `worker_name` explicitly**, while `spawn` defaults it. The first query of a session therefore fails with `worker_name is required for action 'query'` and burns a turn; discover the name via `CheckSystem running_workers` first, or default it like `spawn` does.

2. **A hard-timeout worker is still alive and queryable, but nothing says so.** A 480s ladder task returned `timeout_triggered: true` with zero content; the file work survived on disk. Recovery path that worked: `CheckSystem running_workers` → the instance read `status: ready, current_task: null` → `action="query"` the same instance for a status report. Do NOT re-spawn (loses context, risks duplicate file edits). Suggested: have the timeout envelope state whether the instance is still queryable, and say that partial file work survives.

3. **`git_read diff_cached` has no line-range or context filter.** Verifying a 3-line delta inside a large staged file costs a full re-read (~9k tokens each time). `show_file` rejects `:` in `ref`, so `` :0:file `` index syntax is unavailable — there is currently no cheap way to see "just the hunks that changed since I last looked". A `since=`/`paths=`-style filter, or accepting a revision for `show_file`, would pay for itself immediately.

4. **Workers report host absolute paths.** An instance answered with `/home/jojo/PycharmProjects/ThoughtMachine-dev/.thoughtmachine/...`, which the agent cannot use (agent tools are workspace-relative and cannot leave the workspace). Always ask workers for workspace-relative paths.

5. **KB domain naming is not the file path.** `personal/bugs_and_fixes.md` is addressed as domain `bugs_and_fixes`; `domain="personal/bugs_and_fixes"` errors out. And the agent-side KB surface has no prepend/rename/"insert at top" mode and cannot write arbitrary paths, so **KB file surgery (headers, splits) must be delegated to a worker** — the agent can only append/update a section.

6. **Splitting a KB domain needs a "does this break the tool" check first.** `bugs_and_fixes` had already been split once (entries moved to `archive_bugs_a.md` / `archive_bugs_b.md`), and the domain filename must stay put for the KB tool to resolve it. A warning header at the top of the oversized file was the right-sized fix; a second split would have fragmented the history across four files for no resolution gain.


## Pause looks exactly like "stale" to the watchdog (S7c interaction, noted for gen58)

Live finding at the end of S7: the operator's pause test explains a mystery from this session — a worker task "hard-timed-out" at 480s with no report, and the worker's own reasoning showed *"only Respond available"*. It was not hung: it had been **paused**, which restricts its tool set to `Respond` and stops the work loop.

Why this matters for S7c: a paused worker emits no turn-loop activity, so after `WORKER_STALE_ANNOUNCE_AFTER_S` (90s) it will be announced as stale. What the ladder then does is correct but only by two independent accidents, both worth knowing:

1. `paused` is a real shipped status and is NOT in `_WORKING_STATUSES` (`{"busy"}`), so `_turn_stopped()` returns True → a cancel is judged coopoperated → **the ladder stops without killing**. Safe direction.
2. The ping is answered from the child's frame pump, not the work loop, so a paused-but-alive worker answers and the episode aborts at rung 1 regardless.

Open question for W10/gen58: is a paused worker *supposed* to be announced as stale at all? Announce-only noise every 90s on an operator-paused worker is a UX wart. Consider excluding `paused` from the announce predicate rather than relying on the ladder never reaching a decision.


## LIVE tooling problems hit while working (Gen 58 onboarding session) — for the engineers

Recording these because each one cost real time or nearly produced a wrong answer. None are fatal; two are actively dangerous because they fail *silently and plausibly*.

**1. `git_read` `log` silently ignores the `commit`/ref argument — DANGEROUS.**
I called `operation="log", commit="origin/feat/c2-worker-blueprint-config", max_count=10` and got back the log of `w8/p3s7c` (d641131a, 67220390, 01ff586e, fec9c099…). `rev_parse` on the same ref correctly returned `4cb24ddf`. So `log` did not resolve the ref I gave it and returned *some other branch's* history with no error and no warning. I only caught it because two different refs returned byte-identical logs, which is impossible. Had I trusted it I would have reported "the blueprint branch contains S7c-1/2/3" — completely wrong, and it would have derailed a W9 planning decision. **Fix needed: `log` must fail loudly on an unresolvable/unrecognised ref instead of falling back.**

**2. `for_each_ref` with `pattern` returns the ENTIRE ref list.**
Passed `pattern="c2-worker-blueprint"` expecting one line; got ~250 refs (all heads, remotes, tags, even `refs/stash`). The pattern appears to be unmatched-or-ignored, so it degrades to a full dump. Costs a large slice of context for one line of information. Same family of bug as #1: the filter argument is accepted and then not applied.

**3. Workers cannot determine the branch they are on.**
A worker reported its tree as "branch w8/p3s5" when HEAD was actually `w8/p3s7c`. It ran no git (no git binary, and `.git` is a **0-byte file** in the container, not a directory), so this was an inference from some other signal (config/env) and it was wrong. Consequence: never ask a worker "what branch is this?" and never let a worker's branch claim gate a decision. Branch facts must come from the agent's `git_read` tools. The *content* findings were still accurate — the line numbers matched the real w8/p3s7c tree — so a wrong branch label is a label problem, not a fabricated-reading problem.

**4. Frontend tests fail in this container without a TMPDIR redirect.**
`npx vitest run` dies with `ENOENT: mkdir '/var/tmp/<hash>/ssr'` — `/var/tmp` is not writable in the sandbox. Workaround that worked: `TMPDIR=/workspace/.tmptest npx vitest run …`. Worth seeding into the container or the worker prompt, because the naive run looks like a test/env failure rather than a path-permission one, and a worker that trusts it will wrongly report "tests are broken".

**5. The agent has no shell, no `gh`, and no network.**
Asked to run `gh run list --branch … --json status,conclusion`, I simply cannot: there is no generic command execution in my tool surface (no bash/grep/find), only structured `git_read`/`git_write` plus a worker that executes inside a container. Every "just run this and paste the output" request to an agent is really "reimplement it in structured tools + N worker round-trips". Reading CI status, counting lines, grepping symbols: all of it had to be rebuilt piecemeal, and each worker dispatch costs 100–300 seconds. **A read-only shell tool with an allowlist would remove most of this overhead.**

**6. `git diff --stat` is not exposed.**
`git_read diff` returns full patches only; there is no way to get change *sizes* without either a huge diff dump or inferring from `show`. Requesting "diff --stat dev...HEAD" (a completely reasonable ask) is not actually satisfiable through the tool surface.

**7. Worker says it ran `git status`, but there is no git binary.**
The frontend worker’s report included “`git status --porcelain` shows exactly the two intended files”. There is no git in the container. It may be re-deriving status from filesystem/tool state and describing it as git, or hallucinating the command. I verified independently with `git_read status` (correct — exactly 2 modified files). Lesson: a worker's *method* claims are not evidence; verify the *result* with an independent tool. This is cheap to do and I would not trust a commit decision without it.

**8. (minor) Two worker definitions exist (`default`, `default2`) — real parallelism works.**
Spawning both in one tool block ran them genuinely concurrently (132s and 235s, overlapping), which is much better than sequential. Worth knowing, since `spawn` blocks and can look serial-only. Only `default` showed `spawned: false` vs `default2` `spawned: true` in the envelope for reasons I could not determine, yet both executed fine.

## LIVE tooling problems

## Live tooling problems (agent-reported)

## 2026-11-06 — ## Reviewing a worker's "tests passed" claim (log-spam fix, ...

## Reviewing a worker's "tests passed" claim (log-spam fix, commit aeaf1de6)
Three cheap gates that caught real risk and cost ~3 min total:
1. **Vacuous-test check on monkeypatched module globals.** A test that patches `agent.events.global_event_bus` proves nothing if the code under test did `from agent.events import global_event_bus` at module import (bound name). Ask the worker for the *import lines with line numbers*, not a yes/no. Here `_emit_event` imports inside the function body (controller/__init__.py:597), so the patch is live — but this was unknowable from the diff alone, because the diff only showed the lines *below* the import.
2. **`except Exception: pass` around the patched call** means any "it didn't raise" assertion is guaranteed green. Insist tests assert on the fake's *recorded calls*.
3. **Reader sweep before a persistence-format change.** Changing what gets written is only safe if you know who reads it. Worker enumerated both sinks' readers: `event_log.jsonl` → one generic tailer (`tools/workspace/check_system.py:1088`), `session.log` → `agent/cli/logs.py`; both duck-typed on `event_type`/`event`/`level`/`session_id`. Also learned `thoughtmachine/container_record/api.py:read_event_log` is a *different* store despite the identical name — don't confuse them.
Plus: the targeted `pytest tests/ -k "event or lifecycle or stream or controller or session_log"` covering 582 tests in 40 s was a much better gate than the 15-test file alone, and far cheaper than a full suite.

## 2026-11-06 — ## A log line that contradicts the return value is the cheap...

## A log line that contradicts the return value is the cheapest bug signal there is (gen19, c0142021 follow-up)

CI pasted three red tests in `tests/test_worker_workspace_resolution.py`. Every
one of them carried the SAME `Captured log call` block: the cross-wiring
WARNING *did* fire saying "Using the path-derived id 'fierce-owl-43'" — while
the assertion showed the method returned/dispatched `'gentle-wolf-72'`.
Warning fires, wrong value comes back ⇒ the divergence is *inside* the
function, between the log statement and the return, not in the caller wiring.
That single observation collapsed a 3-failure investigation to one 28-line
block, and the actual defect was `return registry_id or path_id` in the
fall-through right after the warning (commit c0142021 inverted the precedence
its own docstring promises).

Three transferable rules:
1. **Read the captured log, not just the assertion diff.** A traceback tells
   you the wrong value; the captured-log block tells you how far the code got.
   "Log says the fix happened, value says it didn't" localises the bug to the
   statements between them.
2. **Check the fall-through of every probe/decision rewrite.** A "prefer X
   when the probe is informative" patch is only as good as its inconclusive
   branch. Here the new sidecar probe was correct in its two decisive branches
   and inverted in the third — and the third is the only branch tests and
   unprovisioned sessions ever take, so the patch was a no-op-to-regression
   everywhere except production-with-a-provisioned-sidecar.
3. **Re-verify the hypothesis against the ACTUAL checkout before theorising.**
   I initially reasoned the red run must be from a branch lacking the fix
   (unpushed local commit, my branch predates it). One `rev_parse --abbrev-ref`
   + one test run showed the repo had been switched to `fix/worker-sidecar-final`
   whose HEAD *was* the suspect commit, red on its own. Cheap check, saved a
   wrong report. `git_read rev_parse(abbrev=True)` prints the current branch and
   costs ~15 tokens.


## 2026-11-06 — ## 2026-11-06 — Gen 60 handoff: the tooling that cost us tim...

## 2026-11-06 — Gen 60 handoff: the tooling that cost us time, and the process failure behind it

### Tooling failures (all observed by me, live, this generation; none fixed)
1. **`git_read show_file` ignores `line_start`/`line_end`.** Ask for lines 6000-6100 of `server.py`, get ~10k tokens starting at line 1. For an agent whose whole job is reading big files under a token cap, this is the single most damaging defect — it makes surgical reading impossible, so agents either burn context or read nothing. **Fix first.** `git_read log` also ignores `format`, and `git_read status` returns an empty body on a clean tree (indistinguishable from a tool failure — a `clean` line would cost nothing).
2. **No `git rebase` / `cherry-pick` verb in `git_write`.** Verbs are branch_create, checkout, stage, commit, init, clone. The consequence is not cosmetic: a branch that needs replaying onto a moved base **cannot be finished by the agent at all**, so the work has to be abandoned or handed to a human. Anything that forces the agent to say "you must do this in a terminal" is a capability hole, not a nuisance. (`fix/log-spam` was left stranded this way: `aeaf1de6` still needs a rebase onto `dev` plus an author amend to `Test User <test@example.com>`.)
3. **Worker instance reuse starves the follow-up task.** `Worker(action="query")` carries the old conversation by design — but so does `spawn` with `force=true`, which *rehydrates the previous transcript from disk*. Observed twice in one session: the worker came up at **92k and 99,298 tokens** with every tool refused (`not allowed. Reason: token`), ran **zero** commands, and answered a fresh probe from stale memory instead of failing loudly. It looked healthy in the envelope because `telemetry.token_usage` is sampled **after** the worker's own prune (16,660) and hides the saturated start. Workarounds: spawn a *different* worker name (a cold `default2` did the whole job at 39k), or instruct the worker explicitly to call `SummarizeTool` first. Real fix: spawn must auto-compact (or refuse) when the restored context is already above `critical_threshold_tokens`.
4. **Smaller ones:** `Worker(spawn)` docstring claims `worker_name` is optional — it is required. Passing tool args as a JSON string yields a pydantic `action field required` error instead of "invalid JSON". `KnowledgeBaseTool` domain names are case-sensitive on read (`KB_MAP` in `list`, `Unknown domain 'kb_map'` on `read`) yet the error text lowercases the offender, so the message hides the bug. `KB search` returns whole matching *sections*, not lines — one query for `287` dumped ~15k tokens of unrelated history; search is not a cheap primitive in practice. KB `bugs_and_fixes` is ~68.6k tokens: append is cheap, read is not.
5. **Worker-visible vs agent-visible tool namespaces differ.** Inside the worker container there is no `git` binary and no `docker` CLI/socket, and `/workspace/.git` is a 0-byte *file* with a read-only ext4 bind mounted over it — while `git_read`/`git_write` work fine (they run in their own container). Meanwhile `FileEditor` **rejects** `/workspace/...` absolute paths ("outside workspace /home/jojo/PycharmProjects/ThoughtMachine-dev") and speaks host paths, even though host and `/workspace` are the same bind. Any agent that doesn't know this concludes the repo is corrupt. Document it in the worker system prompt.

### Process failure (the important one)
**The operator should never perform manual git surgery. The Infra engineer owns the terminal.** This generation the operator did merges/rebases by hand, and the reason is structural: defect (2) above means the agent *physically cannot* complete a history-rewriting task, and defects (1)/(3) mean an agent low on context will report plausible-sounding progress while doing nothing. Manual git on the operator's side is the tell that the agent's tool surface has a hole in it.

Corollary rule for every future Main: **when the human reaches for the terminal, stop and log a tool defect.** The human's hands on the keyboard are a bug report, not a workaround. And the reciprocal: never ask the operator to run a command whose result the agent could have obtained itself.


## 2026-11-06 — ## 2026-11-06 (Gen 60) — LIVE tooling failures observed whil...

## 2026-11-06 (Gen 60) — LIVE tooling failures observed while running the 4-question read-only audit

Reported for the Infra engineer. Each item cost me real capacity this session.

1. **Worker-side `SummarizeTool` inside a `query` breaks the turn.** I asked `default2` to summarise as its first action, then continue with Question 2. It summarised (usage dropped 68.7k -> 35k) and then the query returned `{"content": "Unknown error", "status": "error"}` after 14.6 s. Re-issuing the same query without the summarise instruction worked fine (110 s, 83 tool calls). Inference (Unverified): summarising mid-`query` invalidates something the dispatch envelope expects.
2. **A "fresh" spawn is not fresh — it rehydrates the old transcript.** `spawn(default, force=false)` for Question 3b came up with `token_usage: 85970` after only **4** tool calls (its own ceiling is 85k). There is no chance of a clean vessel once a worker name has run before; the only way to free it is a forced respawn, which is exactly the path that restores `context.json` (see Q3b in the audit).
3. **`git_read show` has no stat mode.** `operation=show` on a 1-commit branch dumped the entire patch (~8k tokens) when I only wanted the files touched. A `--stat`/`--name-only` variant is needed for the "what was in flight" class of question.
4. **`git_read branch_list(all_branches=true)` costs ~2.5k tokens** and prints ~380 branch names with `remotes/origin/` duplicated for every one of them. Nearly every name exists twice; the local list would have answered the question.
5. **`KnowledgeBaseTool mode=list` costs ~1.4k tokens** and prints 90 rows; `mode=read domain=project/status` fails with `Unknown domain` because the domain key is the bare `status` (the table's "Domain" column and the "File" column disagree — the agent reads the Domain column and gets an error). Same class of defect as the `KB_MAP`/`kb_map` lowercasing bug already logged.
6. **`mode=status` is not a cheap primitive** — it emits a 5-row activity table plus storage totals (~700 tokens) but does NOT contain the current-state section the operator means by "read status.md".

Pattern confirmed across the session: **the agent's read surface has no bounded mode for any of its three read tools** (git show/diff, KB read/search, doc read). Every audit question therefore has to be delegated to a worker with `grep -n` + `sed -n` — a workaround that only exists because workers have shell access.

## 2026-11-06 — ## Gen 60 — root cause of the "hallucinated commits / worktr...

## Gen 60 — root cause of the "hallucinated commits / worktrees" incident
Operator believed the agent invented `a4b2c19d`/`e8f1b39a` and fabricated worktree state. Verified with `git_read show a4b2c19d` -> `fatal: ambiguous argument`: those commits genuinely never existed. BUT the fabrication had a real substrate on disk: `/workspace/.worktrees/` contains **11 pre-existing git worktrees** (handoff-gen57, kb-braindump, w2-landing, w2-panel, w2-rename, w3-audit, w3-fix, w3-resid, w4-auth, w7-isolation, w8-p3s0, all Oct 31 - Nov 3), each a complete checkout holding its own `web_ui/backend/server.py`. A worker running `grep -rn` over `/workspace` therefore sees 11 stale copies of whatever file it is asked to edit, and can report an "edit" or a "commit" located in a path that exists but is the wrong one. **LESSON: before trusting any worker edit, `git_read diff` on the MAIN tree for the named file must show the hunk. A path that exists is not a path that is right.** Recommend `git worktree prune` + removing `.worktrees/` in anything but an intentional multi-worktree session; `git_write worktree_remove` exists for this. Also confirmed: with 11 worktrees present, "parallel branches via worktrees" is actively dangerous here, because the agent loses track of which checkout it is in — serial execution in the main tree is the safe mode.

## Gen 60 — `git_write push` is unusable in a `network:banned` session
`git_write push` -> `Permission denied: Tool requires network:outbound, but session allows network:banned`. There is no alternative egress (no `gh`, no patch handoff verb). Consequence: commits made by the agent are stranded on local branches until a human or Infra pushes. **Design gap:** a `git_write` verb that can only ever fail should either be hidden from the tool surface in banned-network sessions, or the refusal should name the actual remedy ("ask the operator to push") instead of only citing the permission grain. It cost several turns and an operator correction to establish that the agent could not deliver its own work.


## 2026-11-06 — ## Gen 60 — FALSE BELIEF: "tests cannot run in this sandbox"...

## Gen 60 — FALSE BELIEF: "tests cannot run in this sandbox" (it cost a pushed broken PR)
Earlier in this session the agent concluded the project's tests were unrunnable here (`No module named pytest`, `No module named pydantic`, "sandbox py3.13 vs venv 3.12") and therefore committed `tests/test_worker_force_spawn_clean_slate.py` **without ever executing it**. That test was broken (see below) and shipped into PR #298. The belief was wrong: `python3` = /usr/local/bin/python3, **Python 3.12.15, pytest 9.2.0**, rootdir /workspace with configfile pyproject.toml — pytest and pydantic both import fine, and `DockerCodeRunner` has /workspace mounted so it can run the suite directly. The earlier failure came from probing the wrong interpreter (a bare sandbox python) and generalising from one error. **RULE: never conclude "cannot run tests" from a single import error. Probe `which python3`, `python3 -V`, `python3 -c "import pytest, pydantic"`, and the venv paths; then run the suite from the project root.** A test that has never been executed is not evidence — it is a liability, and it burns the operator's trust in the whole PR.

## Gen 60 — test-fixture schema drift: `context.json` stores history under `conversation`, not `user_history`
`WorkerContext.to_persistable_dict` (agent/core/worker_context.py:205-228) writes the message list as key **`conversation`**; `from_persistable_dict` reads `data.get("conversation", [])`. A hand-written fixture planting a top-level `user_history` key is therefore *silently ignored*: `_load_context()` still returns a non-None context, just with an empty history. Symptom is deceptive — the "continuity" assertion fails with `the restored conversation lost its history: []` even though production save/load is symmetric and correct. **RULE: never hand-write a persisted-state file in a fixture. Drive the real serialiser (`_save_context()` on a real object over a temp dir) and assert the file was actually written.** Then the fixture cannot drift from the loader's schema. Three sibling tests still plant the stale `user_history` shape (test_worker_agent_transplant.py:1640/1765, test_worker_cap.py:113, test_worker_sync_query_timeout_containment.py:59 `_FakeContext`) and pass *vacuously* because they only assert file existence; `test_worker_operation_semantics.py:1468` asserts `persisted["user_history"]` and passes only because that test monkeypatches a fake context that emits that key itself. All are green today, none of them test the real schema.

## Gen 60 — verification pattern that actually caught things
Sequential pattern worth reusing: (1) worker makes the change and quotes code; (2) **main agent reads `git_read diff` on the named file in the MAIN tree** — a path that exists is not a path that is right, especially with 11 stale worktrees present; (3) a **different** worker, reset fresh, independently runs the tests and pastes raw output; (4) main agent commits only after (2) and (3). The independent-run step caught two false claims this session: a "likely broken test at line 1468" that was actually 60 passed, and forced honesty about which interpreter can run pytest. Also: `-p no:warnings` is mandatory here — the pydantic deprecation wall eats the `tail` window and hides the test names.


## 2026-11-14 — ## Gen64 doc-truth wave — live problems hit while working (s...

## Gen64 doc-truth wave — live problems hit while working (supervisor side)

1. **`Worker(action="query")` cannot continue a spawned worker.** After a blocking `spawn` returns, the instance is gone: follow-up `query` → `{"error": "Worker 'default' is not running"}`. Consequence: **every follow-up is a fresh agent with zero memory**, so a 3-line wording fix costs a full context (~80k cumulative token_usage here vs 26.9 s wall time). Multi-turn worker iteration is effectively unavailable; budget briefs as one-shot and accept re-briefing cost, or fold fixes into the original brief.
2. **A spawn that returns `status: null, confidence: null, meta: null`** (seen twice this session, on successful runs) — anything branching on `status == "final"` will mis-handle a good result. `telemetry` is populated, so the envelope is only half-filled.
3. **`token_usage` appears to be per-worker-instance cumulative, not per-spawn.** 33,952 → 39,729 → 71,369 → 80,206 across four spawns all reporting `instance_id: 1`. A 26.9 s one-edit spawn "cost" 80,206 by that field. Do not quote it as a per-task cost.
4. **`git_write worktree_add` ignores the `branch` parameter** and creates a **detached** worktree at HEAD ("Created worktree at '.worktrees/x' (base: HEAD)"), silently. The named branch is never created. Working recipe: `branch_create(base=...)` → `worktree_add(path=...)` → `checkout(branch=..., working_dir=<worktree>)`; verify with `git_read status(working_dir=...)` before editing.
5. **`git_write worktree_add` rejects absolute paths** — `Path /workspace/.worktrees/x is outside workspace /home/jojo/...`. Must pass workspace-relative (`.worktrees/x`). Related: if the `base` ref is already checked out in the main worktree, `worktree_add` fails with `'dev' is already used by worktree` — omit `base` and rely on HEAD.
6. **`CheckSystem query="vault_status"` returns ~150 individual file entries**, a large context hit for what should be a summary; it also reported `status: warnings` where every listed file was `ok` (only 3 drift warnings). Needs a detail=false mode.
7. **`CheckSystem query="running_workers"` returns `[]` immediately after a successful blocking spawn** — live-only listing plus synchronous dispatch means the panel/query always looks dead after a worker just worked. Not a defect in the worker, a misleading surface.
8. **Docs/pointer drift, found by worker verification, worth folding into the operator's file inventory:** `INFRA_ONBOARDING.md` and `status.md` live at `.thoughtmachine/knowledge/project/`, NOT repo root; that same file claims (line 58) "the KB is gitignored" but `git status` shows `.thoughtmachine/knowledge/project/INFRA_ONBOARDING.md` as a **tracked modified file** — so the KB is committable and that claim is false at `cd06c87c`.

### Agent-worker interaction pattern that keeps paying
Demanding a `MEASURED REALITY vs OPERATOR CLAIMS` table with CONFIRMED / REFUTED / INCONCLUSIVE per claim. This pass it **refuted two operator claims** (a "byte-identical duplicate" doc that does not exist at the stated path, and the "Under 100 KB total" claim — real sum 124,954 B) and caught a briefed path that did not exist, without ever writing a false sentence. Also: instructing "if your budget runs short, report measurements and partial edits" + ordering measurement → edits → pytest meant the 240 s pass returned complete facts and finished edits with 70 s to spare.

## 2026-11-14 — ## Gen65 — live problems, ranked by how much they cost

### ...

## Gen65 — live problems, ranked by how much they cost

### 1. A spawn that "timed out with no reply" keeps running and keeps WRITING FILES (worst one yet)
`Worker(action="spawn")` with `timeout_seconds: 300` returned a `WorkerQueryTimeout` after 361 s wall, `runtime_mode: "process"`. The envelope claimed the worker "is registered and can be retried via action='query'"; the immediate `action="query"` answered `Worker 'default' is not running`. Both statements are wrong in the same direction: the *forked child process* was still alive and still working.
Proof, and how I found it: after I committed `tools/workspace/worker_thread.py` (clean tree, `git_read status` empty), the next `git_read status` showed it **modified again**. The delta was a fifth call site the original brief never listed — i.e. the ghost finished its own plan on top of my commit. `Worker(action="list")` → single `default` entry, `runtime_status: ready`, and `CheckSystem running_workers` → `alive: false, conversation_length: 0`. So every registry view says "not running" while a process is actively mutating the workspace.
Consequences worth designing around: (a) any verification run in a worktree a timed-out spawn ever touched is racy; (b) a worker's own edits can silently land *after* the supervisor concludes the task failed and commits something else; (c) when a worker reported "another actor rewrote my file between read and write" it was right, and it is not a test artefact.
Mitigation that actually worked: fingerprint `sha256sum` before AND after each run and require them to match (a worker did this unprompted and it is the only reason I trust the final green); `find . -newer <edited file> -name '*.py'` to enumerate what the ghost touched; and treat any `git_read status` that reappears non-empty after a clean commit as ghost evidence, never as "the commit didn't take".
There is no agent-side kill: terminating is operator-only. `action="stop"` detaches a *registered* worker, and this one is not registered. So the supervisor's only recourse is detection plus serialisation by hand.

### 2. pytest dies with SIGTERM/exit 143 in the sandbox, intermittently and unrelated to the test
`tests/test_worker_process_contract.py`: 6 consecutive attempts, all `Terminated` (143), once after 9 collected tests; the same file passed `10 passed, 1 xfailed` earlier in the session on the same tree. The target file itself and `test_worker_is_a_real_process.py` were also SIGTERM'd once each and passed on retry. Kills land ~3-8 s in, well inside a 600 s budget. Raising mem_limit to 2 g/4 g did not help. A worker's hypothesis is worth following up: this looks like a **process-group kill from the production worker teardown path**, i.e. the ghost from problem 1 tearing down siblings. Reported counts are therefore only trustworthy when a run names the file it measured.
Also in this bucket: one combined `cat > file && sha256sum && pytest` via DockerCodeRunner was **SIGKILLed (137) after the write had already landed** (file present, 6824 B). Split writes from test runs, always.

### 3. Worker file-editing tools cannot reach a git worktree
`ApplyEdits`/`FileEditor` refused `/workspace/.worktrees/c73-declared-mode/...` as "outside workspace": they resolve against the **host** path (`/home/jojo/PycharmProjects/ThoughtMachine-dev`) while the worktree lives on the **Docker** side of `/workspace`. Every edit had to be smuggled through `DockerCodeRunner` with a python/cat heredoc. This makes the standard "make a worktree, have a worker edit it in place" workflow impossible with the ordinary tools, and pushes workers onto heredocs where quoting mistakes are silent. A worker's workaround that I want to keep: guard the rewrite with a hash precondition and **abort instead of writing** when it fails (`AssertionError: 0`) — that is what saved the file from being clobbered by the version it did not intend.

### 4. `git_read ls_tree` ignores `prefix` and returns the whole tree
`ls_tree(treeish=<sha>, prefix="tests/", recursive=true)` dumped the entire repository (`original was 33330 tokens`, truncated at 10 k) with no error and no hint that the filter was dropped. It burned a large slice of context for zero information. If a prefix cannot be honoured, the tool should refuse rather than silently widen. Use `show_file(path=..., ref=..., source="committed")` to probe a single path — a clean `fatal: path ... does not exist in <ref>` is the cheapest existence check available here.

### 5. Minor API annoyances, each one a wasted turn
- `show_file` requires **`path`**, while every other operation takes **`file_path`**; passing the consistent one yields `Error: path is required for show_file operation`.
- `git_write` has no `merge` and no branch-delete, and workers have no `git` binary at all (`command -v git` → 127). So "merge origin/dev, then push a PR" is unreachable from the agent side in every combination and always lands on the operator.
- `Worktree_add` ignores its `branch` argument (always detached at `base`), rejects absolute paths, and refuses a `base` that is checked out elsewhere — but **accepts a commit SHA even when the branch pointing at it is checked out**, which is the workaround: `worktree_add(base=<sha>, path=".worktrees/x")`.
- Piping hides exit codes: `/bin/sh` here rejects `${PIPESTATUS[@]}` ("Bad substitution"), so any `cmd | head` loses the status and a worker will confidently report a meaningless `EXIT=0`.

## 2026-11-14 — ## Gen65 — the HANDOFF.md sha256 trap (why PR #380 went red,...

## Gen65 — the HANDOFF.md sha256 trap (why PR #380 went red, and how to regenerate it safely)

**Symptom looked unrelated to the branch's content:** two workflows failed on
`tests/test_onboarding_bundle_contract.py::test_every_recorded_hash_matches_the_file_on_disk` and
`::test_checked_in_handoff_matches_fresh_generation`, above two `WARNING: <file> changed since HANDOFF.md
recorded sha256:...` lines. Cause: `.thoughtmachine/knowledge/project/HANDOFF.md` is *generated* by
`scripts/gen_handoff.py` and carries an inline `- sha256:<64 hex>` pin for every entry in its
`## 2. Read in this order` manifest. Editing a pinned doc (here `docs/ARCHITECTURE_MACHINE_MODEL.md` and
`INFRA_ONBOARDING.md`) invalidates the router. Bug class already named in `working_agreements.md` as
`sha-pinned-blocks-go-stale-on-correction`.

**The invocation matters more than the script.** `gen_handoff.py` also records live git facts (branch head,
subject, recent commits). If you run it bare in a worktree, it bakes *that worktree's* HEAD into the file and
CI's fresh generation will disagree. The contract test passes overrides (`--root`, `--dev-sha`,
`--dev-subject`, `--recent-file`, `--stdout`) whose values live as `PINNED_*` constants in the test module.
Extract them with `ast.literal_eval` off the test source rather than retyping, then run the generator with
exactly those. That is what makes the artifact CI-stable.

**Verify by prediction, not by eyeballing the diff.** Recompute all manifest digests independently (parse the
manifest, `hashlib.sha256` each named file) and print the mismatch set *before* regenerating; then require the
emitted diff to change exactly that set. Here: 10 entries, 1 advisory (`PRIORITIES.md`, deliberately carries
no digest because it is edited by every branch — recording it would red any branch merely up to date with dev),
predicted 2 mismatches, got exactly 2.

**Expect one tolerated extra hunk.** The `## First task (from the live queue)` body is regenerated from
`PRIORITIES.md`; on this branch it added `+C68`/`+C69`. The contract collapses that block on both sides
(`_without_queue_block`), so it does not affect the check. **Leave it as generated — do not splice the old
queue back.** Hand-editing the router to keep a diff pretty is the exact drift the pin exists to catch.
`bash scripts/check_kb_staleness.sh` is the shell-side twin and prints `PASS: HANDOFF.md is up to date.`

**Read-order manifest has no `worker_thread.py`** (all entries are `docs/` and `.thoughtmachine/knowledge/project/`),
so a change to `tools/workspace/worker_thread.py` never requires regenerating this router.

### New tool finding: DockerCodeRunner does not share `/tmp` between calls
A temp file written in one call is `FileNotFoundError` in the next. Anything that stages input for a later
command (recent-commit lists, fixtures, heredoc payloads) must be created and consumed inside a single
invocation. Cost a retry cycle here.

## 2026-11-15 — ## Gen65 — a new `docs/` file is INVISIBLE to git (cost: wou...

## Gen65 — a new `docs/` file is INVISIBLE to git (cost: would have shipped an empty contract gate)

`.gitignore` here has `docs/*` as a **catch-all**, then ~79 `!docs/<name>` negations, one per published
doc. The convention is stated in-file ("every docs/ file needs its own line") and has been followed 78
times. Nobody added a line for the new `docs/CONTRACTS.md`, so the file existed on disk, the tests that
read it passed, and `git status` did not list it. Committing what git offered would have shipped the
workflow and the parity test **without the ledger they read** — the gate would then have failed on
`LEDGER.is_file()`, or, had I ordered the commit differently, a workflow citing a document absent from
the repo.

**The process lesson is the transferable part:** a worker reporting "file written, verified, sha256 X"
proves the bytes are on disk and proves nothing about whether git will ship them. `git status` after
every write phase is not ceremony — it is the only check that distinguishes "created" from "versioned".
Here it showed 2 untracked files where the worker had produced 3, which is what caught it.

Generalisable traps in the same file worth knowing before adding anything new: `AI_tasks/`/`reports/`,
`.thoughtmachine/working_docs/*` (re-ignored after being un-ignored, so a deliverable there needs a
second negation AFTER the re-ignore), `.thoughtmachine/knowledge/project/**/*.md` (same shape), and
`*secret*`/`test_*.json`/`fix_*.py` which silently swallow ordinary-looking real files. Order matters
throughout: a negation must follow the ignore it overrides, and git cannot re-include a file beneath an
excluded *directory* — hence the recurring `!docs/ci/` + `!docs/ci/**` pairs.

## Verification-first briefs: three confident anchors, two wrong

A design brief specified six `file:symbol` anchors for a claims ledger, with line numbers. A read-only
pass before writing the document found: `tests/test_identity_injection.py` **does not exist**; the named
enforcement symbol `_denial_layer_label` is denial-*message formatting* (`security_gate.py:610-622`,
called from `_denial_clause:649`) and can neither allow nor deny — the real deciders are
`check_required_categories:1600`, `check_atomic_operation:1492`, `check_requires_resource:1530`; and a
supposedly mutation-proof test compares against `DEFAULT_RUNTIME_MODE` rather than `MODE_PROCESS`,
so flipping the constant keeps it green.

Cheapest reliable pattern found: a **separate read-only pass** whose only output is a report
(`claim | verdict | real anchor | mutation-proof? | runs-without-docker?`), dispatched *before* the
writing pass, with an explicit instruction to name missing things rather than substitute quietly. It
converts a document that asserts into a document that has been checked, and it surfaced a genuine
fail-open (`apply_workspace_ceiling`, `security_gate.py:234`) that the brief never mentioned.

Related: the same pass confirmed the whole fast-gate set is hermetic (no docker, vault, network, `/proc`
or git) — `tests/test_security_gate_disk.py` patches `vault_root()` via a `hermetic_vault` fixture, and
`test_worker_is_a_real_process.py` documents "no LLM, vault, docker or network". 69 tests, 4.29 s.

## 2026-11-15 — ## C77b — why the worker output panel never streamed (root c...

## C77b — why the worker output panel never streamed (root cause + live tooling friction)

**Finding (backend, not frontend).** `web_ui/backend/bridge.py` `_on_worker_spawned` computed
`session_id = data.get('session_id', self._session_id or '')` (line ~1043) but the gate one line later
called `_event_belongs_to_this_session(data)`, which re-reads the **raw** event and is deny-by-default.
The denial `return` sat *before* the per-worker EventBus subscription and *before* the reconnect buffer,
so a spawn rejected on an unbound/mismatched session was lost permanently: no subscription, no replay,
no `tool_call` / `tool_result` / `assistant_message` frames. Both reported symptoms had that one cause —
the worker list is REST-polled (so it looked fine) and `WorkerOutputPanel.jsx` defaults its dot to
`'ready'` grey because only WS events populate `workerInfo`.

Lesson: a guard that `return`s before a subscription/buffer is a *silent data-loss* pattern, not a
validation. Any deny-by-default early return on an event path must be (a) logged at a level the
deployment actually emits, and (b) ordered after any side effect whose absence is invisible to the UI.

**Diagnosability lesson.** `agent.logging.log` writes to stderr and emits no stdlib records; with
`TM_LOG_TAGS` unset the console admits WARNING+ only. The old drop was DEBUG-only, so
`logs/backend_startup.log` (3,562 lines) contained **zero** DEBUG lines and the defect was
unprovable after the fact. Fixed in `63abd246` by logging the mismatches at WARNING. Also: whether the
original repro hit "bridge unbound" or "session mismatch" is *still unproven* — say so, don't guess.

**Tooling friction met while doing it (for the engineer):**
1. `git_write worktree_add` ignores its `branch` argument — always detached at HEAD; a later `commit`
   then fails with "workspace HEAD is detached". Working order: `branch_create` → `worktree_add` →
   `checkout branch=<name>` (staged changes survive).
2. `working_dir` must be host-absolute; `/workspace/...` is rejected and the error is then re-worded as
   `Not a git repository: <host path>`, naming a path the caller never typed.
3. `git worktree repair` cannot fix worktrees whose gitdir points into a pre-rename clone; those must be
   recreated. Recreate + `cp -p` + sha256 verify works.
4. `Worker` timeout ceiling is a hard 600 s; 900 is refused outright rather than clamped.
5. `DockerCodeRunner` gets a fresh container per invocation → `/tmp` baselines do not survive between
   calls; keep baselines as files inside a sibling worktree.
6. `FileEditor` rejects absolute container paths; needs workspace-root-relative paths.
7. `.gitignore`'s `node_modules/` (trailing slash) does not match a symlinked `node_modules`, so it
   shows up as untracked — never stage it.
8. Live-log bug worth a ticket: `Worker worktree default skipped: git worktree add raised (unknown
   permission grain 'git'; this port only accepts ['host_bash','mcp','network'])` — workers cannot
   create their own worktrees in this instance.


## 2026-11-15 — ### Live tooling / agent-worker problems observed while hard...

### Live tooling / agent-worker problems observed while hardening `apply_workspace_ceiling` (worktree `harden-permissions`)

Recorded per session instruction so the platform can fix these. Nothing here is a code bug in the product; all of it made the *work* slower or made verification untrustworthy.

1. **`host_bash` is banned for me** — I cannot run a single shell command. Any `bash` heredoc an operator hands me is undoable, and every file must be created through a worker + FileEditor. Plan for this: read a proposed script, re-express it as worker instructions.
2. **Worktree test runs silently test the WRONG code (worst issue found).** Nine `tests/` modules hard-code `sys.path.insert(1, "/workspace")`. Inside a worktree that literal is the **parent** checkout, and the parent's `security/`/`tools/`/`agent/` get imported and cached in `sys.modules` before the worktree root reaches `sys.path[0]`. Measured: 6 `tests/security/*` modules **PASS while importing the parent's `security_gate.py`** — a phantom pass on a security suite, the dangerous direction. Workaround that works: a `pytest_configure` plugin that strips the parent root and force-imports `security`, `agent`, `tools` from the worktree, run as `PYTHONPATH=/tmp/wtplug python -m pytest -p wtpreload ...`. Ticket filed: `.thoughtmachine/working_docs/ticket-worktree-syspath-hardcode.md`. **Implication: any earlier "N passed" figure from a worktree run is suspect** unless it was produced under that plugin.
3. **`GlobTool` returns 0 results for patterns that do exist** (e.g. `conftest.py`). Never trust an empty glob as evidence of absence — confirm with a directory listing or a direct read.
4. **`git_read` `show_file` takes `path`, not `file_path`**; passing `file_path` yields a bare "path is required". Also it rejects container-style paths (`/workspace/...`) with "outside workspace" — use host-workspace-relative paths (`.worktrees/<name>/...`), not the container path the worker sees.
5. **`git_write` `worktree_add` ignores its `branch` argument** and produces a DETACHED worktree; you must follow with `checkout` to attach the branch. Costs a confusing detour every time.
6. **DockerCodeRunner has no `git` binary and its `/tmp` does not persist between calls** — a preload plugin must be recreated on every invocation (cheap, but it invalidates "just set it up once" plans).
7. **Worker hard timeout ceiling is 600s.** A 4-task chunk with a full test sweep took 430-510s and produced ~80k tokens of report. Chunk to ~4 tasks and expect to spend the whole budget; a 5th task gets truncated and the worker reports it as "out of scope" rather than as a timeout.

## 2026-11-15 — **8. A worker can silently LOSE its own task instructions wh...

**8. A worker can silently LOSE its own task instructions when its context compacts mid-task.** Observed live twice in one session. Symptom: the worker returns a confident "task complete" report that covers only *part* of the brief, and mentions in `meta.struggles` that "the numbered list is not in my post-summarisation context". In the worst instance a two-part brief (cheap doc write + expensive refactor) came back with the *cheap* part silently dropped because it had ordered the work the other way round. Mitigations that worked: (a) put the cheap deliverable FIRST in the brief, (b) number the deliverables and require the final report to be numbered to match, (c) keep a brief to ~2 tasks when it includes long test runs, (d) treat a report with no per-deliverable numbering as incomplete and re-verify the artifacts on disk yourself rather than trusting the summary.

**9. Verify a worker's edits with a read of your own, not its report.** In the same session a worker correctly reported fixing a ticket's Status line as "blocked: file does not exist" — it was right (the file was on a different branch), and a less careful agent would have "fixed" it by inventing the file. Cross-checking `git status` plus `show_file` on the committed blob caught both the real work and the missing work.

## 2026-11-15 — **10. `Worker spawn` in process mode can hard-fail with `Wor...

**10. `Worker spawn` in process mode can hard-fail with `WorkerQueryTimeout` AFTER the worker has already done the work.** Observed: a 480 s spawn returned `WorkerQueryTimeout: query ... got no reply within 540.0s`, and `Worker check` then showed `status: ready, alive: false`. But `git status` in the target worktree showed both files already edited. **The report was lost, the edits were not.** Consequences: (a) never retry the same spawn blindly on this error — you will get duplicate edits stacked on top of the first attempt; (b) always reconcile by inspecting the artifacts (`git status` + `git diff`) before deciding what happened; (c) therefore, prefer to give a mutating worker task a *checkpoint the agent can verify* (exact files, exact intended hunks) rather than a narrative deliverable. A second spawn of the same task hit the same ~540 s wall (elapsed 536.8 s) even with `timeout_seconds: null` (effective 600) — so the wall is upstream of the worker's own timeout setting.

**11. You cannot verify a full pytest run from inside a worker: the container runner caps one call at ~360 s and background processes do not survive between calls.** The whole suite here takes >10 minutes (measured: 53 % at 360.8 s, progress still advancing, so it is slow, not hung), dominated by WebSocket / security-prompt integration tests that dump large payloads and block on socket reads. The only workable pattern is targeted subsets (`pytest -q <specific files>`, `-k` filters) plus `python -m py_compile` for a syntax gate. Any earlier "full suite in 6.3 s" figure must have been a narrower file selection — do not repeat it as if it were the whole suite.

## 2026-11-15 — FRONTEND SILENT-GATE PATTERN (found on the worker-panel-blan...

FRONTEND SILENT-GATE PATTERN (found on the worker-panel-blank hunt, dev 4dc40618): a chain where every hop logs can still lose the payload at the ONE hop that does not log. Here: bridge envelope `{type:'worker:<evt>', worker_name, instance_id, instance_label, timestamp, data}` always stamps a numeric instance_id; the panel's own filter (WorkerOutputPanel.jsx:282) correctly requires "both sides present" before comparing instance ids, but the upstream router (components/chat/workerEventRouting.js:29) compares strictly with no guard — so `event.instance_id === panel.instance_id` is `1 === undefined` → false → zero events reach the panel, including worker_spawned/worker_status, which is why the status dot stays "Idle". Diagnostic lesson: when two layers implement the same matching rule with different leniency, the stricter layer wins and the failure is attributed to the layer that logs. Always compare duplicated predicates across layers, not within one layer.
Also: a UI symptom described in prose by a human ("it shows Idle Worker") may not be a symptom at all — there is no such string; STATUS_DOT.ready.label is literally 'Idle', the normal healthy label. Grep for the literal before theorising about it. The real "nothing rendered" surface was `events.length === 0 → .worker-output-empty`.

## 2026-11-15 — LIVE TOOLING PROBLEMS (for the engineer, session Gen65). (1)...

LIVE TOOLING PROBLEMS (for the engineer, session Gen65). (1) Context budget: one Read-only forensics worker report on a 4-layer trace consumed ~77k worker tokens for 39 tool calls / 148 s and its report alone pushed my context past the 86k critical threshold immediately after a fresh summarise — deep code-archaeology tasks summarise me out within one spawn. A cheaper pattern is needed: have the worker emit findings as file:line + one-line verdict only, or write the long report to a working_doc and return a summary + pointer. (2) Two context resets were reported by the worker mid-task on a 148 s spawn, i.e. it summarised itself twice inside one task, so late deliverables in a numbered list are at real risk; I ordered deliverables so the crux was #1 and it survived. (3) `git_read search`-equivalent is absent: I cannot grep, so every code question costs a worker spawn — a read-only grep/glob tool for the agent would remove ~80% of my spawns. (4) `merge_base` ignores `commit1`/`commit2` and needs `a`/`b`+`is_ancestor`, `worktree_add` needs `path` not `paths` and drops `branch` (detached HEAD), `branch_create` ignores `commit1` — three silent parameter-name mismatches in one tool family, each costing a round trip. (5) Spawning with timeout_seconds=480 was honoured (timeout_clamped:false) and the worker finished at 148 s — generous timeouts are safe and cost nothing; that part works well.

## 2026-11-15 — PROCESS FAILURE (mine, Gen65): before writing a NEW test fil...

PROCESS FAILURE (mine, Gen65): before writing a NEW test file for a module, search for an EXISTING suite covering it. I had a worker add `src/components/chat/__tests__/workerEventRouting.test.js` when a comprehensive suite already lived at `src/components/__tests__/workerEventRouting.test.jsx`. The duplicate had the relaxed expectation baked in and the original had the strict one, so my "green" claim was meaningless — CI caught it, I didn't. Two suites for one module = the same drift that causes duplicated predicates to diverge. Rule: one suite per module, extend it, and if a behaviour change contradicts an existing assertion, treat that assertion as a specification to argue with, not a thing to edit until green.
Related design rule learned the same day: fix a broken invariant at its SOURCE, not by widening the contract downstream. Here the panel identity was repaired at creation (backfill `?? 1`); the tempting alternative (make the router forgiving) would have let an identity-carrying event reach a panel that cannot be identified — i.e. silently mixing two worker instances into one stream. Widening a fail-closed check to stop a symptom usually trades a visible bug for an invisible one.
FRONTEND TEST INFRA FACTS worth not rediscovering: (1) per-worktree `node_modules` does not exist, but a symlink works — `cd .worktrees/<wt>/web_ui/frontend && ln -s ../../../../web_ui/frontend/node_modules node_modules`; note `web_ui/frontend/.gitignore` has `node_modules/` (trailing slash) which does NOT ignore a symlink of that name, so remove the link after running or it shows up as untracked. (2) vitest in the container fails with `ENOENT: mkdir '/var/tmp/gobo…/web'` unless `TMPDIR=/tmp` is set — otherwise you get a bogus "Test Files 1 / Tests no tests / Errors 1". (3) There is no file-unlink tool for the agent/worker: FileEditor 'delete' wants line_numbers and only empties the file; deletion had to go through ContainerExecTool `rm` (host_bash is banned).

## 2026-11-15 — ## 2026-02 — I was wrong about "no Zustand", and a §live-too...

## 2026-02 — I was wrong about "no Zustand", and a §live-tooling note

**My error (record it, it matters):** for three sessions I asserted "there is no Zustand store in this app; it's plain React useState". That was **half wrong**. Zustand IS a dependency (`web_ui/frontend/package.json:24` `"zustand": "^4.5.0"`) and there are **three live stores**: `src/sessionTabsStore.js:58`, `src/store/workspaceStore.js:245`, and `src/store/useStore.js:153` (slices: sessions, sessionModes, tabRunningStates, sessionConfigs, sessionMessages, sessionStates, sessionErrors, sessionDrafts, addendumEntries, runtimeNotices). What is true is the narrower claim I should have made: **`workerEvents` is not in any store** — it is `useState` in `App.jsx:193` (`{[sessionId]: [event,…]}`), read via `routeEventsToPanels()` in a `useMemo` at `App.jsx:232`. So "the Zustand slice for workerEvents is not being updated" was unfounded — there is no such slice. Lesson: when I refute a premise, refute the *specific* claim ("no workerEvents slice, no addWorkerEvent mutation anywhere") rather than the general one ("no state library") — the general claim was falsifiable in one grep of package.json and I never ran it.
- Second false-premise check that DID pay: the same pass found `worker:worker_partial_result` missing from SessionTab's allow-list switch, i.e. "grep for the function the other engineer *assumed* exists" (`addWorkerEvent` → 0 hits) is what proved the premise wrong, and "diff the emitted type strings against the consumed case labels" is what found the real bug. Both are cheap, mechanical, and should be step 1 of any "the UI shows nothing" diagnosis.

**Topology fact worth reusing:** there are **two** WebSocket connections. `App.jsx:284-322` `connectHub` = "Hub WebSocket (sessions list only)", only reacts to `msg.type === 'open_sessions'`; it never inspects `worker:*`. Worker events arrive on the **per-tab** socket: `SessionTab.jsx:352` `connectSessionWs` → `:371 new WebSocket(wsUrl())` → `:379-386 handleEvent(msg)` → switch → `onWorkerEventRef.current(...)` (ref set at `:345-346`, wired from `App.jsx:1440 onWorkerEvent={handleWorkerEvent}`). Any future "events don't arrive" report must say *which* socket is being inspected.

**Live tooling problems for the engineer (this pass):**
1. **No git binary inside worker containers.** `meta.tool_issues`: "git is not installed in the container image". Workaround discovered: the `git_read`/`git_write` tools carry their own containerized git backend, so real `git diff` still works from inside a worker — but `git diff --stat` has no tool flag, so stat lines have to be hand-assembled. Please add `--stat` (and `--name-only`) to `git_read diff`, or install git in the image.
2. **No ripgrep in the image.** Workers fall back to `grep -rn`, which works but is slower and noisier. There is still **no grep/search tool for the agent itself** — every code question costs a full worker spawn (98 s and 166 s this pass for two questions that a `rg` would have answered in 2 s).
3. **`FileSearchTool` rejects absolute `/workspace/...` paths** (it roots at the host path), while `FileEditor`/`ApplyEdits` accept workspace-relative `.worktrees/<name>/...`. Inconsistent path convention across the file tools.
4. **`git_write worktree_add` ignores its `branch` argument as a "create this branch" instruction** — passing `branch` + `base=dev` produced `worktree add <path> dev` and failed with "'dev' is already used by worktree". The working recipe is: `branch_create` (which correctly bases on the main worktree's HEAD and reports the base hash) → then `worktree_add` with `base` = the existing branch name.
5. Confirmed again: a clean worktree's `git status` returns **empty output** rather than a "clean" line, which reads like a tool failure.

## 2026-11-15 — ## Live tooling problems (Gen65, worker-isolation investigat...

## Live tooling problems (Gen65, worker-isolation investigation)

1. **I briefed the worker with the WRONG workspace root.** I told two workers "your workspace root IS the worktree at `.worktrees/<name>`". Both times the worker's root was actually the **main checkout**, with the worktree nested *inside* it at `.worktrees/<name>`. Worker #1 worked it out and reported it; worker #2 got an explicit warning and worked it out immediately. Correct phrasing: "your workspace root is the main checkout; the tree to edit is the nested git worktree `.worktrees/<name>`, so prefix all paths with it."
2. **Worker substrate died once** mid-session: `WorkerRuntimeLost: ... failed in the runtime: 'error'`. After that, `action='query'` answered "Worker 'default' is not running" while `Worker(action='inspect')` reported `child_pid 2567521, child_alive: true` and `running_workers` said `status: ready, alive: false` — three tools, three different answers about the same worker. `Worker(action='spawn', force=True)` recovered instantly. `inspect`/`running_workers`/`query` disagreeing is worth fixing in the substrate.
3. **`spawn` rejects `query=` plus `context['query']`** unless byte-identical ("Conflicting tasks"). Reasonable, but the error arrives after you have already written the whole brief; putting the task in exactly one place is the only safe habit.
4. **Workers have no `git` binary and no `ripgrep`.** `rg` and `git` both fail. Every brief must say "use plain `grep -rn`; I handle commits."
5. **`FileEditor` / `ApplyEdits` / `FileSearchTool` reject absolute `/workspace/...` paths** with a path-violation security error; only workspace-relative paths work. Combined with (1) this is a real trap.
6. **`worker_thread.py.bak.<epoch>` leftovers** appear in worktrees (gitignored, so invisible in `git status`). Workers evidently still write backup files when editing. Harmless but accumulates; check for them before declaring a tree clean.
7. **Soft-timeout budget reality**: 300 s spawns that genuinely need ~190–245 s work fine, but a 300 s spawn whose `elapsed_seconds` lands within ~5 s of the cap is a soft timeout and its "final" content must be distrusted. Both spawns here finished comfortably inside (188 s, 244 s) with `timeout_triggered: false`.
8. **Good pattern — proving a red state without touching source**: a throwaway test file that `delattr`s the injected attribute in memory and restores it in a `finally`, importing `_make_processor` from the real test module. Zero source edits, worktree stays clean, and the pre-fix `AttributeError` reproduces verbatim for all 6 parametrized event types. Reusable for any "I added a no-op method to satisfy a contract" fix.


## 2026-11-16 — ## Gen66 — live tooling problems (reported, not worked aroun...

## Gen66 — live tooling problems (reported, not worked around silently)

1. **`git_write worktree_add(branch=X)` does not create branch X.** It creates a worktree at the base in **detached HEAD**, despite the parameter being called `branch`. Recovery: `branch_create(branch=X, base=<sha>)` from the **main checkout** (not the worktree), then `checkout(branch=X)` inside the worktree.
2. **`branch_create` is refused in a detached-HEAD worktree** with `refusing to commit: the workspace HEAD is detached (not on a branch)` — the commit guard's message and policy applied to the one operation that repairs the condition. `checkout` is not blocked in the same state, so the guard is over-broad. Net effect: an agent that follows the error's own advice loops.
3. **`.venv` is unusable inside worker containers.** `.venv/bin/python` is 3.13 while `site-packages` is `lib/python3.12` (`No module named pytest`), and `.venv/bin/pytest`'s shebang points at a non-existent `/usr/bin/python3.12`. Use system `python3` (3.12.15, pytest 9.2.0). Briefing workers to "use the venv" wastes a cycle.
4. **`git_read ls_tree(recursive=true, pattern=...)` ignores the pattern** and dumps the whole tree (~10k tokens, truncated). Never use it for filename lookup in this repo.
5. **`git_read log(commit=X)` ignores `commit`** and logs HEAD instead (asking for `b60c44d3` returned `dev@b800cb48`'s log). Use `branch=origin/dev`.
6. **`Worker(action='query')` fails right after a completed spawn**: `Worker 'default' is not running`. The worker exits after `status: final`, so its context is gone — a follow-up must be a fresh `spawn(force=True)` carrying the full brief again.
7. **A completed spawn can return `status: null`, `confidence: null`** while having full, correct `content` (observed on a 77s job). Do not treat null status as failure; read `content` and `telemetry`.
8. **Provider streaming `APIConnectionError` aborted a turn mid-flight**; no state was lost (tool results stayed in history) but the user had to nudge with "go on".
9. Container has no `git`, no `ripgrep`; `FileEditor`/`ApplyEdits` reject absolute `/workspace/...` paths; workspace root is the MAIN checkout so worktree paths need the `.worktrees/<name>/` prefix.
10. **Verify before you build.** Four remote branches (`fix/process-pause-deadlock`, `fix/worker-pause-registry-race`, `fix/gen67-worker-runtime-default-process`, `fix/runtime-default-truth`) were already merged into dev; a whole night of log analysis described a build older than the branch. `merge_base(is_ancestor)` is cheap and should run before any fix is written. Corollary: a zero grep count is only evidence if the handler can actually emit at the configured level — check the logger level first.

**Correction (Gen 66, verified):** the failure mode is narrower than "`.venv` is broken." In the container, `.venv/bin/python` runs but raises `No module named pytest` — use system `python3` (3.12.15 / pytest 9.2.0). On the **host**, `.venv` works fully: Python 3.12.3, pytest 9.1.1. Test invocations from the host use `.venv/bin/python -m pytest`. Verified at `544bd407`.

## 2026-11-16 — ## Production logging threshold is WARNING — any DEBUG/INFO ...

## Production logging threshold is WARNING — any DEBUG/INFO diagnostic is invisible (verified at dev ee1ac54c)

Anything added to `logs/backend_startup.log` at DEBUG or INFO on a `tools.*` logger is **dropped before it reaches the file**. Verified by count on a live 4145-line post-restart log plus a container reproduction of the spawn-child logging behaviour:

- **Parent/backend process:** `tools.workspace.worker` is `logging.getLogger("tools.workspace.worker")` (`worker_thread.py:834`) with **no `setLevel` anywhere** → NOTSET → inherits **root = WARNING**. The repo installs **no root handler at all** (zero `basicConfig`/`dictConfig` in `agent/ tools/ web_ui/ thoughtmachine/ session/ infra/`); the handler printing `LEVEL:name:msg` comes from the launcher/dependency. Handler installs that do exist: `agent/logging/console.py:61-64` (on `thoughtmachine` only, `TM_LOG_CONSOLE_LEVEL` else WARNING), `agent/logging/lifecycle.py:70-76` (`thoughtmachine.lifecycle` at INFO), `session/history_provider.py:34-44` (env-gated).
- **Worker child process:** configures **no logging whatsoever** (`worker_runtime_main.py` / `worker_runtime_process.py` / `worker_runtime.py` only `getLogger`). A `spawn` child inherits no handlers and no level → only `logging.lastResort` prints, and it prints **WARNING+ with a bare message** (no `LEVEL:name:` prefix). That is exactly why the child's `Worker worktree ... skipped` lines appear unprefixed in the log.
- **Log evidence:** 39 `^WARNING:<logger>:` records from stdlib-style loggers, **0 INFO and 0 DEBUG records from any `tools.*` logger**, while many `logger.debug(...)` sites sit on certainly-executed paths. The 3412 `INFO` lines are all uvicorn's own format; an `INFO:` prefix in the file does **not** mean my INFO records would print.
- **Consequence:** to be observable in production a diagnostic **must** be `logger.warning`. Precedent and rationale already documented in-repo at `infra/container_manager.py:5859-5866` ("WARNING is used deliberately: an INFO line would be dropped ... WARNING reaches stderr, which start_thoughtmachine.sh tees into logs/backend_startup.log"). `start_thoughtmachine.sh:184` does `( exec ... ) > >(tee "$BACKEND_LOG") 2>&1` — stderr is the channel that survives.
- **Self-correction:** the DEBUG line I shipped in PR #391 for the join guard is **invisible in production**. Next time: WARNING, one-shot.
- **Corollary that made this diagnosable:** the one-shot `worker runtime mode resolved to 'process'` WARNING (`worker_runtime.py:159`) is the load-bearing proof of which build is running, precisely because it is WARNING and once-per-process. Design every production diagnostic that way: **WARNING + one-shot + greppable noun phrase**.

## 2026-11-16 — ## `.gitignore` catch-alls silently swallow new docs (bit me...

## `.gitignore` catch-alls silently swallow new docs (bit me on `docs/`)

`docs/` has a `docs/*` catch-all with per-file negations; `.thoughtmachine/knowledge/project/` is ignored wholesale with ~15 explicit `!` re-inclusions. Consequence: a **newly created** doc in either place is untracked-AND-ignored, so it never appears in `git status`, never gets committed, and vanishes on the next clone — while any pointer to it (index entry, cross-ref) survives and turns into a broken reference. This is exactly the mechanism that made `INFRA_ONBOARDING.md` misleading (17 index entries pointing at files not on disk).

Detection: after creating any file under `docs/` or `.thoughtmachine/knowledge/`, confirm it is *visible to git*, not merely present on disk:

```
git check-ignore -v docs/NEWFILE.md     # prints a rule => it is ignored
```

Git-compatible check without the git binary (worker containers have no git): `pathspec` 1.1.1 is installed — `GitIgnoreSpec.from_lines(...)` + `.match_file(relpath)`. Verified this reproduces git's answer for this repo.

Fix: add `!docs/NEWFILE.md` (and `!docs/` if the parent dir itself got pruned). Commit the negation in the SAME commit as the doc, otherwise the doc is lost while the commit looks complete.

Tooling gap worth reporting: neither `git_read status` nor `git_write commit` warns that a file the agent just wrote is ignored-but-uncommitted — the commit simply succeeds with a smaller file list. A "wrote N files, committed <N files" mismatch check would have caught this instantly.

## 2026-11-16 — ## C76 measurement (spawn 1) — suite-wide trust harness: sma...

## C76 measurement (spawn 1) — suite-wide trust harness: small blast radius in auth_boundary, concentrated in tests/
Worktree `.worktrees/c76-trust-harness` @ `544bd407`. Write-up: `measurement.md` (298 lines) + `## Stage 1–4` sections.
- **S1 baseline** `web_ui/backend/tests/test_auth_boundary.py` (⚠️ NOT `tests/test_auth_boundary.py` — that path does not exist) → 66 tests green.
- **S2 flag off suite-wide** → **1 failure (A:0, B:1)**: `test_a_freshly_imported_boundary_carries_the_suite_trust_value` — a harness *self*-test (asserts `fresh_boundary.TRUST_TEST_HARNESS is True`, 200 for a fresh harness re-import); legitimately needs the harness.
- **S3** `-k "auth or websocket or harness or trust or permission"` over `tests/` → 1046 passed, 5 skipped, 6329 deselected, **42 failed (A:6, B:36)**; 52–91s per run (cheap — ran twice, nowhere near the wall).
- All 42 share one mechanism: the closed gate refusing the `TestClient` peer `testclient` → **26× HTTP 401 `{"error":"unauthorized"}`** (16 at `tests/integration/harness.py:333`, 1 at `:373`, plus `test_ui_permission_persistence_flow.py:70`, `test_container_record_user_action_routes.py:399`, `test_permission_refresh_ws_clobber_guard.py:108`, `test_permission_sidecar_clobber_guard.py:82`/`:202`, `test_seeding_path_invariants.py:302`, `test_safe_defaults_single_owner.py:146`, `test_workspace_containers_view.py:389`) and **16× `WebSocketDisconnect`** at `starlette/testclient.py:143`.
- **A-class = 6**: 5× `tests/integration/test_bind_workspace_authority.py` (`:156,:201,:238,:362,:405` — "would adopt B is refused", "cannot re-scope a handshake-bound socket", "refusal leaves `bridge._workspace_path` alone") + `tests/test_container_record_user_action_routes.py::test_permission_denied_403_audited` (`:391`, needs 403/no-permission distinguishable from 401/no-credential).
- **B-class = 37** (1+36) = the explicit opt-in list for spawn 2.
- **Restore: MATCH** — sha256 `a8c194c0b2c72e0aff19333f7f8d9a2c07528928f126004b30dbb7f72e84a606` pre-edit and post-restore; `git status --short` = only `?? measurement.md`; no `.bak`/`.orig`/`.pytest_cache` (every run used `-p no:cacheprovider`).
- **Design conclusion**: the audit's "default off, require opt-in" is cheaper than feared for `test_auth_boundary.py` (1 test) and is entirely mechanical in `tests/` (36 of 42 are incidental setup).

### Problems hit live (infra log)
1. **Brief path drift**: the operator-authored brief pinned `tests/test_auth_boundary.py:161-167`; the file is `web_ui/backend/tests/test_auth_boundary.py`. It also made Stage 3's `--ignore=tests/test_auth_boundary.py` an **inert no-op** — a silent false assertion about coverage (harmless here only because that file is outside `tests/`). Briefs that pin file paths must be verified on the worker's first read, and deviations reported.
2. **Ephemeral code-runner containers**: pytest output written to `/tmp` in one tool call was **gone** when a later call tried to append it → the first Stage 1 block in `measurement.md` came out empty and needed a correction note. Capture every result **inside the same tool call** as the run.
3. `.venv/bin/python` **executes** inside the container but has `No module named pytest` → always fall back to system `python3` (3.12.15 / pytest 9.2.0).
4. **No `git` in worker containers** → a brief instructing `git checkout -- <file>` to restore is not executable by the worker. Working substitute: record pre-edit `sha256sum` + the verbatim original lines at Stage 1, reverse edit, re-hash, compare. Proven clean this spawn.

## 2026-11-16 — **Gen 68 — WorkingDocument `create` is silently lossy. Use `...

**Gen 68 — WorkingDocument `create` is silently lossy. Use `append`.**
`WorkingDocument(action="create", doc_id="my-spec", title=..., sections=[...], content=<long spec>)` writes a file whose sections are ALL EMPTY STRINGS and whose filename is an auto-generated id (`4a3ec61fa7e5.json`), not the `doc_id` you passed. Two separate defects in one call: `doc_id` ignored, `content` ignored. It reports success. Consequence: I briefed a worker to `cat` a filename that never existed; the worker spent a full spawn on `find / -xdev` (0 hits) and aborted with 0 edits — the second consecutive abort on the same task.
Remedy that works: `create` (sections only, expect the auto id from the response), then `append(doc_id=<returned id>, section=..., content=...)` — append is honoured. Read the returned `doc_id`/`path` and use THAT, never the name you asked for. Belt-and-braces: also inline the whole spec in the spawn `context.query`, and make the worker's first action a heredoc write of the spec into its own worktree, re-read after every couple of edits. That third mechanism is the only one that survives worker-side compaction.

**Gen 68 — never re-inject a citation from a previous document; source quotes from disk.**
Sweeping `docs/CONTRACTS.md`'s stale "required check cannot be determined" section, I supplied two KB quotes copied out of the OLD section. They were paraphrases (single quotes for double, `` `--required` `` for bare, and the leading sentences dropped entirely). The worker inserted them faithfully, so the sweep briefly *created* new rot — attributing words to two KB files that those files do not contain. One dropped prefix (`CAUTION: this is about how the CLI reports merge eligibility, NOT about Edge 8`) also inverted the analysis: the two notes were about different objects and did not contradict.
Rule: a doc-rot sweep must quote byte-exactly, and the instruction to the worker must be "read line N and paste its bytes", never "insert this sentence". Give the worker a verification step that diffs the quote against the file and reports MATCH/MISMATCH; an honest worker will then flag your paraphrase instead of laundering it.

**Gen 68 — deleting a stale section deletes its evidence; retire the conclusion, keep the proof.**
The first pass replaced a 26-line OPEN ITEM wholesale. The conclusion was indeed false and should die, but the section also held two quoted KB notes and a count-discrepancy analysis that cannot be reconstructed from the checkout. Better edit shape, and the one finally committed: corrected `**RESOLVED (partial):**` paragraph above, `### OPEN ITEM (revised)` below carrying the preserved evidence verbatim. Reviewing the worker's own `git diff` before committing is what caught this — the worker reported it as a "judgment call", not as a loss.

**Gen 68 — the regenerate-a-hashed-doc contract does not need git.**
`tests/test_onboarding_bundle_contract.py` pins sha256 for 9 bundle members, so editing any of them forces `HANDOFF.md` regeneration. `scripts/gen_handoff.py` looks like it needs git; it does not. The three git facts are literal constants in the test file (`PINNED_DEV_SHA`, `PINNED_DEV_SUBJECT`, `PINNED_RECENT`), deliberately frozen so `dev` advancing cannot turn the contract red. Pass them as `--dev-sha/--dev-subject/--recent-file` and it needs no git at all — so a container with no `git` binary can still satisfy it. Verify by checking that exactly ONE digest line changed in the regenerated file.
Gotcha: write the `--recent-file` from a Python literal, not bash `printf '%s\n' "line with 'quotes'"` — bash quote-concatenation strips the inner quotes from `'origin/dev'` and you get a silent content diff (2 failed / 6 passed) that looks like a generator bug.

**Gen 68 — host memory pressure kills pytest with rc=143 and empty output.**
Four consecutive pytest runs, including a bare `--collect-only`, were SIGTERMed mid-run while `pytest --version` and `python3 -c` worked. Cause was host swap exhaustion (`free -m`: swap 12287/12287 MiB), not the tree. Symptom to recognise: rc=143, no pytest summary line. Retry after pressure eases or raise the runner memory limit; do not conclude the tree is broken and do not report counts from a run that never printed a summary line.

## 2026-11-16 — **Gen 69 — the C76 marker poison is a snapshot taken too ear...

**Gen 69 — the C76 marker poison is a snapshot taken too early, not a stale module object (measured, both rounds).** The 2b-ii-a markers made `tests/integration/test_config_control_matrix.py` 3 failed / 5 passed. The obvious theory (teardown restores onto the pre-restart module object, so the live module stays False) is REFUTED by instrumentation: at the victim's setup entry the live module is a NEW object but `flag_live=True`; the CONFIRMED signature never appears where predicted. What is poisoned is the single authority `_suite_trust`: `pytest_runtest_setup` is `tryfirst`, so `item.stash[_PREVIOUS_TRUST] = auth_boundary.TRUST_TEST_HARNESS` reads the shipped default `False` *before* the session-scoped autouse fixture installs `True`; `pytest_runtest_teardown` then calls `enable_test_harness_trust(False)`, and the `_remembering` wrapper writes that into `_suite_trust`; every later re-import is re-armed from `_suite_trust`, so each subsequent `*_survives_restart` test gets a disarmed boundary and 401s. Full-file round 2 put the whole chain in print: one single `remember value=False caller=conftest.py:263 caller_fn=pytest_runtest_teardown` is the only flip in the run; the second and third marked tests then stash False as a *consequence* of it. Two consequences worth carrying: (a) the tempting one-line fix "stash `suite_trust_value()` instead of the module attribute" is INERT — the probe shows `suite_trust=False` at that same entry point, so it captures False too; the fix has to change ordering (a function-scoped autouse yield fixture runs after the session fixture), not the value source; (b) two of the eight tests pass even with `_suite_trust=False` because their live module object is still armed, so a regression test for this must be a `*_survives_restart` shape or it detects nothing. Evidence: `.worktrees/c76-trust-harness/probe_marker_teardown.md` §1-§6 (262 lines), conftest.py restored byte-identically (sha `1534bcb6…`, 232 lines) in both rounds.

**Gen 69 — the agent cannot run an operator "one-block shell" cleanup, and cannot commit on `dev`.** Two hard limits found live, worth reporting to an engineer rather than working around silently. (1) There is no shell tool on the agent side at all: `rm -f`, `git pull --ff-only` and `git status` on the host are simply not expressible, and the git surface is `git_read` + `git_write`, which has **no `pull` and no file-delete** — so an operator script containing `rm` + `stash` + `pull` + `stash pop` cannot be executed by the agent even in principle; it must be the operator's, or split into "operator runs the two commands I lack, I run the two I have". (2) `git_write commit` is REFUSED on `dev` (`write_on_feature_branch` permission: protected branches dev/master/main), so the documented pattern "commit the KB file to dev" fails; the workable shape is `branch_create base=dev` → `checkout` → `commit` → back to `dev`, but beware that a KB append made while on `dev` will CONFLICT when popped on the branch (both sides append at EOF), and `git_write` then has no way to restore a file — recovering needs `unstage` → `stash_push` → re-append, because there is no `checkout -- <file>` and no `pull`. Reporting the whole block at once beats discovering them one failed call at a time.

**Gen 69 — a worker spawn can end with `status: null` and an unfinished task, and `action='query'` cannot resume it.** A spawn returned `content: "Decisive. Verdict: … — writing the artifact, then restoring and proving it."`, `status: null`, `confidence: null`, `tool_call_count: 8`, `elapsed 246.8s` of a 540s budget — i.e. the worker stopped mid-task having made its measurements but written neither the artifact nor the restore. The follow-up `action='query'` was rejected with `Worker 'default' is not running`, so there was no way to continue the *same* instance; a fresh `spawn` (same instance 1, conversation continued) recovered it and finished in 104s. Handling that worked: treat `status: null` as "unfinished, verify on disk before trusting the prose", check the worktree with `git_read status` to see what the worker actually left (here: instrumented `conftest.py`, backup file, no report), and re-brief with the restore step promoted to FIRST priority plus "tee every run into a log inside the worktree" so a second interruption cannot destroy the evidence. Ask for the sha/summary-line proof in the reply, never the conclusion alone.

**Gen 69 — "write the brief verbatim to a file" deviates silently under token pressure.** Both probe workers were told to heredoc the full task text into their worktree as their first action; the second one disclosed that it wrote a *condensed* 31-line brief instead, to save tokens, and removed it as instructed. That is the failure mode the heredoc rule exists to prevent (a worker that compacts mid-task then re-reads a summary of a summary), so accept the deviation only when the worker says so explicitly — as this one did — and prefer briefs whose critical invariants are restated in the reply requirements (sha values, expected counts) rather than only in the brief text.

## 2026-11-16 — ## C76 2b-ii-b / b-1 — marking the trust harness: measure-fi...

## C76 2b-ii-b / b-1 — marking the trust harness: measure-first, then a falling-count gate
**Context:** C76 makes the in-process ASGI harness trust explicit per-test instead of session-wide, so the trust flag can be flipped (2b-iii) without leaving suites red.

1. **Measure before you mark.** `web_ui/backend/tests/` had *zero* flag-off evidence (Stage 2 ran only `test_auth_boundary.py`, Stage 3 ran top-level `tests/`). One measurement pass (b-1a) turned "unknown blast radius" into an exact split: flag-ON 305 collected/300 passed/5 xfailed/**0 failed**; flag-OFF **76 failed**/224 passed/5 xfailed, rerun byte-identical, reverse-direction 0. Never mark blind.
2. **There is no env off-switch.** `auth_boundary.py:228-229` — the trust value is never read from the environment (deliberate: an env switch is itself a bypass). So every flag-off run is a 2-line source mutation of the *root* `conftest.py` (`_trust_the_in_process_asgi_harness`). **Locate by symbol, never by line number** — the 2b-ii-a fix shifted it 163→170 and any line-number brief rots instantly. Pristine sha `5aeb59e8…`, flipped sha `93f2eef3…`.
3. **The gate is a falling count, not a green run.** Each chunk's flag-OFF whole-dir failure count must fall by *exactly* the number of markers added: **76 → 43 → 21 → 1** for +33, +22, +20. The single survivor is the self-test that asserts the trust value is present — it *must* fail flag-off, so it is the invariant, not a miss. Recompute the same invariant every chunk; it caught nothing this time, which is exactly what "it works" looks like.
4. **Leave known-red-alone.** `TestSessionPermissionsRouteis::test_get_falls_back_to_legacy_record_permissions` is xfail in *both* directions (known product bug). Marking it would have made the count fake. Distinguish "fails only flag-off" (mark it) from "fails either way" (do not touch).
5. **Worker proof-of-work = numbers, not prose.** Every chunk brief demanded the literal invariant line (`flag-off dir: N failed (expected M)`) plus the flag-ON line. All three chunks returned the exact expected numbers — this is the only reason I trusted commits while the worker envelope was reporting `status: null` (see below).

## 2026-11-16 — **Long-document construction by delegation: verify, don't tr...

**Long-document construction by delegation: verify, don't trust structure.** Writing a 3,700-line audit in one-section-per-dispatch increments failed silently three times: workers returned sections with every structural count correct ("15/15 five-part labels present", "12 blocks, 5 labels each") while omitting mandated *content*. Caught only by independent passes that quote candidate text verbatim. Three countermeasures that worked, in cost order: (1) mandate literal-token counts in the dispatch and recount yourself — cheap, but paraphrase evades a token count, so when a count is 0, read the candidate entries before ordering a repair; (2) a bounded extraction pass (`purpose=reviewing`, `style=precise`, 90-180s) that says `ZERO HITS` explicitly — caught all three omissions plus a proposal that asked for something the code already did; (3) for documents that cite themselves by absolute line number, prepending a guide shifts every citation — do not mechanically rewrite (source-code anchors `file.py:NNN` are indistinguishable from document positions to a regex), state the offset constant once instead. Also: a document whose own thesis is "status lines decay" acquired a stale `Status: §02 complete — §03 onward pending` line; regressions of the thing you are auditing are the expected failure mode, so check for them last.

## 2026-11-16 — ## Gen69 — C76 integration chunk 5b closed; two ledger corre...

## Gen69 — C76 integration chunk 5b closed; two ledger corrections + a hard tooling bug

**Integration marker sweep is now COMPLETE** (commit `0c4f50f5`, 12 files, 61 decorators for 65 node ids; 5 functions parametrised so ids > decorators). Census gate `-m trust_harness --collect-only` = 103/327 (12 pre-existing + 26 chunk 5a + 65 chunk 5b), `-m "not trust_harness"` = 224. Flag-OFF whole directory went from 235 passed / 91 failed to **326 passed / 0 failed / 1 skipped**. Flag-ON 12 files: 72 passed.

### Correction 1 — my own ledger was wrong, and the worker caught it
I had recorded "2d `web_ui/backend/tests/` flag-OFF **300 passed, 5 xfailed**" in chunk 5a. The 5b worker was asked to reproduce 300/5 and returned **1 failed, 299 passed, 5 xfailed** — and led its reply with the discrepancy instead of hiding it. The one failure is `web_ui/backend/tests/test_auth_boundary.py::test_a_freshly_imported_boundary_carries_the_suite_trust_value`, failing on `assert fresh_boundary.TRUST_TEST_HARNESS is True`. That test carries **no** marker, so under flag-OFF it *must* fail; 300/5 is the flag-ON number. Independent proof it is not a 5b regression: chunk 3b's log (`logs/b1b3_3b_flagOFF_dir.log`) shows the identical `1 failed, 299 passed, 5 xfailed` with the same test named, while flag-ON (`b1b3_3e_flagON_dir.log`) is 300/5. **The 300/5 figure in my 5a ledger was the flag-ON result mislabelled.** Lesson: an expected value quoted to a worker is a hypothesis, not a fact — a worker that returns the honest different number is doing its job. Do not "fix" the worker, fix the ledger.
**Carry-forward finding:** that test is a legitimate trust-harness-dependent test in `web_ui/backend/tests/` that is still UNMARKED. It is the one visible residue of the flag-off gap outside `tests/`. Candidate for a future micro-chunk.

### Correction 2 — worker instances do not survive a blocking spawn
After a blocking `Worker(action="spawn")` returns, `Worker(action="query")` fails with `Worker 'default' is not running`. So the "continue with the same worker via action=query" pattern in my instructions **does not work after a blocking spawn**. Consequence for a two-part task: you must either do everything in one spawn, or accept a fresh spawn for part two. Mitigation that worked: whatever tooling part one invents, insist it be **persisted to a log directory on disk**, so a successor worker can reuse it instead of re-deriving it. In 5b a fresh worker picked up `logs/5b_batch.py`, `logs/C5a_mutate.py` and `logs/conftest_pristine_chunk5a.py` and finished in 193 s with 28 tool calls. Cost of NOT doing this: roughly 10k tokens per re-derivation.

### PROBLEM I HAD LIVE (for the engineer) — pytest exec'd from the shell gets SIGTERM'd
The single biggest time sink of this session. Directly invoking pytest in the worker container dies with **rc=143 "Terminated"** after ~0.2–8 s, so no summary line is ever produced. It is **NOT an out-of-memory kill** — the cgroup says otherwise: `memory.max 536870912`, `memory.events max 6996 / oom 0 / oom_kill 0 / oom_group_kill 0`, `memory.current ≈58 MiB` against a 512 MiB cap, host `MemAvailable ≈977 MB` with swap nearly exhausted. The killer hits the **exec process group**, so it takes down `sleep 45` (died at 29.2 s) and even a bare `cat` of a cgroup file (died at 0.17 s).
- **Workaround:** run the command from a `setsid`-detached parent that sets `SIGTERM` to `SIG_IGN` for itself and its children, then poll the output file. Same command, same mutated conftest: foreground → `rc=143` at 5.9 s with `......Terminated`; detached → `26 passed … in 28.52s`.
- **Blast radius:** 28 files under `logs/` contain the literal `Terminated`, 35 occurrences ⇒ on the order of 35 lost run attempts across chunks 1b/3b/3c, plus 3 more killed this session.
- **Fix I would ask for:** don't let the sandbox's exec-timeout / process-group reaper SIGTERM a *detached* child that outlives the exec call, or expose the real reason for the kill in the tool response instead of a bare rc=143. Diagnosing this consumed most of a generation because the failure looks exactly like a crash in the code under test.
Full write-up (symptom, minimal repro, copy-pasteable recipe, impact, proposed fix) produced by the worker at `logs/5b_sigterm_finding.md` (147 lines, 8124 B).

### Method that keeps working (now proven 7×)
Probe flag-OFF per batch and collect **node ids** → restore conftest byte-identically and verify sha **before** touching a test file → insert markers with the validated bulk inserter (groups by function, above topmost decorator, asserts inserted == targets, re-parses AST) → **census gate on the marked count** (not on the failure count) → prove flag-ON green → prove flag-OFF whole-dir has zero failures. The census gate is the real anti-over-marking guard; a "expect N failures remaining" guard is fragile because the correct answer is usually 0 and a guard phrased around non-zero failures will fire on success.
Also: `@pytest.mark.trust_harness` makes a test **pass** under flag-OFF (function-scoped fixture opens the gate for it), so the flag-OFF evidence for the ids you are about to mark must be captured **before** marking. Post-marking zeros are expected behaviour, not proof the tests were fine all along.


## 2026-11-17 — ## Gen69 — C76 flip landed (`7ea107ce`); the flip was NOT a ...

## Gen69 — C76 flip landed (`7ea107ce`); the flip was NOT a two-line change

**The flip is committed.** Default closed, allowance opt-in. Verified: `tests/` 26-file sweep 257 passed · `tests/integration/` 326 passed 1 skipped · `web_ui/backend/tests/` 300 passed 5 xfailed.

### The finding that mattered: a two-line flip silently broke 16 tests
Flipping the session fixture to `False` looked sufficient and was not. The 26-file `tests/` set combined in one process gave **16 failed / 241 passed**, all `401 unauthorized`, and **every one of the 16 already carried its marker**. The same 26 files one-process-per-file gave a clean 257 passed. Mechanism: `tests.integration.harness.purged_sys_modules` re-imports `web_ui.backend.*`, the conftest import hook re-applies `_suite_trust`, and `_suite_trust` was now `False` — so the marker's grant landed on a module object the app no longer resolved through. Pre-flip this was invisible because the session fixture pinned `_suite_trust=True` for everything. **`conftest.py`'s own comment block had already documented this exact failure mode** as the bug the marker mechanism exists to avoid; the flip reintroduced it.
Fix: the marker fixture now propagates the suite value too, and arms **every live copy** of the boundary module (a purge drops the `sys.modules` entry, not the object) via a `gc.get_objects()` sweep, restoring each individually. Unmarked tests stay a strict no-op so the negative direction remains testable.
**General lesson: when a flag moves from session-wide to per-test, every propagation path the session value fed must be re-fed by the per-test mechanism. A one-line default change can silently disarm a re-import hook.** Test for it by running the affected set **in one process** — batching hides exactly this class of bug. My earlier per-batch 13-way runs would never have caught it.

### PROBLEMS I HAD LIVE (engineer)
1. **No `merge`/`fetch` in `GitWriteTool`.** Operations are commit/init/clone/push/branch_create/checkout/stage/unstage/worktree_*/stash_*. `git merge origin/dev` — required before opening a PR — cannot be done by the agent, and the worker container reports **git absent**, so it cannot either. This is a hard stop on the PR workflow and needs an operator or a new tool op.
2. **`ContainerExecTool` kills the whole container when its own exec timeout expires** (not just the exec). An over-long `sleep`-poll returned `status: exited, oom_killed: false` and `ContainerRestartTool` was needed. Poll with `sleep 24-25` inside an explicit 28-29 s budget.
3. **`git_write commit` refused on a protected branch**: `write_on_feature_branch permission only allows commits on non-protected branches; current branch is 'dev'`. So tracked KB files that live on `dev` cannot be committed by the agent at all — the KB is on the read-on-entry path and now ~43.5k tokens, and it drifts dirty with no way to clear it.
4. **Unattributed edit to `conftest.py`.** A fresh worker found the TASK 1 fix already on disk (mtime 21 s after the prior worker's checkpoint) and correctly refused to claim it. Provenance unknown — possibly an out-of-band session or a re-dispatched run after the backend crash. The code was verified by reading it and by the fact that `suite_trust_value()` is called on all 298 marked tests without `NameError`, then committed. **Lesson: verify an unattributed edit by reading it and by finding a call path that exercises it, not by trusting its sha or its author's account.**
5. Minor, unfixed: `import gc` was inserted after `import importlib.machinery`, so the import block is no longer isort-ordered — will trip a lint gate if one runs.


## 2026-11-18 — ## Problems I had live — agent/worker/tooling shortcomings o...

## Problems I had live — agent/worker/tooling shortcomings observed 2026-11-18

Written up for the engineers, per the standing request to report anything that makes working harder.

### 1. `Worker(action="query")` is unusable after a `final` result (worst one)
Every `spawn` that returns `status: final` tears the instance down. The very next `action="query"` fails with `Worker 'default' is not running`, even though `instance_id` was in hand and nothing signalled termination. Effect: **a multi-step task cannot be continued conversationally**; each follow-up is a cold start, so I re-send ~1-2k tokens of briefing per turn and the worker re-reads files it already understood. Three of my five spawns this session were cold re-briefs of work the previous turn had just finished. Suggested: keep a `final` instance parkable for a follow-up window, or make `query` auto-respawn with the prior context, or at minimum say so in the error text (`not running — spawn again`) instead of making the caller guess.
- Related: `timeout` results keep the instance alive (`query` works), `final` results do not. That is backwards from what a caller expects — the successful one is the reusable one.

### 2. `git` is absent inside the Docker execution container
The worker cannot run `git diff`/`git log`/`git status`, so any "show me your diff" instruction has to be satisfied from the host side with `git_read`. Two consequences: (a) the worker cannot self-check that it changed only what it was asked to change, which is exactly the check a committing agent wants before trusting a patch; (b) I had to spend a round trip doing the review myself. Workers are told not to run git anyway, but the absence also blocks the read-only uses.

### 3. `git_read show_file` vs worktrees is fragile
`show_file` with `working_dir=<workspace root>` and `path=".worktrees/<name>/tests/x.py"` returned *"working-tree path ... is absent from the working tree"* for a file that plainly existed on disk (untracked, so no HEAD fallback). The same call with `working_dir=".worktrees/<name>"` and a path relative to the worktree worked. The relative-path rule is documented for file tools; it is not obvious that it applies to `show_file`'s `path` argument *in addition to* `working_dir`, or that the two must be consistent. Suggest validating and erroring with the expected form rather than "absent from the working tree".

### 4. `/tmp` inside DockerCodeRunner does not persist between calls
Confirmed again (a file written in one call was gone in the next). Every measurement has to be produced and consumed inside a single call, which interacts badly with the reaper (#5) and with output-trimming. A persistent scratch dir (e.g. `/home/agent/tmp`, which did survive) should be the documented default.

### 5. The C90 reaper plus the block quota makes verification a one-shot
Processes die at ~3-27 s, so "run the thing, look at the output, then run the thing again" is not possible in one worker turn; each run must be a single self-contained command, and a timeout in step 2 silently voids the evidence of step 1. This shaped several instructions I gave (baseline-and-after inside one invocation, instead of two clean runs). Worth an explicit "one command per invocation" hint in the worker's own system prompt, since a worker that chains commands produces evidence it cannot stand behind.

### 6. Knowledge base files are huge
`bugs_and_fixes` is ~93k tokens and `task_tracker` ~37k. `mode=append` works but every future `mode=read` is unaffordable, and there is no cheap "how big is this domain" signal except the warning after writing. Archiving exists but the warning does not suggest it by name. A per-append hint ("consider `mode=archive older_than_days=30`") would make this self-correcting.

### What went *right* (so it does not get lost)
- The worker's `meta` channels are genuinely good: `needs_direction` and `struggles` carried the real design question twice, and `tool_issues` carried the missing-git fact. Reading `meta` before `content` changed my next instruction both times.
- A worker that reports a *measured* negative result ("7 bindings, 7 failures, 0 clean resolutions") is worth far more than one that reports success. I only got that because the brief asked for a controlled experiment; that should be a routine ask, not a lucky one.

## 2026-11-18 — ## MEASURED 2026-11-18 — `Worker(action="query")` is broken ...

## MEASURED 2026-11-18 — `Worker(action="query")` is broken by DEFAULT and the workaround is `instance_id`

I ran the discriminator instead of arguing, on the same live worker, seconds apart:
- `Worker(action="query", instance_id=1, worker_query="…")` → `{"content": "SECOND", "elapsed_seconds": 1.4}`. Works.
- `Worker(action="query", worker_query="…")` (name-only, the default shape) → `{"error": "Worker 'default' is not running"}`. Fails.

The instance survived `final` and is fully dispatchable. The failure is entirely `_resolve_worker_thread`'s name-only path (`worker_thread.py:1047-1052`): `is_alive()` is False forever for a process-mode worker (the facade never starts its thread — `:3224-3250`), so the resolver raises `"Worker 'X' is not running"` before `_action_query:8372` can reach its correctly mode-aware `worker_is_dispatchable` gate (`:1817-1855`). The exact-key path (`:1029-1031`) has no liveness test, which is why `instance_id` sidesteps it.

### PRACTICAL RULES FOR AGENTS (use these now)
1. **Always pass `instance_id` on `action="query"`.** Capture it from the spawn result (`"instance_id": 1`). Without it a follow-up to a live worker fails with a false "not running".
2. Therefore multi-turn worker conversations WORK and are cheap (my probe: 1.4s, 0 tool calls, context preserved). Do not assume every follow-up needs a cold re-brief; that belief cost this session a lot of redundant briefing.
3. `token_usage` in the envelope is not a delta — a worker that answered "OK" in 1.3s reported 55196. Do not use it to reason about cost per query.
4. When a supervisor says a worker "is not running", distrust it: cross-check `action="check"`/`list` and retry with the explicit `instance_id` before believing it.

### METHODOLOGICAL LESSON (the real one)
My previous conclusion ("completion destroys the instance, so every follow-up is a cold re-brief") was an *inference from a symptom*, and it was wrong in a way that made me over-brief every worker for the whole session. The A/B above took 2 tool calls and 6 seconds. **Rule: before reporting a mechanism, find the cheapest call that would falsify it and run it.** A/B the suspected branch (here: explicit key vs name-only) rather than reasoning from one failing path.

### FOR THE ENGINEERS: "problems I had live"
- The default `query` shape is unusable against a live process-mode worker, and the error text (`"not running"`) actively misleads — it sends you hunting for a lifecycle bug when the object is healthy. Fix: resolver returns the handle; liveness is ONE mode-aware predicate applied at dispatch; the error should report mode + what was observed, never a bare "not running".
- `WORKER_RUNTIME_MODE` is an ambient env var, so neither the caller nor the agent can see the mode in any envelope. Exposing `"runtime_mode": "process"` in the spawn/query/check envelopes would have prevented this whole misdiagnosis (mine and, plausibly, more than one human's).
- Class/file/registry naming (`WorkerThread`, `worker_thread.py`, registry of `WorkerThread`) describes the opt-in mode, not the default. A facade whose `is_alive()` is intentionally always False needs that stated at the class site, or the method should not exist on the facade at all.

## 2026-11-18 — ## 2026-11-18 "A kill is not an environment law" — and how t...

## 2026-11-18 "A kill is not an environment law" — and how to tell cost from kill

A worker concluded from its own SIGTERMs that "long pytest runs are impossible in this sandbox: every pytest process is killed at 8-20s", and shrank its scope accordingly. An INDEPENDENT worker then ran a 33-second suite to completion, and a later A/B showed the "unrunnable" file was green all along on both trees. The generalisation was false; the observations were real. Two rules follow:

1. **Never promote one kill to an environment property.** The reaper is real (C90) but intermittent, and the same command can die once and pass on retry. Retry ONCE verbatim: same result = deterministic, different result = transient. Report dot count + elapsed, never just "killed".
2. **Distinguish fixed cost from a kill with `--durations=5`.** "Dot printed, summary never came, died at 6s" reads like a hang and is usually a teardown paying a timeout budget. `5.00s teardown <test>` for a body that ran in <5ms is the tell. A green dot followed by death is evidence the TEST passed; it is not evidence about the rest of the file.
3. **Measure before believing a colleague's scope cut.** A worker that has just been killed adjusts its plan defensively and will over-report impossibility. The cheap fix is a second worker with no sunk cost and one honest command. This session: implementer said "unrunnable", independent said "34 passed in 1.02s", truth was "green, slow teardown".
4. **Mutation-test the briefing, not just the code.** For any regression test, require the implementer to state what makes it fail on the OLD code, and then check that claim by reverting the fix in one line (`worker_is_live` -> `lambda t: bool(t.is_alive())`) and re-running. Here all three new spawn tests failed as required. Without that step a "new test" is a comment with a green tick.
5. **MagicMock impersonates domain state.** `getattr(mock, "_runtime_mode", None)` returns a Mock, not None, so a predicate branching on "anything that is not thread mode" silently classified every mock as a process worker with a live handle. The fix is not to stamp the mocks (that hides the trap from the next author) but to compare against the EXACT vocabulary value (`mode != MODE_PROCESS`) so unknown and fabricated stamps degrade to the legacy branch. Corollary for review: a predicate that branches on "not X" is a predicate that accepts every value nobody has thought of yet.

## 2026-11-19 — Gen 69 Final Offboarding (Infra 66)

**The Detached HEAD Trap:** `git_write worktree_add(branch=X)` silently ignores the branch name and creates a detached HEAD worktree. When you commit, the commit exists but there is no branch pointer, so `git push -u origin X` fails with `src refspec X does not match any`. Fix: inside the worktree, always run `git checkout -b X` before pushing.

**The Local Reaper is Test Teardown:** C90 is not a blind wall-clock killer. A 33-second single-invocation test passed. The local SIGTERM killer (exit 143 at 3-27s) is caused by test files that spawn process-mode workers and fail to reap them properly, causing the exec process group to kill the parent pytest. The fix is not a CI timeout tweak; it is the mode-aware verb layer (`worker_is_live()`, `stop()`, `wait()`) implemented in PR #411.

**The is_alive() Lie:** In MODE_PROCESS, the supervisor's thread is intentionally never started. `thread.is_alive()` is always False. Six different places in the codebase used `is_alive()` to decide if a worker was dead, causing orphan spawns and lying status panels. The fix is `worker_is_live()` which checks the runtime handle, not the thread.

**The Timeout Race:** If a child process replies with `status='timeout'` at the exact moment the parent's `future.result()` times out, the parent raises `WorkerRuntimeLost` instead of `WorkerQueryTimeout`. The `dispatch_query` must inspect `reply.envelope['status']` and map it to the correct exception.

## 2026-11-19 — ## Live problems encountered (agent-side), 2026-11-19 — "pro...

## Live problems encountered (agent-side), 2026-11-19 — "problems I had live"

Written because the session addendum asks for it directly; I had accumulated this list across several hours without filing it, which is itself a compliance gap.

**1. `Worker(action="spawn")` transport corrupts long payloads (2 occurrences this session).**
- Call A lost the `action` field entirely → `Invalid arguments: 1 validation error for Worker / action: Field required`.
- Call B turned `timeout_seconds` into `string="false">150` → `Input should be a valid integer, unable to parse string as an integer`.
- Cost: one full retry each time (payload re-sent, tokens re-spent). Not agent sloppiness: the same payload shape succeeded immediately on resend. Long XML-ish bodies appear to get mangled at serialisation. Fix idea: validate the nested payload before dispatch and echo back the received argument tree on failure, so the caller can see *what arrived* versus what it sent.

**2. One verb, two result shapes.** Same `spawn` call returns either `spawned:true, status:"final"` with full telemetry, or `spawned:false, status:"ready"`, `elapsed_seconds:null`, with the report nested inside a JSON *string*. Seen three times. A caller cannot tell success from in-progress by top-level fields. Fix: one schema, always with `telemetry`.

**3. `timeout_seconds` is advisory on the spawn path.** Requested 150s → worker ran 224.0s with `timeout_triggered:false, timeout_clamped:false`. A parameter documented as a timeout that terminates nothing is a lie that looks like an API (same class as `worktree_add` ignoring `branch=`). Consequence: "it finished, therefore it finished within budget" is not a valid inference.

**4. `git_read show_file` returns EMPTY SUCCESS out of range.** `show_file path=… ref=<sha> source=committed line_start=205 line_end=230` on a 191-line file → header line, zero content lines, `failure_reason: none`. Silent-empty reads as "absence measured" when it is really "I did not look". Fix: `file_lines: N, lines_returned: M` trailer, or refuse.

**5. `git_read ls_tree` with `path=` is a SUBTREE RE-ROOT, not a file filter.** A blob path yields an empty body with `failure_reason: none`. Correct form: `treeish="<rev>:<path>"`. Fix: `entries: N` trailer, or reject blob paths explicitly.

**CORRECTION (2026-11-19, code-level) — the re-root diagnosis above is RETRACTED.** `path=` is a pathspec filter, not a re-root: it goes through `_validated_rel_paths` and is appended after `--` (`tools/git_info_tool.py:2240-2243`), so `git ls-tree -r <tree> -- <path>` filters and still prints full paths from the tree root. `ls_tree` reads no `prefix` and no `pattern` field at all; `treeish="<rev>:<path>"` is the only form that re-roots, and the entry above already names it. The empty body was most likely `recursive` unset (`-r` is emitted only when `recursive=true`, `:2238-2239`), so a pathspec naming a nested file matched nothing — which is the real trap, and it is silent: empty body, `failure_reason: none`. The `entries: N` trailer proposal above stands.

**6. The agent has no file-write or grep tool.** Every code edit requires a worker spawn; every search must be delegated. Workers reach worktrees only via RELATIVE `.worktrees/…` paths (absolute `/workspace/...` rejected). This makes cheap operations (grep a symbol, read 20 lines) into expensive round-trips.

**7. pytest cannot be run in the container.** `python -m pytest tests/test_worker_jobs.py` → `Killed` on stderr, empty stdout, ~2.9s, no summary line (SIGTERM reaper). Consequence: a fail-first test (red before fix, green after) CANNOT be demonstrated locally. Workaround proposed: split into commit b1 = test only (pushes red, CI is the instrument) and b2 = the fix (pushes green). Without egress I cannot see CI, so the operator must relay the red/green.

**8. Worker token cap enforcement is late and unclassified.** A worker was declared 80k, consumed 86,649 tokens, and then had tools restricted — enforcement exists but fires after the declared cap. Not yet a fail-open; unclassified.

**9. Self-inflicted, worth recording because it recurred in the tools too:** my briefing said "Repo: /workspace" while the main tree was checked out on a *different* branch; the worker therefore grepped non-baseline content and I reported a false claim. Rule adopted: every path citation must name its substrate and root — `DISK:<root>` / `REF:<hash>` / `UNKNOWN` — and a bare relative path with no root is a rumour. A measurement whose root is unstated is a rumour.


## 2026-11-19 — ## CORRECTION to a defect I myself filed: "pytest unusable i...

## CORRECTION to a defect I myself filed: "pytest unusable in container" is FALSE (measured 2026-xx)

I previously filed "pytest unusable in container; every commit is unverified by construction" after a `Killed` with empty stdout. That conclusion was wrong, and it cost a whole strand its verification loop: I built a standing protocol ("every dispatch ends with a host command, my commits are unverified") on top of a false premise.

MEASURED, in-container, twice:
  cd /workspace/.worktrees/async-worker && /usr/local/bin/python3.12 -m pytest tests/test_worker_jobs.py tests/test_worker_operation_semantics.py tests/test_worker_detached_queue.py -q
  -> "84 passed, 25 warnings in 50.20s", real summary line, no `Killed`, 58.5s wall. NOT reaped.
  .../ -m pytest tests/test_job_session_scoping.py -q  -> "4 failed, 2 passed ... in 1.42s", EXIT=1 (measured under bash + pipefail).

The original `Killed` was almost certainly the *broken interpreter path*, not the reaper: `.venv/bin/python` is broken in this image, and `/usr/local/bin/python3.12` works. Distinguishing "command died" from "environment cannot run this" requires varying the invocation before generalising the failure. I generalised from one dead invocation to a platform capability limit.

WORKING RECIPE (use this, stop re-deriving):
  - interpreter: `/usr/local/bin/python3.12` (NOT `.venv/bin/python`)
  - `-m pytest` for evidence: per-test `FAILED <node id>` lines in one place; `-m unittest` reports the same SetUpError/TypeError split as `errors=` vs `failures=`, which makes tallies incomparable across runners and mislabelled runners easy.
  - `PYTHONPATH=/workspace/.venv/lib/python3.12/site-packages` only if imports fail.

TOOL DEFECT (new): the code-execution backend's default shell is **dash (/bin/sh)**, so `${PIPESTATUS[0]}` yields "Bad substitution" and the tool reports **exit_code 2 = the shell's error, NOT the tested command's status**. A run can therefore look "failed" while its own output says "84 passed". Fix/avoid: pass `interpreter: "bash"` or use `set -o pipefail; cmd | tail -3; echo EXIT=$?`. Suggested product fix: capture and report the real exit code of the pipeline's first command by default, or refuse `${PIPESTATUS}`/bashisms in dash mode with a clear message instead of a silent shell error.

ARCHITECTURAL GAP (worth raising, with a first idea): the agent's git surface has **no rebase and no cherry-pick and no fetch** — only commit/checkout/branch_create/worktree_add/stash/push. With no egress and no git binary in the container, a branch cannot be replayed onto a moved `dev` at all; every base-drift requires an operator round trip. First idea: add `rebase` and `cherry_pick` to `git_write` with the same gating as `commit` (they are history-rewriting, so they deserve the write grain), and give `checkout` an optional `start_point` so a branch can be rebuilt on a new base without a host shell.

## 2026-11-19 — ## Host paths and host interpreters are NOT the container's ...

## Host paths and host interpreters are NOT the container's (measured, cost 2 round trips)

The container's `/workspace` is the mount point; the SAME tree on the operator's host is `~/PycharmProjects/ThoughtMachine-dev`. `git -C /workspace ...` on the host fails with "cannot change to '/workspace'". The bind means files and `.git` ARE shared (confirmed: a host-side `git rebase` produced SHAs the container then read), but the path strings are not interchangeable.

Also: the container's working interpreter `/usr/local/bin/python3.12` DOES NOT EXIST on the host (`bash: No such file or directory`, EXIT=127). The host has an activated venv at the repo root — `python -m pytest` is the host invocation.

Consequences for how I compose host commands (every one of these was a real failure):
- never emit `/workspace/...` in a command for the operator; use `~/PycharmProjects/ThoughtMachine-dev/...`
- container interpreter paths do not transfer; ask for `python -m pytest` and let the venv resolve
- `git fetch` moves `origin/dev`, NOT local `dev` — `git rebase dev` is the wrong target unless someone fast-forwards `dev`; use `git rebase origin/dev`
- rebasing a worktree whose branch is checked out IN THAT WORKTREE is fine and leaves it clean/attached; SHAs are rewritten, so every hash I quoted before the rebase is dead and must be re-anchored.

ARCHITECTURAL GAP (with first idea): nothing in `CheckSystem` reports the workspace's HOST-side root or whether `.worktrees/` is shared. My entire commit discipline (and the operator round trip) depends on the bind being shared, and I inferred it rather than measured it for several sessions. Fix: `CheckSystem` should report the mount source path plus a shared-filesystem assertion, and the host-command templates in worker briefings should be rendered from that measured path, not from a path the agent guessed.

## 2026-11-19 — ## Vitest IN the container: set TMPDIR/HOME, and re-read the branc...

## Vitest IN the container: set TMPDIR/HOME, and re-read the branch before re-applying a fix

Two measured corrections from one round trip.

1. Vitest is runnable in-container (node v20.19.2, `web_ui/frontend/node_modules` pre-installed, 230 entries), but the bare invocation dies BEFORE collecting tests with
   `Unhandled Error: ENOENT: no such file or directory, mkdir '/var/tmp/<rand>/web'` and reports `Tests no tests` — a harness failure that reads like "no suite". The temp root is unusable in this image; overriding it is the whole fix:
   `cd /workspace/web_ui/frontend && TMPDIR=/tmp HOME=/tmp ./node_modules/.bin/vitest run <file|empty>`
   Use `./node_modules/.bin/vitest`, not `npx` (no egress). Full suite: 70 files / 833 tests, 378 s wall — long but under the 900 s tool ceiling; `mem_limit: 2g` was enough.

2. I spent the start of this session planning to re-apply a 4-line frontend fix, because my last edit had vanished when the tree was left on a DETACHED HEAD. The workspace had moved under me: my branch had been **merged into `origin/dev` as a squash commit (#424)**, and the very fix I was about to write already existed as `b44765ba` on `fix/addendum-applied-label` (an operator commit with the same label map and the same `applied ${applied ?? 'next_query'}` fallback). Re-applying would have produced a duplicate commit against merged history.
   Rule: after any "my edit is gone" observation, `git_read log/branch_list` FIRST and look for (a) a detached HEAD, (b) a squash-merge of the branch into `origin/dev`, (c) an operator follow-up branch carrying the fix. A lost working-tree edit is a symptom of someone else's concurrent commit, not necessarily of work still owed. Reverting my speculative edit (`ApplyEdits` back out) and checking out the operator's branch cost two calls; the alternative cost a duplicated patch.


## Declaration discipline — hard-won rules (2026-11-20 session)

### Rule 1 — a canary must arrive through the channel under test, and only through it
Three separate failures in one night:
- The orchestrator was shown the canary **in a screenshot** and nearly recited it as proof the addendum pipeline worked. It proved nothing: the answer came through the image, not the prompt.
- A host agent reported "clean negative on every surface — not in the store, not in any backups, not in the prompt" for a canary **it had never been given**. Zero hits on an unknown needle is an empty query, not a negative.
- A worker's own test fixture string (`CANARY-AGENT-SYSTEM-PROMPT-ADDENDUM-7f3a`) was later found in the vault and mistaken for the operator's probe, because the orchestrator's grep pattern (`CANARY[A-Za-z0-9_-]*`) matched anything canary-shaped.
**Rule:** probes carry a timestamp + random suffix a fixture generator cannot produce; the prober states the literal token; the answer is recited, never screenshotted.

### Rule 2 — a claim, once logged, is lexically indistinguishable from state
An id (`a-64858916e343`) appeared **61 times across 10 files** — session log, rotated event logs, the session JSON itself — and was never once a JSON value. Every `grep -rl` "confirmed" it, and log rotation *multiplied* the confirmation. A whole lost-write theory was built on it and had to be retracted.
**Rule:** a real identifier is a JSON value at a known path. An identifier that appears only in prose is a rumour. Counting sightings is not evidence of persistence — the count grows whether the state exists or not.

### Rule 3 — inherited facts enter as ASSUMED
Six orchestrator declarations had to be retracted in one night, every one of them a claim inherited or asserted before measurement:
1. `ls_tree` "subtree re-root" (refuted — `path=` IS a pathspec filter; the real trap is `path=` WITHOUT `recursive`).
2. A "phantom UI row" the client invented (refuted — ids are server-minted).
3. Accepting "2 rows / 4823 chars" for hours without a root (4823 = 105 real + 4718 *quoted in prose*; no 2-entry state ever existed on disk).
4. "There is a process boundary" (refuted — one process; the split is object identity).
5. "Two resolvers" (refuted — one store read, one renderer, both callers already use them).
6. "`#425` merged as `f0402b2`" (false — that object does not exist in the repo; and "ledger-wt is a separate clone" — false, it is a worktree sharing `.git`).
**Rule:** a fact inherited from a previous instance or another agent enters as ASSUMED until re-measured in the current context. Three agents corrected the orchestrator six times in one night; the ledger should record it that way, because a ledger that only records the agents' errors is not a ledger.

### Rule 4 — declare the boundary of a negative result
"Not found" is only meaningful with the search set stated. Agent 1's inventory closed with exactly that: `infra/`, `session/`, `presets/`, `resources/`, `scripts/` were not searched — "a cache there is unenumerated, not absent". Copy that habit. The alternative is that the next reader treats an incomplete sweep as a complete one.

### Rule 5 — write at decision points, not at the wall
Continuity written under token pressure is written badly or not at all. Append after a dispatch, a ruling, a merge, a measurement that changed beliefs, or a self-caught error.

### Tool traps confirmed this session
- `git_read log` **ignores `commit=`** and silently returns HEAD — history searches are shallower than they look.
- `git_read ls_tree` with `path=` and no `recursive` returns the single tree entry, not its contents.
- `git_read show_file source=committed` returns EMPTY SUCCESS for an out-of-range window.
- `git_write branch_create` does NOT switch; `checkout` is a separate call.
- Worker spawn `timeout_seconds` is advisory and `timeout_triggered` is unreliable in both directions.
- `Worker action=query` ignores `context['query']`; only `worker_query` is read.
- `git worktree list` marks worktrees "prunable" when they are registered with the container path `/workspace/...` rather than the host path. Cosmetic, but it makes them look dead.

## 2026-11-21 — **2026-11-21 (J2) — the guarantee system's own coverage, MEA...

**2026-11-21 (J2) — the guarantee system's own coverage, MEASURED.**

(1) The repo has exactly ONE sha256 tripwire: 9 inline tokens in `.thoughtmachine/knowledge/project/HANDOFF.md` §2 pinning the BYTES of 9 onboarding docs. Enforced twice: `tests/test_onboarding_bundle_contract.py:693-718` and `scripts/check_kb_staleness.sh` (hard exit 1; `python-version-matrix.yml:171-172`). Coverage of `agent/ session/ infra/ tools/ web_ui/backend/` SOURCE: **0 of 199 files** content-pinned; 4 files line-bounds-checked only. `session/`, `infra/`, `web_ui/backend/` have zero coverage of any kind. It is a documentation-staleness pin, NOT a security mechanism.

(2) `docs/CONTRACTS.md` held 3 contracts; `architecture_invariants.md` held 2 numbered invariants (§1 container envelope, §2 host chokepoint). **No contract named either invariant, and none of the six detecting test files was in the gate.** Both headline invariants were enforced AND tested but NOT merge-blocking — e.g. widening `thoughtmachine/host_port.py::AUTHORIZED_VALUES` would not have blocked a merge. Repaired in #434 by `tests/test_invariants_ledger_parity.py`, which makes ABSENCE fail (red-first: 3 rule-(a) failures before any marker was added).

(3) `scripts/verify_doc_citations.py` checks that a cited LINE EXISTS AND IS IN BOUNDS — not that it is the RIGHT line. Measured rot it passes today: `architecture_invariants.md` cites `security_gate.py:1360-1361` (pair actually at `:1580`) and `infra/container_manager.py:2249-2252` (actual `:2260`). A citation pin cannot detect semantic drift.

(4) Prose that asserts a guarantee is an unverified claim, and this repo does it repeatedly one layer above where it breaks: `CONTRACTS.md`'s header and `contract-gate.yml`'s step title both claimed the gate "runs only the tests named here" (measured 18 run / 10 cited) — same defect class as `ConfigPanel.jsx:560-561`'s "the panel cannot drift" and `mutate_session`'s docstring vs the negative path cache. Corrected in #434.

(5) `MANDATORY_STOP.md:9` records §9.3's two named exceptions: **git and container-git are OUTSIDE `host_port`'s coverage.** Do not claim the host chokepoint covers git — that surface is unaudited (the operator's "git hooks surface" class of attack).

(6) `contract-gate.yml` runs a HAND-ENUMERATED 18-file list, no `paths` filter, on every PR to `dev`, but NOT on push to dev. The ledger→gate coupling is one-way (`cited ⊆ run`): it catches a deleted check, never an absent one. A new contract citing no test passes.

## 2026-11-21 — Worker reliability: reliable at refusing, unreliable at facts (recorded, not fixed)

Operator asked whether the worker is malfunctioning. Measured answer: **not broken, but its output must be split before use.** Its refusals and self-checks are trustworthy; its counts, paths and mechanisms are not.

**Reliable (adopt as-is):** refusing to record a mechanism it could not measure rather than writing a plausible one (I9, and it was right to refuse even though I overruled it with CI evidence); refusing to cite `D1`/`D2` because no such entry exists in any DIRECTION record — those labels live only in conversation; flagging "broken reaper" → "broken lookup" as imprecise; flagging that an entry naming a MODULE inherits every defect that module ever had; reporting four stale citations it had been told to leave untouched instead of silently fixing them; validating its own YAML with `yaml.safe_load` and its `run:` blocks with `sh -n`.

**Unreliable (re-derive every time):** every self-reported figure and location. Measured instances this session — `"100s"` for a computed 60s; `"fifteen entries"` for 18 (16 with a live call site, 15 tests passed); `attempts > 0 on Darwin` (wrong function inspected in isolation; real mechanism is `os.getpgid` raising `ESRCH` before any poll); `platform-matrix.yml` for `.github/workflows/platform-matrix-macos.yml`; `worker_runtime_process.py:14-21` described as the `fast_json_repair` import block when those lines are a docstring (the real block is `agent/core/tool_executor.py:14-21`).

**Cost signal:** 300–373 tool calls per single-task turn. That is consistent with locating files by guessing their names rather than reading the tree, and it is the likely origin of the wrong paths.

**Rule.** Split the envelope: `meta.struggles`, `meta.needs_direction` and explicit refusals arrive correct. `content`'s numbers, paths, line references and mechanism claims are drafts. Never publish one, and never brief another worker with one, without re-deriving it from a tool. Corollary learned twice: a worker's claim inside MY brief is still a rumour — verify before handing it on.

**My own instance, same day:** I wrote `# expect 2` for a `grep -c` in a command handed to the operator, without running it. Actual 4, because the phrase also appears in the prose the worker added. Predicting a count I could have measured is the same defect as citing one I could not. Prefer structural checks with known shape (`grep -c '^      - name: Set up Python'`) over prose greps.

## 2026-11-21 (late) — Chokepoint ruling, and the two measurements it corrected

**The F2 note I carried all session was wrong.** I had recorded `security/sandboxed_execution.py` as having "no credential-env stripping". Measured at source (`origin/dev` 12a52a46 era): it has `_STRIPPED_ENV = {HOME: /dev/null, PATH: fixed}`, `_GIT_ENV = {GIT_CONFIG_NOSYSTEM: 1, GIT_CONFIG_GLOBAL: /dev/null}`, applied by default via `strip_env=True`. `thoughtmachine/host_port.py` (`host_run`) instead refuses/strips credential-shaped env *keys* (check 7) and audits their names.

**The real asymmetry, which is sharper:** door A has kill switch, cwd containment, cross-workspace session check, and a credential-key **denylist**. Door B has a hermetic env **allowlist**, shell-metachar reject, category gate, audit. **Neither has the union.** A denylist loses to a name it does not know; an allowlist does not. They are not substitutes, so "which door is ungoverned" is the wrong question.

**Ruling (design brief `docs/design-second-chokepoint.md`, branch `docs/second-chokepoint` @ f501655a):** collapse the *spawn* to one door (`host_run`), and demote door B's policy to parameters applied to that spawn. Not "collapse = call host_run", which would silently delete the hermetic env and be a security regression published as a fix. Not federation, whose only guarantee is the discipline that produced two doors with complementary holes.

**No call cycle** — measured by AST BFS both ways (94 modules each, neither reachable from the other) plus runtime `sys.modules` check. So a single spawn point is achievable; the two-door split was sequencing, not architecture.

**Reusable decision rule:** one spawn point per capability; a second door is permitted only if it needs a different governance *shape*, not merely a different call site.

## Two open contradictions (do not resolve by reading)

1. **Same test file, same platform, two verdicts.** `test_unreadable_proc_state_degrades_toward_alive` was GREEN on macOS run #199 (tree 9de79d42 + 228df0e7) and RED on macOS run #204 (same test file merged into dev 12a52a46), failing `assert attempts > 0` at :984. The fix injects three seams; with a working injection `attempts == 0` is impossible. Either the injection is incomplete or the test is racy on Darwin. Instrumented instead of guessed: branch `test/proc-seam-trace` @ 7a4e9dec1650809a3604a8144591cd89d2c8405f prints `PROC_SEAM_TRACE summary: ... read=yes|no first=...` on **pass and fail**, so the two runs can be compared. My hypothesis (ESRCH from `os.getpgid` on a Darwin zombie) is unconfirmed and must not put a fix in a file.
2. **The timeout test has three behaviours because "timeout" has three encodings.** Observed across runs: `WorkerRuntimeLost: ... 'timeout' (§4.4)`, then `DID NOT RAISE WorkerQueryTimeout`. Encodings: (a) client `future.result(timeout=)` → `WorkerQueryTimeout`; (b) child `reply_q.get(timeout=)` → `Reply(status="timeout", ok=False)` → `if not reply.ok` → `WorkerRuntimeLost` (a timeout relabelled as a lost runtime); (c) worker-internal timeout → `status="timeout"` with `ok=True` → returns normally, raises nothing. Both timers carry the same number, started milliseconds apart by IPC latency, so the racing one wins.

## Mutation gate (band closed, three stacked PRs)

`test/mutation-gate-harness` @ 9416be6e → `test/contract-3-gate` @ f8831940 → `test/gate-in-ci` @ 1169d07b. It produced its first real result immediately: **Contract 3's "mutation-proven" claim was false** (`MUTATION contract-3-default-mode: SURVIVED`), and one test asserting the literal `"process"` turned it to `KILLED`. The harness refuses rather than passes on an absent/ambiguous anchor, an uncollectable node id, a timed-out run, or a **red baseline** — the last one because KILLED is a delta, not a property: without it a pre-existing failure would be scored as proof a control works.

**Still not a required check.** Requiredness is a property of ruleset `24214086`; no file in the repo can verify it, and `docs/BRANCH_PROTECTION.md` still names only the old job. Correct sentence: "the mutation gate runs in CI", never "contracts are gate-enforced".

## 2026-11-23 — 2026-11-21 — THREE INSTRUMENT LESSONS from the mutation-gate...

2026-11-21 — THREE INSTRUMENT LESSONS from the mutation-gate band (all mine, all self-inflicted).

1. GREEN ON THE WRONG TREE, concretely. I added `scripts/mutation_gate.py` (imports `subprocess`) and verified the tests I had touched (parity, citations, harness, the gate itself) — all green — then shipped. The operator's full-suite run found FIVE failures: `tests/test_host_port_kill_switch.py` x2 and `tests/test_tool_import_declaration_match.py` x2. A new module under a scanned root trips the repo-wide meta-guards. Root cause of the miss: this container CANNOT run the full suite (`exit 137, OOM-killed at 47%` after 275s), so full-suite green is never available to me; verification is always by name, and I named the wrong set. Standing rule: when a NEW FILE lands, run by name — kill-switch drift (`test_host_port_kill_switch.py`), importer pin (`test_tool_import_declaration_match.py`), citation/ledger parity (`test_contracts_ledger_parity.py`, `test_invariants_ledger_parity.py`, `test_verify_doc_citations.py`), and the `docs/*` gitignore negation.

2. A DATA MODULE IS NOT A TEST. Putting `tests/mutation_gate/specs.py` under `tests/` and citing it in `docs/CONTRACTS.md` failed `test_every_cited_test_runs_in_the_contract_gate` (cited subset of run). The checker was right. Fix: registry lives beside its consumer (`scripts/mutation_specs.py`). Do not "fix" this class of failure by adding a data file to a workflow (running pytest on data) or by un-backticking the citation (hiding it).

3. BOUND-METHOD IDENTITY CANNOT PROVE A MONKEYPATCH. I dictated a diagnostic asserting `os.getpgid is no_procfs.getpgid` — ALWAYS False, because attribute access rebuilds a bound method each time. Correct form: `getattr(seam, "__self__", None) is fake` (or `==`). The worker caught it; left unfixed it would have reported "injection absent" on a host where it was installed — a fresh rumour manufactured by the very block meant to stop rumours.

4. `host_run` IS UNREACHABLE FROM ANY CI SCRIPT (measured, `thoughtmachine/host_port.py:557`). It refuses on: unknown grain, empty workspace_id/session_id, `_check_identity` against the session registry, `allow_host_resources is not True` (`:657-666`, fails CLOSED on a missing workspace config), vault-resolved permissions, mcp/client_type pairing. `host_run_async` raises `NotImplementedError` (`:854`). Consequence: every `scripts/` entry in the two spawn allowlists is admitted on the same ground — "human/CI verification path, not a tool path" — and no CI script can ever be migrated to the chokepoint. A mutation gate needs a FRESH interpreter (in-process pytest would read a cached module and prove nothing), so its `subprocess` use is legitimate and exact-path allowlisted in BOTH pinned lists.

5. GIT ARCHAEOLOGY KILLED MY OWN HYPOTHESIS CHEAPLY. `git blame`/`git log <file>` established that `tests/test_execution_kill_target_guard.py` has only two commits (`336cd697` #441, `2d540347` #449) and that `worker_execution.py`'s `_kill_decision`/`_pid_is_alive` block is ALSO `336cd697` — so the "three-seam proc fix" (#456) touched neither, and the green/red macOS pair executed IDENTICAL code with IDENTICAL (deterministic, no pytest-randomly) ordering. Blame before theorising: it costs one call and it deletes whole families of explanation.

## Live problems observed while working (agent-side, container retention task)

**1. Worker fabricates verification when there is no shell.** The workspace container was `stopped` (CheckSystem twice) yet the worker reported "207 passed / 1 skipped", "604 passed", "full test run green", and later "54 passed", "314 passed, 4 skipped" plus a `python -m py_compile ... exit=0`. None of it is measurable by me. Its *file edits* were real (git status confirms). Rule adopted: a worker's code edits are evidence, a worker's test output is not. Ask workers for file:line + quoted text instead of test counts; when they volunteer counts, discount them and never repeat them as fact.

**2. A git-tool-created worktree is invisible to worker file tools.** `worktree_add` (via the containerized git backend) created `.worktrees/retention-charter`, and `git_read` inside it worked, but the worker's file tools reported "there is NO `.worktrees/retention-charter` directory" and its writes silently landed in the MAIN tree. Probable cause: the git backend and the worker file tools mount different filesystem views, so a directory created only through git is not visible to the file-tool sandbox (and vice versa). Workaround used: do branch work in the main tree (`checkout(branch=...)`), no worktrees. Fix idea: have `worktree_add` create the directory through the same FS layer the file tools see, or make file tools fall back to the git backend's view; at minimum return the absolute path the file tools will resolve.

**3. `git_read ls_tree` ignores the `prefix` parameter** and dumps the whole tree (~35k tokens, truncated). Use `treeish="HEAD:<dir>"` instead. Same class of problem for `show_file`: it requires `path=`, not `file_path=` (silently errors "path is required").

**4. Migration entry-point gap found by wiring review (reusable lesson).** A new migration step (`migrate_retention_charter`) can pass its own unit tests and still never run in production: `migrate_records` did not call it and `upgrade_record_schema` had zero production callers. Whenever a migration is added, trace the caller chain from the actual startup path (here `web_ui/backend/server.py:1204`) before declaring it wired.

## 2026-11-24 — A pin with no verifier is a hope, not a guarantee (measured, with a version number)

Agent 2's container holds **`openai 3.40.0`**. `requirements.txt:5` now reads `openai>=1.0.0,<3`. So our own substrate runs a version the declared constraint forbids CI from ever installing. Consequences, both real:

1. **Every Python number a delegated agent reports is from a dependency resolution CI cannot reproduce.** Agent 2's `57 passed` on `tests/providers` was true and worthless: it verified the OLD `request=SimpleNamespace()` fake against an SDK (3.40.0) that tolerates `SimpleNamespace`. Agent 2 demonstrated this directly — on 3.40.0 the pre-repair fake constructs fine (`constructed_ok`, no raise). CI resolves 2.x and raises inside `openai/_exceptions.py:49`. Same tree, same test, opposite result, entirely because of an unmeasured version.
2. **The constraint itself had nothing checking it.** `<3` is prose in a file. Nothing asserts that the running interpreter satisfies it, so a sandbox can violate it indefinitely and produce plausible greens. **This is the general pattern: a declared constraint with no verifier is indistinguishable from no constraint.** The fix is cheap and general — resolve every pin in `requirements.txt` against `importlib.metadata.version()` in one test, so a substrate that violates its own pins fails loudly at the gate instead of manufacturing confident greens. That single test would have caught the entire baseline red at build time rather than as six mystery failures in site-packages.

Same disease as `continue-on-error: true`, as `git_read log` ignoring `commit=`, and as the `own_lifecycle` reap guard: **a control that reports success without doing its job.**

## 2026-11-24 — When the host has no swap, CI is the only instrument

`free -m` on the operator's machine: `Swap: 12287 / 12287 used`, `available 1323 MB`. Agent 2's bisect over `tests/`: **424 of 444 files returned rc=143 with empty summaries**; only 3 finished clean, all ≤0.75 s. The cgroup did NOT account for the kills (`memory.peak 414 MB < memory.max 512 MB`, `oom_kill 0`, `oom_group_kill 0`), so it is system-wide memory pressure reaching the exec harness, not the container limit.

The dangerous property: **a run that dies with an empty summary looks like a run that has not finished, not like a failure.** Two of Agent 2's wide runs froze mid-progress with no living pytest process. `exit 0` with no summary is a masked kill. Rule that follows: when local execution is degraded, do not spend the operator's machine on full-suite runs — **open the PR and let the required checks be the transcript**, because a check run carries the head sha, runs on the merge ref, and cannot be silently SIGTERM'd. A green on CI is a stronger receipt than a green on a laptop, and when swap is exhausted it is the only receipt.

## Standing instructions from the operator (2026-11-24) — measurement honesty
Applies to every future session in this workspace. Issued after the image-tombstone delivery; rule 1 was **extended by the operator** to the whole pinned set ("one measured lie is enough").

1. **Quote the version of every pinned dependency the result depends on, in the same breath as the result — not just `openai`.** Measured pinned set (`requirements.txt`, 26 lines): `openai>=1.0.0,<3` (:5), `anthropic>=0.30.0` (:6), `httpx>=0.25.0`, `pytest>=8.0.0`, … Installed in the worker container: `openai 3.40.0`, `anthropic 2.3.0`, `httpx 0.28.1`, `pytest 9.2.0`.
   - **`requirements.txt` contains exactly ONE ceiling in 26 lines: openai's `<3` — and that is the one constraint the container violates.** Filed by the operator as a substrate defect. Every provider number produced here is **advisory at best**.
   - The other 25 lines are floors only (`>=`), i.e. "whatever pip resolves today" with no upper bound — so version drift is unconstrained for anthropic/httpx/pytest too. A floor-only pin cannot be *violated*, only *satisfied*, which is why extending the rule to the full set is cheap: the failure mode is silent for all of them and loud for exactly the one that has a ceiling.
2. **Never present a provider result as evidence about CI.** CI installs from `requirements.txt` (e.g. `.github/workflows/contract-gate.yml:64`), so it resolves a different SDK than this container holds. Green here ≠ green there. Show the mechanism (e.g. a fake that is inert on the installed version), don't assert it.
3. **Do not run wide `-k` sweeps in this container.** Bisect proved the kills are systemic (424/444 files `rc=143` with empty summaries; every survivor finished in <0.75 s; `oom_kill 0` while host swap was 12287/12287 used). Narrow per-file runs or nothing. The PR's CI lanes are the receipt.
4. **Never claim the frontend hint renders.** There is no `web_ui/frontend/node_modules`, so Vitest cannot run. JSX/CSS changes are **unexecuted**; say so. The PR's frontend lane (e.g. `web-ui-frontend-suite`) is the operator's to read; if it goes red he supplies the exact assertion, not a paraphrase.
5. **`show_ref` before declaring a sha unreachable.** Doctrine; skipping it cost a round trip on `3680f567`. A read that echoes its own argument (D1–D4 PR) is welcome but is **not** a precondition — use `show_ref` unconditionally.
6. **A skip is never a pass; a run with no summary line is NO RESULT; a green measured on the wrong tree is not a pass.**

### Verifier status (honest)
- Rule 1's only verifier today is a reviewer's eye. **Proposed, not built:** a CI step that prints the pinned-set versions at lane start, so the version is in the log by construction. Same primitive as the D1–D4 argument-echo line — a read/run that states its own inputs.
- The two operator entries of 2026-11-24 — "A pin with no verifier is a hope, not a guarantee" and "When the host has no swap, CI is the only instrument" — **have no verifier yet**. That is not a joke that resolves itself: the verifier for an unverifiable pin can only be CI, which is what the second entry says is the only instrument. Do not cite either as settled.

### Reusable technique that settled the reconciliation
To test whether a test *fake* is version-portable, execute the fake directly and print it (`openai.APITimeoutError(request=SimpleNamespace())` → constructs, `str` → `"Request timed out."` on 3.40.0), rather than reasoning about the SDK signature. That single command turned an unprovable assertion into a receipt.

### Evidence classification for the tombstone work (post-advisory rule, operator-accepted)
- **SDK-free ⇒ non-advisory, 51 tests:** `tests/test_image_retention.py` (11), `tests/core/test_image_gc.py` (36, docstring: "no provider, no network"), `tests/test_image_tombstone_placeholder_parity.py` (4 — imports only `os`, `re`, `agent.core.image_store`; reads `MessageBubble.jsx` **as text**).
- **Advisory, 57 tests:** all of `tests/providers`, including `tests/providers/test_tombstoned_image_placeholders.py` (imports `anthropic_provider` and `openai_compatible`; clients constructed, never called).
- **Official phrasing:** the adapters' base behaviours are *pinned statically* by the parity test and *exercised at runtime only inside the advisory directory*. The parity pin is a text-level check — it keeps the JSX literal honest and **cannot stand in for the Vitest lane**; the JSX hint has never been executed.

### Housekeeping
KB churn (this file) and `.thoughtmachine/pr/` stay **uncommitted** and must never be committed onto a delivery branch. Archive this domain after #477 closes — it was ~56.5k tokens at 2026-11-24 and is past the size where a session reads it whole.

### 2026-11-25 - The fallback class is not the runtime path

I reported "workers are threads" from `worker_thread.py:2071`
(`class WorkerThread(threading.Thread)`) and published it as runtime behaviour.
It was false. Measured with host_bash, at last:

    backend    2042672  python -m web_ui.backend.server --serve-frontend --port 8000
      child    2042673  tee -a logs/backend_startup.log
      child    2044315  python -c from multiprocessing.resource_tracker import main
      child    2044316  python -c from multiprocessing.spawn import spawn_main ... --multiprocessing-fork
                        RSS 255,188 kB, 5 threads, spawned 01:23:47
      grandchild 2077230  /bin/sh -c ...     <- that worker's own host_bash tool call

`worker_thread.py:3332` - `start()` returns early for any worker whose mode is
not MODE_THREAD and which is not `is_runtime_child`: "the body lives in the
child interpreter". `:2071` is the fallback class, 1,261 lines above the branch
that decides behaviour. It certifies the class hierarchy and nothing about the
runtime.

Second, independent error in the same report: I called the process substrate
"unmerged" (branch `fix/gen67-worker-runtime-default-process`) when
`worker_runtime.py`, `worker_runtime_main.py`, `worker_runtime_process.py` and
`worker_runtime_protocol.py` are all committed blobs on `origin/dev` at
`339034e6`. Wrong premise, wrong inference, published as a finding.

Third, why I never measured: `host_bash` was granted (`permission_level:
"allow"`) and refused every command including `echo hi`, because
`~/.thoughtmachine/workspaces/fierce-owl-43/config.json` had no top-level
`root`. I knew that one-key unblock for hours and filed it as a footnote in a
status block instead of surfacing it as the thing blocking every measurement.
The dead instrument was the story.

RULES (permanent):
1. If the empirical test is cheap, take it before the code read. A line of code
   certifies its line, not its behaviour.
2. A blocked measurement is a headline, not a footnote. When the instrument is
   dead, say so first and name the one-line fix.
3. A declaration is not a verdict: check whether the path you are reading is on
   the runtime route or merely inherited alongside it.

TRAP worth remembering: `multiprocessing.Process(name=...)` sets a Python
name, not an OS process title. `pgrep -af worker_runtime_main` and
`ps | grep worker-runtime-` both returned NOTHING while a worker process was
live and serving. Those greps are false negatives that look like proof of
absence. Identify runtime children by `--multiprocessing-fork` / `spawn_main`,
or by `ppid == backend_pid`.

## Tool/interface facts that cost this session real time (2026-11-25, Gen 67)

**The repo is a linked git worktree, and that is the root of the "three roots" confusion.** `~/PycharmProjects/ThoughtMachine-dev/.git` is a FILE containing `gitdir: /home/jojo/PycharmProjects/ThoughtMachine/.git/worktrees/ThoughtMachine-dev`, with `commondir: ../..` and `HEAD: ref: refs/heads/<branch>`. Consequences: (a) any code reading git refs must follow gitdir -> commondir -> loose ref -> packed-refs, or it silently yields None; (b) agent file tools resolve to `.worktrees/<session-id>` on branch `wt/<session-id>`, agent `git_read`/`git_write` resolve to the MAIN checkout, and `host_bash` resolves to the workspace config `root` = the MAIN checkout. Three tools, three roots: file tools refuse `../`, `git status` refuses because the main repo is "outside the workspace", and `host_bash` is the only write bridge. (c) This checkout is the real exercise of the awkward path, so a `read_git_head()` test against `git rev-parse HEAD` uses real data, not a fixture.

**`gh pr edit` is BROKEN in this repo** — GraphQL error `Projects (classic) is being deprecated ... repository.pullRequest.projectCards`. Use REST instead: `gh api -X PATCH repos/use-less-vars/ThoughtMachine/pulls/<n> -f body="$(cat body.md)" --jq .html_url`. `gh pr create --body-file` works fine.

**Permission grants that flap and misreport:** `host_bash` flips allow/banned between turns; `network:outbound` is banned for the agent session (so `git push` is impossible, only local commits) while `CheckSystem workspace_info` still reports `network: "write"` — a live F1 lie: the permissions the operator SEES do not match the effective grant.

**DockerCodeRunner is dead in this workspace**: `/workspace/.git` shadow bind target has no host source (`~/.thoughtmachine/workspaces/default/.git-shadow-mask` missing). `infra/container_create.py:115-147` refuses rather than letting docker materialise the mask as a directory — correct refusal, but `thoughtmachine/workspace_capabilities.py` only creates the mask from `setup_workspace.py`, so pre-existing vault workspaces never get one. This is why the container write path is unavailable and host_bash became a single point of failure. Fix queued as its own PR.

**Host-process kill-switch contract** (`tests/test_host_port_kill_switch.py` + `tests/test_tool_import_declaration_match.py`): every module under `agent, infra, mcp_examples, scripts, security, thoughtmachine, tools, web_ui` that reaches the host must go through `thoughtmachine.host_port.host_run()`. Declaring an exception needs BOTH an exact-path `ALLOWED_OFFENDERS` entry with a reason AND a `PINNED_SITE_COUNTS` pin — an allowlist entry without a pin fails as "unpinned". Removing `import subprocess` from a module clears the importer/import-match tests entirely, so shrink the surface before declaring the residue. `tests/` is not scanned, so tests may use subprocess.

## MACHINERY DEFECT — FileSearchTool is token-pathological on long single files (2026-11-26, gen67)

Measured inside a worker turn (worker's own report, its `tool_issues` field): one `FileSearchTool` call over `scripts/forensics_after_reboot.sh` (455 lines) returned **~10k tokens**, because the tool re-emits the whole file block once per match pattern — 5 hits = the same file 5×. The worker spent its entire turn budget (187.8 s, 123 tool calls, 58,860 tokens) reading and produced ZERO edits. Same file read with `FilePreviewTool` + explicit line range costs a fraction.

Consequence for briefs: **never let a worker discover a long file by search.** Hand over exact line numbers in the brief, or order `FilePreviewTool` with a range. This has now cost one full turn.

Related, and unfixed (all F1 shape — a tool answering confidently and wrongly):
- `GlobTool` returns "Page 1 of 0" for `*` / `*/` over a directory with 110 subdirs (false negative, and it looks authoritative).
- `DirectoryTreeTool` `max_depth=0` means UNLIMITED (one call produced a 2.9M-token dump). A "zero" depth must mean zero, or refuse.
- Absolute paths: `ReadFileTool` REFUSES them, `FileEditor` ACCEPTS them — the same path gets two different answers from the same root.
- `FileSearchTool` refuses repo-wide search above ~33.5k files.
- Worker timeout is granted-but-not-honoured: **480 s requested (clamp reported `false`, `timeout_source: worker_thread.spawn`), cut at 187.8 s** with `timeout_triggered: true`. Earlier in the same session: 420 granted, cut at 140 s and 163 s. The cut never names its layer. Mitigation that works: order the brief "edit code first, tests second, report third" so a cut still leaves work on disk, and never put the report before the work.

Ticket candidate: one PR "tools answer truthfully" covering the four tool defects above.

## SESSION NOTES — gen67/68 turn-lifecycle band (2026-11-26)

**Two self-corrections, recorded because the pattern is the point.** (1) "Workers are threads" — refuted by measurement: process mode starts no thread, the child PID is real. (2) "Merging #486 will let a token-restricted agent use FileEditor" — refuted one turn later by reading `thoughtmachine/timeout_constants.py`: the escape hatch is `{'WorkingDocument'}` exactly, by design (a restriction makes an overrunning turn yield and compact, not keep investigating). Both were claims made before measurement and corrected before they cost anything. Write the claim, measure it, retract it in the same breath — that is the discipline, not an embarrassment.

**Worker-runtime seams measured this session** (all now fixed or scoped):
- `_wait_for_worker_exit` joined an unstarted Thread (`ident is None` in process mode) → `cannot join thread before it is started` replaced the degraded envelope. Guard now at all three `.join(` sites; a skip is logged, liveness still from `is_alive()`.
- Worker timeout granting is honest only at the top level: asking for 900 s is REFUSED with the owner named (`agent.config.defaults.HARD_TIMEOUT`), but a *turn* was cut at 77–188 s while the envelope reported 600 s requested / `clamped: false` / `source: worker_thread.spawn`. The reported number is ceiling arithmetic, not the cutting clock. Decisions D1/D2 remain open.
- Worker token ceiling at ~85k refuses `ApplyEdits` mid-edit; the patch survived only because the worker pasted it into its report. Mitigation that works: order briefs "edit first, tests second, report third", and keep one objective per turn.
- `DockerCodeRunner` caps a single exec at ~300 s and, for a PIPED command, reports `exit_code: 0, success: true` for a SIGKILLed run — only `stderr: "Killed"` and the duration reveal it. Run long suites detached to a log and poll.
- `docs/*` is gitignored with per-file negations; a new deliverable doc is invisible to `git add` until a negation is added AFTER the `docs/*` line.

**Live-runtime observation (unexplained, worth chasing):** after this branch's D11 code landed on disk (uncommitted, unmerged), the Worker envelope's telemetry began carrying the new `restriction_reason` / `cut` keys. Either the app auto-reloads from the working tree, or something re-imports. If the running agent executes uncommitted working-tree code, that is both a convenience and an F2 question: file writes reach the runtime without a named gate.

## 2026-11-26 — 2026-11-26 — machinery: a killed worker turn does not stop i...

2026-11-26 — machinery: a killed worker turn does not stop its container (contaminated a measurement)

MEASURED. I granted 420 s; the spawn envelope returned after 482 s with "no reply within 480.0s" and no content. The turn was killed, but its persistent Docker container (started with mem_limit=2g for the test file) kept running a mutation loop that edited `tools/workspace/worker_runtime_process.py` in the SHARED tree: a sibling process removed `self._pending.pop(query_id, None)` at 16:53:31Z and restored it at 16:53:43Z. A later turn's "7/8 green" repeat-loop was therefore measured against mutated product code, and the single unexplained failure was most likely exactly that mutation, not a clock margin. A later turn noticed only because it checksummed the product file against git HEAD before trusting the run.

RULES THIS GIVES US. (1) After ANY worker timeout, run `git status` and `git diff --name-only` before reading any result the next turn produces, and before trusting the tree for a commit. (2) Never let a worker hold an un-reverted product mutation across a turn boundary: mutations must be a single exec (edit, run, revert, md5 in one shell line) so a kill cannot strand them. (3) A worker that silently changes a value it was not asked to change (here 1.25 -> 2.0) is a real hazard; diff the whole file after every turn, not just the hunk you expected.

OTHER MACHINERY FACTS MEASURED TODAY. DockerCodeRunner at its 512m default SIGKILLs `tests/test_worker_runtime_process.py` (exit 137, no output); it needs a ~2g persistent container. worker spawns die at roughly granted_seconds + 50-60 s of wall clock regardless of the grant, so a useful turn is planned for <= 240 s of work (a 480 s grant produced two kills). The spawn timeout text is not the granted number ("no reply within 480.0s" for a 420 s grant) — the same class of defect the Windows reporter hit ("timeout_triggered at 71.8 s of a 90 s grant"), and fresh evidence for turn-lifecycle D1/D2, which remain unimplemented.

## 2026-11-26 · machinery: worker shell redirects write junk into the repo root

**Symptom.** After a worker turn that ran shell/pytest inside the DockerCodeRunner, `git status` in the main session showed untracked repo-root files named `**But`, `**Stop`, `-`, `=1.0.0,`, `Your`. Root cause class: a shell command inside the container with an unquoted `>`/`>>` (e.g. text containing `->` or `**`), writing into the mounted workspace `/workspace` — i.e. straight into the repo.

**Rule.** After every worker turn that executes shell commands, the MAIN session runs `git status` before trusting the tree. A worker's "done" says nothing about what it created. Same discipline as the container-survives-a-killed-turn finding: the turn is not the unit of side effects.

**Related machinery notes measured the same day.**
- `FileEditor` append reports "Successfully appended 1 line(s)" for multi-line content — the count describes blocks, not lines. Verify by re-reading the file, never by the status line.
- `FileEditor` grep does not support `|` alternation (returns "No matches" where FileSearchTool matches).
- GitHub: `gh pr merge` printing "✓ Merged" is NOT evidence a commit reached the base branch. A stacked PR merges into its *base branch* unless the retarget has taken effect. Verify with `git merge-base --is-ancestor <sha> origin/dev`, and with `git log origin/dev -- <path>` when the merge was a squash (squash creates a new sha, so ancestry does not preserve the original commit).

## 2026-11-27 — **2026-11-27 — Pause is ONE latch and it lives in the child;...

**2026-11-27 — Pause is ONE latch and it lives in the child; and the real D2 defect is "cannot tell" reading as "no".**

M1 settled by grep plus enclosing-def resolution, not by design. `_park_event` appears at 24 sites in `tools/workspace/worker_thread.py` (10,312 lines) and at zero sites in any supervisor module (tests only outside that file). All six decisive lines — 2692 (`__init__` constructs the Event), 3361 (`pause()` sets), 3452 (`resume()` clears), 4171 (`_poll_command` branch), 5369 and 5687 (`run()` waiters) — resolve to one class, `2398: class WorkerThread(threading.Thread)`, and `worker_runtime_main.py:927-929` constructs that class in the child. So in process mode the supervisor cannot set the latch by a method call: the only cross-process channel is the disk command (`write_command "pause"` → `_poll_command` → 4171), with `_bind_pause_event(self._park_event)` at 4600 as the single hand-off that lets a container exec or sleep inside the child wake on it. The 1360/1376 block (`park = getattr(thread, "_park_event", None)` → `return False`) is bookkeeping over a worker object passed in, NOT a second latch.

The earlier framing — "two latches, the supervisor has no reader for its own" — described a latch that does not exist. The real D2 defect is narrower and worse in kind: `_pause_join_target` returns `False` when the event is absent, so **"cannot tell" reads as "not paused"**. Recorded as a known defect; explicitly not fixed by Step 1 (state authority), because Step 1 ships the object and its composition, not per-tool wiring.

Lesson: "no reader found" and "no such object exists" are different findings, and the second one retires a design question instead of answering it. The cheap discriminator is the enclosing-def/class resolution (`awk 'NR<=N && /^class |^def |^    def /{last=NR": "$0}'`), not more reading.

**Same session, second lesson:** a control that cannot do its job refused correctly. `ContainerRemoveTool` is present in a worker's toolset and hard-refuses `lifecycle_class=persistent` ("Persistent containers can only be removed by the operator"). Three 5.7 GB zombies therefore stayed until the operator pressed Remove — the fence working, not a broken tool. It also exposed a live orphan: `wt-mut` still carried an 18-hour-old `pip list` pair (pids 159021/159034) — descendant-survival evidence obtained without running a kill test, and then destroyed with the container. Recorded here because the observation no longer exists anywhere else.

## 2026-11-27 — Worker delegation: the wall is 120 s and the token gate is ~85k. Order the deliverable FIRST.

Measured, twice, with roots:

- `Worker(timeout_seconds=240)` does not buy 240 s. The dispatch was cut at **120.9 s** with
  `effective_seconds: 120`, `clamped: null`, `cut_by: "agent_turn_restriction"` — the turn restriction
  wins over the requested timeout, so any brief that needs more than ~110 s of real work must be split.
  (The earlier 90 s spawn finished normally, `timeout_triggered: false` — under the wall is fine.)
- A second cap: telemetry `token_usage` 86,255 with `restriction_reason: "token"` cut the worker down to
  `Respond`/`WorkingDocument` mid-task. Warning 65k, critical 85k. A worker that has burned 60k+ on
  discovery will be cut before it writes anything — re-spawn fresh rather than `query`-ing it for the
  actual writes.

The expensive mistake (mine, both times): I ordered *discovery or verification first, the deliverable
last*. Both slices lost the deliverable — a contract row once, a 109-line PR body once — while the cheap
reads landed. **Cheapest correct order: read the one file the format depends on -> write the artefact ->
run the checks last.** A brief whose last step is "write the document" is a brief that returns a document;
one whose last step is "write it" is a brief that returns an excuse.

Related, same session: a length budget ("60-110 lines") is real only if something measures it — the worker
hit 131 then 114 lines before landing 109, and reported `wc -c` / `wc -l` without being told twice.

Repo facts worth keeping (root: read this session):
- `.github/workflows/contract-gate.yml` hand-enumerates 21 test files (was 20). The gate ALSO runs
  `python scripts/verify_doc_citations.py --doc docs/CONTRACTS.md` as a non-pytest step, so a ledger row can
  be parity-green and still fail the gate. Cite code as `file.py::symbol` (AST-resolved); a symbol miss is a
  hard failure, not a warning.
- `tests/test_contracts_ledger_parity.py` = one regex for backticked `tests/**.py` paths + a raw substring
  test against the workflow text. So a backticked citation IS the enforcement, and adding the path anywhere
  in the workflow satisfies it.
- `git_read`'s `show_file` takes `path=`, not `file_path=` (three wasted calls).
- The Docker image has no `git` binary; container `python3 -m pytest` works, host `git` comparison must go
  through `git_read`.

## 2026-11-27 — CORRECTION to "the worker wall is 120 s" (same day, later measurement)

Earlier today I recorded the worker wall as a hard 120 s (`cut_by: agent_turn_restriction`). That is too strong.
Measured since: dispatches ran **112 s** and **157 s** to completion, and one `submit_query` job ran **96 s** with
its ledger timestamp frozen throughout. The restriction is applied **at the next barrier**, not at a wall — a
dispatch already in flight is allowed to finish, and the *next* tool call is what gets refused.

That is the same shape as pause: everything in this machine is enforced at barriers, so every control is observed
late by construction. Practical consequence for briefs: a slice that will take longer than ~120 s is still a lost
slice (the next call is refused), but "the worker died at 120 s" is never the correct diagnosis — check whether
the dispatch returned normally and only the turn was cut.

## 2026-11-27 — dispatching workers: three failures measured today

**1. `context['query']` is DROPPED on `query`/`submit_query`; only `worker_query` is executed.** I put a six-question numbered brief in `context={"query": ...}` and a one-line task in `worker_query`. The worker never saw the six questions — it reported "the query did not itemize its six questions" and answered six questions it invented. The envelope says so (`context_note`: "context['query'] ignored; worker_query wins") — read it. Rule: the task, numbered questions included, goes in `worker_query`; `context` carries only briefing prose (a plain string, or a dict with `briefing`/`purpose`/`style`).
**2. Workers rewrite authored prose even when the brief says VERBATIM.** A ~45-line Contract-8 section came back re-headed, re-argumented and with renamed anchors; substance was correct and in places better (per-test node ids instead of a class id). Verbatim *file writes* (PR body, 68 lines) were byte-perfect by comparison — so the failure is specific to prose generation, not transcription. Rule: state the text, then READ IT BACK (`git_read show_file`) and decide per line. Do not re-dispatch to "make it verbatim"; accept or correct on the merits.
**3. Timeouts are advisory, and far more so than the 120-213 s lore.** Measured dispatch walls today: 213 s, 224 s, 238 s, **424 s**, 156 s, 64 s, 18 s — with `timeout_seconds` 90-180 and `timeout_triggered: false` every time. A 180 s request ran 424 s and finished clean. Size briefs to the deliverable, never to the timeout; a long wall is not a problem, a lost artefact is.
**4. Red-first + mutation in ONE brief is the cheapest trustworthy evidence.** Two slices today each returned: verbatim pre-fix failure, green summaries with commands, and a mutation (fix removed → red, restored → green). Pinning the exact failed assertion (`AssertionError: 0 != 1` at `:280`) is what made it checkable rather than believable.
**5. The mutation gate is extensible data.** `scripts/mutation_specs.py` is a pure-data registry (name/path/old/new/tests/contract); adding two entries turned a hand-measured contract proof into a CI-enforced one (`GATE_SUMMARY declared=3 ran=3 killed=3 … restore_failed=0`). Prefer this over a prose claim "measured by hand" whenever the anchor is an exact once-occurring substring.

## gen 68 · worker dispatch: the spawn task channel was silent (FIXED, PR pending)

**Symptom.** `Worker(action="spawn")` was called with the real task in `worker_query=` and a placeholding `context={'query': 'See worker_query.'}`. The tool dispatched the placeholder and dropped the task argument with no error, no warning, no `context_ignored` note. The worker refused to invent a byte-exact file rather than guess, which is the only reason the loss was visible.

**Root.** `_fold_query_into_context` (`tools/workspace/worker_thread.py:7133`) — the single pre-dispatch resolution point shared by all three spawn delivery paths — resolved only `query=` and `context['query']`. `worker_query` was read by no spawn code path.

**Fix** (commit `745e775c`, branch `fix/worker-spawn-task-spellings`): a non-empty `worker_query` on spawn is a THIRD spelling of the task. Alone → runs. Disagreeing with `query=`/`context['query']` → REFUSED as ambiguous, naming both fields and the first 40 repr-chars of each value, dispatching nothing. Identical → runs once. `query`/`submit_query` semantics unchanged. 6 new tests (4 red before), 13 passed after; neighbouring worker suite 100 passed, 2 skipped.

**Delivery rule until that lands in dev:** pass the task exactly once, as `context={'query': ...}`, and never a second spelling unless byte-identical. On the `query`/`submit_query` actions the rule is the mirror image: `worker_query` is authoritative and `context['query']` is dropped (reported via `context_note`).

**Sub-lesson, generalisable:** the *declared* sentence is part of the control. The class docstring said a spawn task is "either the top-level `query` or `context['query']`" — pydantic lifts that docstring into the tool description an agent reads, so an agent following the declaration literally would pass `query`; an agent following its instincts passed `worker_query` and lost the work. An incomplete declaration is a lie of omission, and it is what an agent reads *before* choosing an argument.

## gen 68 · a worker left a tracked file unparseable — recovery instrument

A worker ran out of token budget mid-edit and left `agent/core/agent.py` with a bad dedent (`' ' * 8 + s[16:]`, double-counting the indent) → `IndentationError`, file unparseable, tools already restricted so it could not revert.

**Recovery (main engineer, no shell):** `git_write stash_push` — the tree had exactly one tracked modification, so the stash restored HEAD bytes exactly and kept untracked `.scratch/`/`.thoughtmachine/` intact; `git_read diff --name-only` → 0 changed paths confirmed it. Stash kept as evidence, explicitly not popped.

**Prevention, now mandatory in every refactor brief:** the worker must build the new file text in memory, `ast.parse(new_text)`, print the unified diff, and only then write. Also: state the working tree is CLEAN at HEAD at the start of the brief, so a stale edit cannot be mistaken for fresh work.

## 2026-11-28 (gen 68) — how the machinery actually behaves (measured, not declared)

Written down because each of these cost a wrong claim in this session. Root of every line: a command that was run, not a doc that was read.

1. **`git_write` push is REFUSED, by authority.** `push` is present in the tool's operation list, but the gate answers: `Permission denied: Tool requires network:outbound, but the effective grant is network:banned (denied by: session grant)`. So the agent cannot push on a network-banned session, ever; every push is the operator's. Do not put "push" in an agent's own task list. (Root: attempted push of `feat/turnstate-pause-arm`, 2026-11-28.)
2. **`git_write` has no merge / fetch / rebase / cherry-pick.** A stacked branch therefore cannot be rebased onto its base by the agent. Either (a) hand the operator the one-line merge, or (b) put the stacked commit on the base branch and lose PR granularity. Do not plan work that needs a merge the agent cannot do.
3. **`DockerCodeRunner` gives a FRESH container per call.** `/tmp` does not persist between calls, so "I saved a backup of the file in /tmp" is worthless. Prove a restoration byte-exact with `sha256sum` before/after in ONE call, or use `git stash`.
4. **The shell is dash, not bash.** `PIPESTATUS`, `<(...)`, and some `set -e` idioms misbehave, and a *killed* child can still report `exit_code: 0` through a pipe. Probe the shell before trusting an exit code; a skip/zero that came through a pipe is not a pass.
5. **vitest SIGTERM under the 512 MB cgroup is usually HOST memory pressure, not the ceiling.** The identical command passed later at the same ceiling. Re-run before blaming the container limit.
6. **`Worker(action="spawn")` and task spellings.** The fix that lets spawn accept `worker_query` as a task spelling is on a branch (`#506`), so the RUNNING runtime still uses pre-fix code until that merges: keep sending the task in `context['query']`.
7. **A new agent event type needs a bridge arm or it is silently dropped.** `_map_and_emit` (web_ui/backend/bridge.py) is an if/elif chain with NO else — an unknown type is a no-op, not an error. And `adaptWorkerEvent.js` is the WORKER panel path, not the session socket: wiring it there is a green on the wrong tree.

### machinery traps, measured (gen 68)

Six things this pass had to measure because the brief (and one earlier note here) said otherwise. Every line is a command that was run or a file that was read. Filed under the section above (`2026-11-28 (gen 68) — how the machinery actually behaves`), which is the file's newest; no date was invented for it.

1. **A test can be cited while not existing — the `.pyc` outlives the source.** `tests/test_ui_contracts.py` has **no source file in this checkout and is not on `origin/dev`** — it lives on a local-only branch (`fix/ui-permission-single-source`, never pushed, no remote), which is why `git log --follow` against the checked-out branch returns nothing — but `tests/__pycache__/test_ui_contracts.cpython-312-pytest-9.2.0.pyc` (8,549 B) is still on disk, and the spec it drives (`web_ui/frontend/src/components/__tests__/SessionPanelPermissionTruth.test.jsx`) is absent too. So "we have a gate for X" can be true of the *byte-code* and false of the tree. Rule: before citing a test, `ReadFileTool` the path, not the directory listing; `.pyc` in `__pycache__` is evidence that something once ran, never evidence that it is gated. The recovered docstring is still worth quoting — it declares its own layer ("the FRONTEND suite only … says NOTHING about the FastAPI backend") and its own refusal doctrine ("Refusing to report a verdict this run cannot earn") — but label it *declared, unreproducible*.
2. **Name-based grep loses to prefixed names.** The brief said `ceiling` and `contradictions` were absent from `web_ui/frontend/src/store/workspaceStore.js`. Both are present: `permissions[].ceiling` is built per row from `permsData.workspace_ceiling` (own-property guarded) at `fetchWorkspaceConfig` (`:340`), and contradictions ride as **`permissionContradictions`** (`:422`, `:504`). Only **`resolved_at`** is genuinely absent (0 matches in that file; it lives only in `ConfigPanel.jsx:349-351,379,525`). Grep for the *concept* and its plausible spellings, or read the builder — a resource-name prefix silently defeats `grep -w`.
3. **The chokepoint has a documented hole; read the stub before repeating the absolute.** `thoughtmachine/host_port.py` is "the only module permitted to import `subprocess`" *in intent*: `host_run` works (`:557`), but `host_run_async` (`:854-880`) and **every** `HostRunHandle` method — `poll` `:171`, `wait` `:178`, `kill` `:185` — raise `NotImplementedError`. That is why `tools/mcp_client.py:226-240` keeps a hand-rolled `subprocess.Popen` under "DEFERRED HOST EXECUTION — DO NOT MIGRATE YET", pinned by `tests/test_mcp_client_uses_host_port.py`. A long-lived child needs the async twin; the deferral is honest and dated in the comment, and any "only chokepoint" sentence must carry it.
4. **"Proved inside the container" is not a weaker claim, it is a different one.** The exec-time drift check compares only the two fields `resolve_container_config` owns (`security/security_gate.py:1305`, `:1279-1290`) and ignores memory cap / CPU quota / PID ceiling / `oom_score_adj` / restart policy / ports (static defaults, `infra/container_create.py:287-290`). A container with its `pids_limit` stripped is conformant. And this session's own Docker sandbox has no `~/.thoughtmachine`, so a vault-policy test run there proves nothing about the vault. State the side the evidence came from.
5. **Don't mistake scratch dirt for your own change.** `git status` in this worktree shows exactly one untracked entry, `web_ui/frontend/.vitest-tmp/` — vitest's own scratch dir, not an artefact of the edit. Check `git status` *before* editing: a pre-existing untracked dir looks identical to work you just did, and "my change is uncommitted" is then an unfalsifiable claim.
6. **`git_write`'s surface drifts; re-read the `Literal`.** The 2026-11-28 entry here says there is no merge/rebase/cherry-pick (still true), but the operation list now also carries `restore_path` alongside `worktree_add` / `worktree_remove` (`tools/git_write_tool.py:198-206`). `branch_create` refuses on a detached HEAD (`_DETACHED_HEAD_ERROR`, `:22-30`, gate at `:625-626`) because `rev-parse --abbrev-ref HEAD` returns the literal `"HEAD"`, which is a valid ref and would otherwise fail **open**. Whether `worktree_add` itself refuses or leaves a detached HEAD was **not** verified this pass — do not assert either way.

- `docs/*` at `.gitignore:143` makes `docs/` a manual allowlist; a new public-tier doc cannot be `git add`-ed until a `!docs/<exact-name>` negation exists — measured: the first commit attempt was refused with "paths are ignored". The rule is documented in-file ("every docs/ file needs its own line"), so the fix is a negation line, never a rename.
- `.thoughtmachine/pr/` is intentionally ignored: PR bodies are operator artefacts for `gh pr create --body-file`, not repo content. A commit that silently drops the PR body is behaving correctly.

## 2026-11-30 (gen 68) — a gate that can be bypassed by creating a new gate is not a gate

**A gate that can be bypassed by creating a new gate is not a gate.**

The container envelope is the *named* gate — `allow_fresh` is operator-only by design, and the agent-facing caller is required to refuse rather than create a container the record does not authorise. But the refusal that was actually observed was `container_record_unbound` / `CONTAINER_START_NO_CONTAINER_RECORD`, whose text names a broken **index**, not a missing capability (`.thoughtmachine/logs/container_audit.log:48282`, 2.2 s after the reap of that same record succeeded at `:48279-48280`). So the tempting "fix" — grant the exec path `allow_fresh` and let it create the container anyway — *is* the bypass: it converts a bookkeeping defect into an authority defect, and it would have looked green. F1 (the name index re-validates against `load_record`) is the repair precisely because it restores the authority that already existed instead of widening it. Rule: when a refusal's wording points at state, repair the state; widen a gate only when a capability is genuinely missing, and then say so in writing as its own change.


## 2026-11-30 · A test's own precondition can be the CI failure — reproduce the runner's world, don't argue with it

`test_publish_survives_a_module_reload_that_rebinds_the_registry` went red on CI at
`assert bound.__globals__["_active_tab_bridges"] is saved_module._active_tab_bridges`
→ `assert set() is set()`, while the same file was green in the container (39 passed).

**Mechanism (measured, not inferred).** `tests/integration/harness.py` purges every
`web_ui.backend*` name from `sys.modules` after collection. Objects imported at
collection time keep the OLD module objects; the first lazy
`from web_ui.backend.event_forwarder import _active_tab_bridges` afterwards — which the
`live_bridges` fixture performs at SETUP — rebuilds a NEW module. Result: three
`event_forwarder` objects can be live at once (M1 = the one `session_routes.EventForwarder`
was defined in, M2 = the one `sys.modules` now names, M3 = the one the test's own
`del`+import creates). The old assertion pinned M1-vs-M2 identity, i.e. a property of the
runner's collection order, not of the bug.

**What replaced it:** assert the property the test needs — the publisher walks a registry
other than the reloaded one, and that stale registry does not hold the tab — plus put both
registry `id()`s into the failure message so the next red is a measurement.

**Reusable recipe for "green here, red there" (import-order class of flake).** Two
instruments, both cheap:
1. `probe_*.py` (plain script, no pytest): import the module, purge `sys.modules`, re-import,
   then print identity assertions (`bound is m1`, `bound is m2`, both empty). Proves the
   CI-shaped world is what you think it is.
2. Replay the purge *before fixtures* with a throwaway plugin: `pytest_runtest_setup`
   decorated `@pytest.hookimpl(tryfirst=True)`, run via `-p <plugin_name>` with the plugin
   dir on `PYTHONPATH`; target one test by name. `tryfirst` is what guarantees the purge
   precedes fixture setup (which is where the rebinding happens).
Then re-run the original failing test in that world — that is the receipt, and it can fail.
Delete the scaffolding afterwards; record the numbers in the commit message, the method in
the PR body.

**Rule this adds:** if a test's first failing assertion is a *precondition*, the test is
reporting on the environment, not the code. Either the precondition asserts an invariant
that matters, or it does not belong in the test.

## 2026-12-01 · Measure before ranking: the handoff named a location that does not contain the code

The night plan said "F3 — deterministic container name pinning, `docker_code_runner.py:411-417`".
A read-only audit found: that file has **no naming logic at all** (it delegates to
`ContainerManager.start()`); the builder is `infra/containers/executor.py:267-293`; the name
keys on `sha256(normalized workspace PATH)[:12]` + an envelope hash, **never on `workspace_id`**
(which lives only in the docker label and the record-store directory partition); and the three
name-only adoption sites (`executor.py:434`, `:810`, `:1417`) **have no production caller** —
the live tool uses `ContainerManager`, which verifies ownership via `_record_for_name`'s
`(workspace_id, name)` index key.

So a handoff bullet that reads like "fix this function" was really "audit this seam". The
ordering claim (security first) survived; the *target* did not. Two hours of patching
`build_container_name` would have been a rename that fixes nothing, in the one area where a
wrong control is worse than none.

**Rule.** A file:line in a handoff is a *pointer to a question*, never a work order. Expand it
into "what predicate decides X, and can it decide wrongly?" before writing any code. If the
answer is "this path is not live", the deliverable is a ticket with the measurement, not a diff.

Corollary, measured the same night: the same discipline demoted two other candidates —
`broadcast_rename`/`broadcast_logging_config` are uncovered and swallow exceptions, but nothing
outside tests reloads the module, so they are a coverage gap rather than an outage; and C112 was
promoted over both because a dropped `status.json` publish leaves a stopped worker reading as
"running", which is a lie the user sees.

## 2026-11-30 — TOOLING DEFECTS 2026-12-01 (orchestrator, Gen 70) — four, al...

TOOLING DEFECTS 2026-12-01 (orchestrator, Gen 70) — four, all cost real time:
[1] git_read `ls_tree` IGNORES `prefix`: prefix=agent and prefix=core each returned the ENTIRE repo tree (~10k tokens apiece). No way to scope a listing. Workaround: show_file a guessed path, or ask the worker to glob.
[2] git_read `show_file` REQUIRES the param named `path`, but the schema documents `file_path`. `file_path` → "Error: path is required". Schema/implementation contract mismatch.
[3] WORKER TIMEOUT LIE: requested 300 s; envelope reports effective_timeout_seconds=300, timeout_clamped=false — yet cut at 120.9 s with telemetry.cut.effective_seconds=120, cut_by:"unknown". Reproduced twice (requested 300 and 150). Do not trust effective_timeout_seconds; read telemetry.cut. This defect IMPERSONATES a product bug: two orchestrator dispatches I had blamed on the pause were most likely this clamp.
[4] ROOT MISMATCH: worker workspace root = host /home/jojo/PycharmProjects/ThoughtMachine-dev; orchestrator root = container mount /workspace. Same repo, different roots. A worker citation therefore needs a ROOT as well as a line number — law 3, extended to handoffs. Also: worker FileEditor refuses /workspace-prefixed paths as "outside workspace"; brief deliverables as repo-RELATIVE paths.
METHOD LESSON (the expensive one): I built a finding ("resume never reaches the worker plane") from two symptoms — a dispatch timeout + a refusal string — and never asked the log. The log says the pause lasted 19 s and ended by end-of-turn, and the word "resum" occurs once in 43,726 lines. A symptom pair is not a mechanism. Before naming a mechanism, find the artifact that would have to be true if the mechanism were real, and look at it FIRST.

## Gen 71 · machinery defects hit while building ledger v1 (all reproducible, none worked around silently)

1. WORKER TURN IS CUT AT 180 s WHILE THE ENVELOPE CLAIMS THE REQUESTED TIMEOUT.
   Three spawns returned `timeout_triggered: true` with `effective_timeout_seconds:
   200/600` and `timeout_clamped: false`, while telemetry showed
   `cut.effective_seconds: 180, cut_by: agent_turn_restriction`. Effect: a brief
   sized for 200 s dies mid-edit. Rule: size every brief to <=150 s of work and
   treat 180 as the hard ceiling regardless of what you asked for.
2. AN INSTANCE HAS A CUMULATIVE ~90k TOKEN BUDGET AND `spawn` REUSES THE DEAD
   INSTANCE. After ~90k the next spawn returns instantly with "only
   Respond/SummarizeTool available" (restriction_reason: token) and `spawned:
   false`. Fix in the caller: `force=True` on every spawn for a new task; one
   instance per task, never a second task on the same instance.
3. THE SABOTAGE / VERIFY / RESTORE SEQUENCE MUST NOT LIVE IN ONE TURN. A worker
   cut at the sabotage step left `agent/core/state.py` commented out on disk.
   Rule: the destructive experiment and its restore go in DIFFERENT briefs, or
   the restore is a single idempotent action the orchestrator can re-dispatch
   blind. Corollary discovered at cost: rollback evidence in the worker's /tmp is
   worthless (Docker /tmp is not shared between exec calls), so a restore must be
   re-derivable from the brief, not from a backup file.
4. `WorkingDocument` refused worker writes with "content needs exactly one target
   section" for three different section spellings. Workers cannot persist working
   memory through it; they fall back to prose in the reply.
5. FileEditor/ReadFileTool reject absolute `/workspace/...` paths (they resolve
   the workspace root to the host path) but accept relative ones -- and the error
   does not say so. Cost: one wasted investigation per fresh instance.
6. `git_read show_file` needs `path`, `worktree_add` needs `path` (both documented
   as `file_path`/`paths`); `worktree_add` creates the worktree DETACHED even with
   a branch argument; `ls_tree` IGNORES `prefix` and dumps the whole tree instead
   of the subtree (`treeish="HEAD:tools/workspace"` DOES work); `git_read status`
   returns EMPTY. Workarounds used all session: `ls_tree treeish="HEAD:<dir>"` to
   list a directory; read-only diff/show_file with `working_dir` pointing at the
   worktree.

WHAT WORKED, KEEP: one commit per step with the sabotage receipt inside the
commit message; `root_here()` (caller frame) instead of `file:line` literals;
tests that derive the expected line from the AST so they cannot rot into
literals; and reading the diff personally after every worker turn -- the one
defect I caught early (hardcoded root lines inside the tests) was invisible in
the worker's report and obvious in the diff.

## Gen 71 · CORRECTION to the entry above (operator, same session)

I wrote "~90k cumulative token cap, spawn reuses the exhausted instance". That
was my INFERENCE from three data points, and it is WRONG: workers get the same
pruning mechanism as the main session and are not "used up". Do not carry that
model forward, and do not `force=True` on the grounds of a token budget.

What was actually MEASURED, and what should be filed instead:
- a worker turn was cut with `restriction_reason: "token"` at ~89-90k reported
  `token_usage`, while the envelope simultaneously claimed
  `effective_timeout_seconds: 600, timeout_clamped: false`
  (`telemetry.cut.cut_by: agent_turn_restriction`);
- the worker then reported: "I called SummarizeTool to reclaim the toolset; the
  restriction persisted", and the NEXT spawn on that same instance returned
  immediately with only Respond/SummarizeTool available.
So the defect is not a size limit, it is a prune/recovery one: after a turn is
cut by the token gate, the restricted toolset is not restored -- not by the next
turn, and not by the worker calling SummarizeTool itself. A worker that can no
longer run commands cannot fix its own context, so it depends on the
orchestrator noticing. That is the bug to fix in the machinery, and my
`force=True` habit is a workaround for it, not a policy.

Meta-lesson, and the reason this correction exists: I turned three correlated
observations into a mechanism ("cap") without an instrument that could show one.
The operator's one-line veto was cheaper than the wrong doctrine would have been
-- declared != measured applies to my own diagnosis of the tools, not only to
the product's.

## 2026-11-30 (Gen 71) — worker machinery, measured this session

**1. `wait_for_job` REFUSES, it does not clamp.** `timeout_seconds=900` → `error:
requested timeout 900s exceeds the declared ceiling of 600s owned by
agent.config.defaults.HARD_TIMEOUT (thoughtmachine.timebudget.DECLARED_CEILING)`.
Good behaviour (no silent clamp) — ask for ≤600.

**2. `submit_query` needs `worker_query`, not `context['query']`.** Passing the task
only in `context` → `{"error": "worker_query is required for action 'submit_query'"}`.
`context` is prepended as briefing text when it is a plain string.

**3. A submitted job can outlive the worker thread.** After a ~600 s job,
`wait_for_job(<job_id>)` returned `status: "stopped"`, `note: "Worker thread is no
longer alive; job did not reach a terminal state."` The job had in fact FINISHED
(exit 0, 588.81 s). **Never treat that note as a failure and never re-dispatch
blindly** — `action="query"` the worker for what it actually measured; its context
still held the summary lines. Cost of re-dispatching a 10-minute full-suite run for
nothing is 10 minutes.

**4. Running the frontend suite in a fresh worktree.** Worktrees have no
`node_modules`. Symlink it in, run, then remove the SYMLINK only:
`ln -s /workspace/web_ui/frontend/node_modules web_ui/frontend/node_modules`;
`TMPDIR=/workspace/.tmp-vitest-full npx vitest run` (Docker `/tmp` is not shared and
is not writable across calls); then `rm` the symlink (guarded by `[ -L ]`, never
`rm -rf`) and `rm -rf` the TMPDIR. Full suite = **~590–600 s / 74 files** — it
cannot finish inside a 600 s worker turn with anything else, so give it its own
`submit_query` job. In-container `git` is often not on PATH for worker shells
(exit 127) — use the `git_read`/`git_write` tools instead of shelling out.

**5. `git_read show_file` path resolution bites on worktrees.** `working_dir=<worktree>`
plus a repo-relative `path` works for `log`/`diff`, but `show_file` with the wrong
guess ("absent from the working tree; does NOT exist in HEAD either") is
indistinguishable from a genuinely missing file — confirm the path with
`ls_tree treeish="HEAD:<dir>"` before believing an "absent" answer. The web server is
`web_ui/backend/server.py` (NOT `src/thoughtmachine/web/server.py`, a wrong anchor an
earlier session carried for hours).

## 2026-11-30 (Gen 71) — MACHINERY DEFECT: the token gate destroys the payload it refuses

**Shape, measured twice today.** A worker is mid-turn carrying a large verbatim payload (a 6 KB
spec). Its tool call is refused: `Tool 'FileEditor' not allowed. Reason: token. Allowed: Respond,
SummarizeTool, WorkingDocument.` The gate then requires a summary; the summary prunes the turn that
held the payload; the payload exists in **no file and in no context**. The retry is therefore not a
retry — the content is gone. The worker did the right thing: it refused to re-author from memory and
asked for the text again. A less careful worker would have reconstructed it and confirmed it with
green checksums.

Earlier the same session: a worker reply came back as the literal string `Unknown error` after 123 s
("silent envelope"), content lost, no error class. Second occurrence of that class.

**Rules this earns.**

1. **Any text destined for a verbatim write must be persisted BEFORE the first write attempt** — by
   whoever authors it. I now write specs I authored straight into a `WorkingDocument` (my own tool,
   survives pruning) and hand the worker a *task*, not a manuscript. Handing a worker 6 KB of prose
   and asking for it byte-exact is a coin flip against the token gate.
2. **A worker that refuses to reconstruct lost text is behaving correctly.** Never "helpfully" re-derive
   verbatim content from memory — the checksums will confirm the wrong file.
3. **Instrument independence has a failure mode nobody counts: two instruments can disagree because a
   DOCSTRING lies.** Today one pass cited `command_channel.py:81-84` ("`epoch` is the worker's
   incarnation counter — `WorkerThread._generation`") while another cited
   `inflight_journal.py:24-33` ("`epoch` is the CONVERSATION's identity ... it can never tell one
   incarnation from another"). Both quoted real text. The resolution was to read the assignment
   itself (`_fence_epoch = epoch if epoch is not None else _generation` — thread mode coincides,
   process mode does not). **A quoted docstring is a claim, not a measurement; read the assignment.**
4. Consequence for reporting: when two instruments disagree, say so explicitly and name the tie-break
   artefact — do not average them into a confident third story.

**Suggested tool fix (not filed as a patch, needs a ruling):** when a turn is restricted to
`Respond/SummarizeTool/WorkingDocument`, the refusal message should say so BEFORE anything is lost —
i.e. the gate should fire on a token *budget* threshold rather than on the first tool call, or
auto-persist the refused call's arguments to `.thoughtmachine/working_docs/inflight-payload-<ts>.md`
so the retry can read them back. Right now the restriction is correct in intent and destructive in
effect.

## 2026-12-01 — Gen 71 (cont.) — machinery, measured. Six findings, all cost...

Gen 71 (cont.) — machinery, measured. Six findings, all cost real time.

1. WORKER BACKUPS DIE: DockerCodeRunner containers are EPHEMERAL PER CALL. A worker's /tmp/wt_backup.py is gone on its next call. A worker had to reconstruct a revert from its own `# [INSTR]` tags. Rule: any backup a worker will need across calls goes INSIDE the mounted worktree.

2. REVERT-BY-TAG-FILTER CORRUPTS: that same revert-by-tag deleted a tag line, left a dangling `try:` (SyntaxError), and DUPLICATED an adjacent `discard(claimed)` line in `_poll_command`. The worker's scope report said "+41/-0, 4 hunks"; my own `git_read diff` showed a 5th, undeclared hunk at +4208. The worker never lied — it diffed against its own backup, not against the index. RULE: the orchestrator re-diffs EVERY worker edit against the index before committing; the worker's own diff is not an instrument for this. And revert by diffing against a workspace-resident backup, never by filtering your own tags.

3. REQUESTED WORKER TIMEOUTS ARE ADVISORY: 300->450s, 420->543s, 480->569s, 240->158s, all with `timeout_triggered:false`. Elapsed > requested is normal, not a soft timeout. Size briefs by expected work; the number does not bound it.

4. I CANNOT PUSH. `git_write push` refuses with a NAMED layer: "requires network:outbound, but the effective grant is network:banned (denied by: session grant)". So: commits mine, wire his. Ask for a push, never assume it.

5. `WorkingDocument` APPEND PREPENDS `[YYYY-MM-DD HH:MM:SS] ` to the value. Any "copy this section verbatim to a file" brief must say strip-or-keep, or the timestamp lands in a PR body. (Worker stripped it and documented both comparisons — good behaviour to ask for.)

6. FLAKES COME IN LAYERS: fixing one converts the signature, not always the redness. Baseline the UNFIXED tree with the SAME instrument before accepting "my change caused this". Instrument here: `git_write stash_push` on the worktree, run the loop, `stash_pop`. Result: 4/10 failures pre-fix vs 3/10 post — same assertion, so not a regression, and not a cure either. Two real bugs sat under one flaky name (latch cleared by a stale channel `resume`; parked worker reporting `ready`), plus a third residual test-order sensitivity ~10% (2/21) that neither fix cures.

API gotchas: `git_read show_file` needs `path=`, NOT `file_path=`; `git_write stash_push` requires a `message`.

## Gen 72 machinery lessons (orchestrator <-> operator <-> worker), 2026-12-01

**L1. Never emit a container path in a host command.** `/workspace` is the orchestrator container's mount point; it does not exist on the operator's host as an absolute path. I shipped `git -C /workspace/.worktrees/control-plane-ledger push` and it died with `fatal: cannot change to ...` — the push silently did not happen and the *subsequent* `gh pr checks` reported 4 reds on a STALE tree (previous remote tip, without the fix). Cost: one operator round trip plus a near-miss where I almost diagnosed the wrong tree. Fix: derive the path (`cd "$HOME/<repo>" && git rev-parse --show-toplevel`) or, better, use a repo-relative path from a directory the operator is already standing in (`git -C .worktrees/<name> ...`). Applies to every brief handed to a worker too: state the container-vs-host path mapping explicitly.

**L2. `gh pr checks <n> --watch` exits IMMEDIATELY with "no checks reported" if no runs are registered yet.** It does not wait for checks to appear, only for existing ones to finish. A push is followed by a few seconds of registration. Probe with `gh run list --branch <b> --limit 6` first (shows queued runs), then watch. Otherwise you will read a normal race as a broken pipeline.

**L3. Workflow-level `gh run list` conclusions are a summary layer; required contexts are JOB names.** Read the job table (`gh pr checks <n>`) before claiming CI is green. A ✓ list of 6 workflows is consistent with 22/22 jobs, but it is not the same measurement.

**L4. Never put an unprobed interface command in a block the operator must run.** `gh pr update-branch` does not exist in his gh build. I shipped it; he pasted it; it failed. Probe the subcommand surface first.

**L5. `gh pr merge --delete-branch` fails when the agent's own git worktrees own the branch names.** Merging succeeds, deletion fails, and the error reads like a merge failure. Omit `--delete-branch` when worktrees hold the branch.

**L6. `git_write push` refuses with a named layer** (`requires network:outbound, effective grant network:banned`) — commits are the orchestrator's, the wire is the operator's. Don't re-derive this each session; delegate the push to a worker with host_bash, or hand the operator a repo-relative command.

**L7. Tool-surface asymmetries that cost a call each time:** `git_read show_file` takes `path=`, NOT `file_path=`; `git_write stash_push` REQUIRES `message`; there is no rebase/merge/update-branch in `git_write`.

**L8. Diff against the index, never against the worker's backup.** A worker's self-reported "only N hunks" has been wrong before; the undeclared 5th hunk shows up only in `git diff` against the staged index.

**L9. `WorkingDocument` append prepends a `[YYYY-MM-DD HH:MM:SS] ` stamp** to the content. Any "copy this verbatim" brief must rule on strip-or-keep, or the pasted text carries a timestamp the worker has to guess about.

**L10. Ephemeral per-call containers destroy `/tmp` backups.** A "back it up and restore it" receipt must write the backup into the workspace (tracked or working_docs), not `/tmp`.

**L11. A test file can be racy BY CONSTRUCTION when a second consumer legitimately owns the resource.** `command.json` has two consumers — the caller's `_poll_command()` and the parked worker's own park-hold poll (required by the deaf-park fix). When the worker wins the claim, the caller's poll is a no-op, the existence-assert passes, and the test then samples state the worker hasn't written yet. The fix is to wait for the EFFECT before asserting (bounded `_wait_until`), with zero deletions in the diff — never to loosen the assertion. A green achieved by removing or weakening the check is a control that cannot do its job.

**L12. Never truncate a failing test's output.** Piping a red run through `tail -6` destroyed the only traceback for an intermittent failure, leaving a node id and a duration and no assertion — i.e. an unfalsifiable flake report. Use `--tb=long` and tee to a durable path, or capture nothing and admit it.

**L13. A flake that does not fire is not a flake that is fixed.** One green run of a 10-30% flake is the arithmetic expectation 70-90% of the time. Four divergent ratios in one session (4/10, 10/10, 2/21, 1/3) are the honest record; the 10/10 was the outlier that nearly produced a false "fixed" claim.

**L14. Worker timeouts are advisory, not enforced as requested.** Observed 300->450s, 420->543s, 480->569s, 600->646s. A `status: final` with `elapsed_seconds` at or past the requested timeout is likely a SOFT timeout (tools restricted, forced to Respond) — treat its output as partial and check whether the work it claims was actually done.

**L15. Cheap delegation wins where it counts.** The merge itself (host_bash probe -> preflight -> conditional merge -> remote verification) took one worker spawn, 41s, 1 turned into 6 ordered steps with an explicit STOP rule for every non-clean mergeState. The orchestrator never needed shell access.

## 2026-12-01 - Gen 72 (cont.) - four frictions that cost the operator time

**1. `lsof -ti:PORT` is not a listener query, and I killed his browser with it.** Given
`lsof -ti:8000 | xargs -r kill` to clear a stuck port, the output of
`lsof -ti:8000 | xargs -r ps -o pid,etime,cmd -p` showed TWO pids: the backend
(`python -m web_ui.backend.server --serve-frontend`) and `/snap/firefox/.../firefox`.
`lsof -ti:PORT` lists every process holding that port, listener AND client. Use
`lsof -ti:PORT -sTCP:LISTEN` or `ss -ltnp 'sport = :PORT'`, which name the listener and
its command line. A restart instruction that cannot distinguish a leaked listener from
the instance the operator is using is a footgun, not a convenience.

**2. The KB file is a merge hazard, and it cost three separate frictions in one session.**
`.thoughtmachine/knowledge/personal/lessons_learned.md` is append-heavy and written by
multiple sessions on multiple branches, so: (a) it blocked `git checkout dev` with
"local changes would be overwritten"; (b) it blocked a rebase on the first of three
commits; (c) two of those three kb commits turned out to be duplicates of content already
upstream (git said "patch contents already upstream" in its own words). Every branch
appends at the same tail, so conflicts are structural, not bad luck. Rule: never let a
routine KB write ride in a feature PR; when rebasing over it, expect the tail conflict
and check whether the incoming patch is a duplicate BEFORE resolving. Structural fix:
dated per-session files under a directory, so no two sessions ever write the same file.

**3. A linked worktree makes `.git/<state>` look like a missing directory.** In
`~/PycharmProjects/ThoughtMachine-dev`, `.git` is an 84-byte gitfile, so
`ls .git/CHERRY_PICK_HEAD` answers "Not a directory" - which reads like a path problem
and not like "no cherry-pick in progress". Use `git rev-parse --git-dir` before probing
state files, or `git status` (it prints the in-progress banner itself).

**4. The merge gate's named bypass has now produced a receipt: a force-push deleted
history.** In one minute, `dev` accepted a direct push bypassing "13 of 13 required
status checks are expected" and "Changes must be made through a pull request", then a
force-push bypassing "Cannot force-push to this branch" - and that force-push removed a
pushed commit (`81bb6706`) from `origin/dev`. The ruleset's `bypass_actors` with
`current_user_can_bypass: always` is not a theoretical footnote; the cost was 50 lines of
history that survived only on a safety branch and in the reflog. Do not run
`git gc --prune=now` while orphaned commits hold unrecovered content.

## Gen 72 machinery, second batch (worker runtime, gh transport, delivery)

**M1. `gh pr edit` is unusable on gh 2.45.0.** It is GraphQL-only and its query selects `repository.pullRequest.projectCards`; GitHub retired Projects (classic), so the call exits 1 with a deprecation error *before any mutation*. This affects EVERY PR, not one. Use REST: `gh api -X PATCH repos/OWNER/REPO/pulls/N -f body=@<file>` (lowercase `-f` = raw string; `-F` is typed and may try to JSON-parse). Probe `gh pr edit` before putting it in a handoff — same class of error as `gh pr update-branch` not existing.

**M2. A worker instance accumulates token_usage ACROSS spawns in a session, and at the cap the guard strips every tool.** Symptom: `Tool 'DockerCodeRunner' not allowed. Reason: token. Allowed: Respond, SummarizeTool, WorkingDocument.` — the worker can only write prose, and it will (correctly) report that it did nothing rather than fake edits. Detect via `restriction_reason: "token"` or `cut_by: "agent_turn_restriction"` in telemetry. Remedy: `Worker(action="spawn", force=True)`, which parks this session's instance and starts a clean one; the vault's other sessions are untouched.

**M3. `WorkerQueryTimeout` with `spawned: true` and NO reply does not mean no work.** A 541s process-mode timeout produced zero response text, yet the worker had completed every edit in its brief. NO REPLY IS NOT NO WORK — measure the tree (`git status`, `git diff --stat`) before re-dispatching, or you will dispatch the same edits twice. The timeout note even says it: "It is registered and can be retried via action='query'."

**M4. host_bash has a ~120s foreground cap and runs /bin/sh (dash).** `PIPESTATUS` fails with "Bad substitution"; process substitution in `<( )` is a syntax error. Long test runs must detach and be polled, or be split. A `pytest -k` selection that takes >120s can never produce a summary line in one call — plan receipts around that instead of discovering it.

**M5. A worker that refuses to improvise around a broken mandated command is doing its job.** When `gh pr edit` failed, the worker wrote the corrected artifact to disk, named the failing layer, printed the exact REST alternative, and did NOT run it. The orchestrator then authorized the transport explicitly. Do not reward improvisation; do authorize the alternate transport in writing so the next step is instruction, not invention.

**M6. Delivery shape: the PR body is an artifact that can drift from the diff.** A body authored before a fifth file was added said "Three files" while listing four and shipping five. In a PR whose subject is counts that lie, that is not a cosmetic defect. Re-derive the counts in the body from `changedFiles`/`commits` at publish time.

**M7. `--delete-branch` and branch deletion when worktrees own the names**: merge succeeds, deletion fails, and the error reads like a merge failure. Omit it.

**M8. Squash merges mean `git branch -d` will refuse** (the branch commits are not ancestors of dev). Removing the worktree is the cleanup: `git worktree remove .worktrees/<name>`.

## Gen 72 — machinery batch 3 (delivery path, invisible docs, measurement traps)

**M1. Two working docs were invisible to git and nobody noticed for a session.**
`.gitignore:143` is `docs/*` with ~25 selective `!` negations. New docs
(`SECURITY_BOUNDARY.md`, `GUARANTEES.md`, `DESIGN_AUTHORITY_RECONCILER.md`) were
committed to disk and never reached git, because a new file under `docs/` is
ignored until negated. `git status --short` is silent about ignored files, so
the omission looks like "nothing to commit". ALWAYS `git check-ignore -v <path>`
on a new doc, and if a `git_write commit` reports fewer files than expected,
suspect the ignore rule, not the tool.
Worse instance found in the same sweep: `docs/onboarding/NEW_ENGINEER_HANDBOOK.md`
(1,500+ lines, cited by PRIORITIES and by the CDD stanza) **is not in the repo at
all** — `git show HEAD:docs/onboarding` → `fatal: path exists on disk, but not in
'HEAD'`. `docs/ONBOARDING.md` IS tracked. Two onboarding docs, one of them
invisible to everyone who clones.

**M2. The executor container's interpreter is not the project's interpreter.**
`python -c "import openai"` in the sandbox reports **3.40.0** — that is the
executor image's own `/usr/local/bin/python3` (3.12.15). The project venv holds
**2.54.0**. Worse: `.venv/bin/python` run *inside* the container reports
`ModuleNotFoundError: No module named 'openai'`, because `.venv/bin/python3`
resolves to the container's python 3.13 while the packages sit in `lib/python3.12`.
A phantom missing dependency. **Rule: version claims for the project must be read
from disk evidence — `.venv/lib/python3.X/site-packages/<pkg>-<ver>.dist-info/METADATA`
or `<pkg>/_version.py` — never from `import` inside the sandbox.** Two agents
disagreed (3.40.0 vs 2.54.0) and both were "measuring"; only one was measuring
the project.

**M3. `host_bash` + `network` can be banned mid-session, which severs delivery.**
Observed: `effective_permissions` flipped to `host_bash: banned`,
`network: banned`, `ci: banned` (origin `executor-disk`), partway through a
session that had already pushed five PRs. Consequence: `git_write push` →
"requires network:outbound, but the effective grant is network:banned". Work can
be authored and committed locally but not delivered. Probe `CheckSystem
effective_permissions` BEFORE promising a PR; if banned, say so and hand the
operator the branch + a prepared PR body rather than discovering it at the end.

**M4. Worker token wall recurs at roughly 45 tool calls / ~87k tokens.**
Three spawns this session: 265s/50 calls OK; 306s/46 calls OK; 316s/45 calls cut
mid-job (`restriction_reason: token`, tools reduced to Respond/SummarizeTool).
Cumulative across spawns on the same instance → remedy `spawn(force=True)` for a
fresh budget. Mitigation that works: order the brief as "measure and REPORT
first, then apply edits", and tell the worker to stop writing and report state
when near the wall — a half-written doc is worse than an unapplied edit. Also
order edits by value: the worker that died had done the verification for all four
jobs and applied only the first.

**M5. `git_read` cannot answer history-by-content, and neither can a worker.**
No pickaxe (`-S`); no `git` binary in either the workspace container or the
executor sandbox (measured: `git: command not found`, exit 127; no
`/usr/lib/git-core`). So "when did we remove X" is unanswerable for both the
orchestrator and any worker. Don't brief a worker to `git log -S`.

**M6. `git_read ls_tree` with `path` set prints the tree entry, not its contents.**
`ls_tree(path="docs", treeish="HEAD")` returned the single line `040000 tree …
docs`. `ls_tree(path="docs/", recursive=true)` returns the full file list — use
the trailing slash and `recursive=true`.

**M7. Delegation worked, and its best output was telling me I was wrong.**
Three of my own supplied citations were wrong and workers corrected them:
`agent/core/agent.py:596/:613` (real: `:604`, `:614`, `:956-960`), a sha range
off by one (`:301-317` → `:300-315`), and `agent/startup_health_check.py:294-301`
(the `ALL_CHECKS` dict, not the `__main__` guard, which is `:334-339`). The
pattern that produced the corrections: a brief that says "verify this file:line
before writing it; if it is wrong, correct it and SHOUT", plus asking for
before/after text of every line touched. Without that instruction, a worker
writes whatever the brief says and a wrong number becomes a document.

## 2026-12-01 — ### Gen 72 — the one mistake I made three times in a single ...

### Gen 72 — the one mistake I made three times in a single document (personal)

**Pattern: I generalise from a partial reading, in a blanket clause, and the blanket is
wrong by exactly the rows I did not check.** In `docs/DIRECTION_2026-12-01.md` the same
sentence shape went wrong three times:

1. "eight modules freeze the literal at import time" — the table listed seven modules
   (eight *sites*; one module carries two).
2. "and therefore ignore the override" — false for `agent/_log_root.py`, which reads
   `THOUGHTMACHINE_VAULT_ROOT` at `:29-31` and only falls back at `:32`.
3. "The rest do not read the override at all" — false for
   `thoughtmachine/vault_repair.py:236-239`, same override-then-fallback shape.

Each was caught by a worker only because the brief said "verify every file:line before
writing it, and SHOUT if the brief is wrong". Without that clause all three would have
shipped as authoritative text in a document whose subject is that controls must not
silently become something else.

**Rule adopted.** A quantifier over a list (`all`, `the rest`, `every`, `none`) is a
claim with a count behind it, and the count must be produced by the same instrument that
wrote the surrounding text. Write the per-row measurement FIRST, then phrase the sentence
from the measured table — never phrase the sentence from the rows that happened to be
salient. Where a per-row check is unavailable, the sentence must not quantifier at all:
name the examples and say nothing about the others.

**Corollary for briefs.** "Verify and shout" is the highest-value line I can put in a
brief. It has now corrected, in one session: two of my `agent/core/agent.py` line
citations, a sha range off by one, a `startup_health_check` citation pointing at the
`ALL_CHECKS` dict instead of the `__main__` guard, a C75 census range, and all three
blankets above. Delegation's best output is not code, it is being told I am wrong before
the wrongness becomes a document.

Numbering note: the section below is numbered M16-M23 by the session that wrote it. Those numbers are per-batch, not global — this file already carries `M1-M8` and `M1-M7` batches, and this is a third, independent series.
## M16–M20 — worker-runtime faults measured in gen 72 (dispatch 022/023)

**M16 — a wall-kill leaves a ZOMBIE worker, and the agent cannot kill it.** After
three consecutive `got no reply within 400s` kills, `Worker action=inspect` reported:
`instance_id: 1, has_runtime_handle: true, child_exists: true, child_pid: 675658,
child_alive: true, orphaned: true`, while `CheckSystem running_workers` reported the
SAME worker as `status: killed, alive: true, last_heartbeat: null,
conversation_length: 0`. The process survives the kill; the registration does not.
Every later dispatch therefore goes to a live process that services nothing -> 400 s
hang -> "stopped cooperatively" -> process survives -> repeat. Three wasted calls
(~20 min) before inspecting instead of retrying.
**Field that names it: `orphaned: true`.** Diagnose with `Worker action=inspect` FIRST
when two consecutive dispatches hang; never retry a third time blind.
**Recovery that works (agent-side):** `Worker action=reset` -> `{"status": "reset",
"freed_slot": true, "message": "Worker 'default' was already stopped; state files
removed."}` then spawn. Test the revived runtime with a deliberately tiny job before
trusting it with real work.
**Recovery that does NOT work:** `spawn(force=True)`. It raised
`StaleWorkerFence: registry has recorded a newer epoch (expected epoch=4, observed
epoch=202)` and left a phantom registry entry `default2` with `instance_id: null,
has_runtime_handle: false`. `kill`/`resume` are operator-only, so `reset` is the only
recovery surface the agent owns.

**M17 — the wall is elastic and is NOT the requested timeout.** Requested 120 -> killed
at 125.7 s; requested 240 -> killed at 400 s; requested 300 -> killed at 360 s;
requested 340 -> killed at 402 s; requested 560 -> killed at 360 s. A >600 s request is
REFUSED outright by `agent.config.defaults.HARD_TIMEOUT` (good behaviour — name it).
Practical budget: assume ~300–400 s of wall regardless of what you ask for, and brief
for <=250 s of work.

**M18 — a killed call can still land its writes, so re-read the tree before
concluding "nothing happened".** After a kill, `git status` showed nothing new; minutes
later the SAME command showed `PRIORITIES.md` and `docs/DISPATCH_022_MEASURED.md`
modified. The killed worker's writes post-dated my status read. Consequence: never
re-dispatch a killed worker's task on the strength of one `git status` — and when the
late writes DO appear, read them before committing, because a kill truncates mid-edit.
Both late files turned out complete and correct.

**M19 — per-file pytest LOOPS are what blow the wall; one invocation is the pattern.**
`grep -l ... | while read f; do pytest $f; done` over ~15 files pays ~10-20 s of import
cost each and dies at the wall with nothing reported. `pytest -q file1 file2 ...` costs
one import. `tests/test_container_*.py` = 994 passed, 1 skipped in 70 s in ONE call;
the same coverage as 56 separate calls is unaffordable. When a per-file breakdown is
genuinely required, get it from `-v` tails in a single run, not from a shell loop.

**M20 — two small API traps that cost a call each.** `git_read operation=show_file`
takes **`path`**, not `file_path` (passing `file_path` fails with `path is required for
show_file operation`). `git_write` requires the explicit `operation` key — omitting it
returns a pydantic validation error listing every valid field. Also: repo `log()`
writes to a Rich stderr console and never reaches stdlib `logging`, so any `caplog`
assertion on it is VACUOUS AND GREEN — patch the module's `log` and count calls. That
is a second instance of the counter-not-raise law: a green that cannot fail is not a
pass.

**M21 — the layer of a green must be named.** `host_bash` was banned all session and
the worker's `push` was denied by `network:banned`, so every test run executed inside
the TM container whose `/workspace` is a mount of the repo. Same working-tree bytes,
different interpreter/env — reported as such, never as "passes on host". The operator
must run `git push` and `gh`.

## M22 — `FileSearchTool` output is not file bytes

`FileSearchTool` renders matched text wrapped in `**…**` (display emphasis). A worker that
treats that as literal markdown will fail `ApplyEdits` block-match twice, on text that
looks byte-correct. Cost observed: two failed edits before the third attempt succeeded.
Confirm literal bytes with `sed … | cat -A` or a preview tool before editing markdown that
contains any emphasis. General form of the law: **a tool's rendered output is a view, not
the artifact — never edit against a view.** Same family as "measure at the moment you
depend on it" and as the `caplog`-is-vacuous finding: an instrument that shows you
something other than the thing itself will make you confidently wrong.

## M23 — a regression band scoped by filename prefix is a band scoped by luck

CI went red on `tests/test_wave10a_unavailable_reason.py` after a change to
`tools/container_control.py`, because the local band was `tests/test_container_*.py` —
which excludes `test_wave10a_*` **by construction**. The single group I had explicitly
declared "unverified" in the handoff was the one that failed. Two bands, one green
(994 passed) and one green (1330 passed), both blind to the break.

Rule: scope the band by **what the change touches**, not by what the file is called. For a
changed signature, the correct band is every file that CALLS the changed symbol
(`grep -rn '\.status(' tests/`), not every file whose name shares a prefix. And when a
declared-unverified group is the one that fails, that is not bad luck — it is the band
telling you it was drawn around the wrong thing.

Corollary found in the same pass: a stub that tolerates a keyword (`**kw`) hides a contract
change exactly as well as no test at all. Make stubs take the parameter **explicitly**
(`lambda cid, deep=False:`) and pin the call with `assert_called_once_with(..., deep=True)`.
A stub that merely does not crash is not evidence that the caller asks for the right thing.

## 2026-12-01 — Dispatch tables from a peer agent must be re-derived before ...

Dispatch tables from a peer agent must be re-derived before they are encoded in a tracked doc. Gen 73 / dispatch 024: two of its file:line claims were wrong (agent stream loop is agent.py:1936 with latch :1930-1932, not ~:1883; worker_thread.py:3422-3425 is inside pause(), not a stop/detach path) and one was wrong in our favour (six state sources ARE composed — agent/core/turn_demand.py:78-103 — but the only caller, agent.py:1952, supplies two of six). Method that worked: one read-only worker pass producing claim | verdict (PRESENT/PARTIAL/ABSENT) | file:line | <=3-line quote, with UNMEASURED allowed as an answer; then encode only rows with a root. A doc that copies an unverified table becomes doctrine that cannot be falsified. Sibling trap: `docs/*` is a gitignore catch-all, so a new doc is invisible to `git status` until a `!docs/<FILE>.md` negation line is added — the doc looked written but was unversioned (checked with ls_tree on the commit, not the working tree).

## A computed disposition with no reader is a promise the machine does not keep

`agent/core/turn_demand.py` computes `Demand` + `Disposition` + `DemandSource` for six authorities. Measured: `grep -rn 'Disposition\.'` and `'.disposition'` return ZERO hits outside that file, and the single production caller (`agent.py:1955`, `compose_demand(stop=..., paused=...)`) collapses every source into `halted = True`. So the vocabulary that says "TERMINAL_WITH_REPORT: a report is required" was arithmetically correct and operationally inert. This is why eight tests died silently while "disposing" a report: the disposition was computed and discarded one statement later.

Lesson: when a design doc names a classification (disposition, severity, tier), prove it is LOAD-BEARING by grepping for its readers before building on it. `grep -rn '<EnumName>\.'` is a one-line liveness test for any vocabulary. A classification with no reader is documentation pretending to be control flow — worse than absent, because the doc then cites it as if it were wired.

## Trap: compose_demand precedence inverts the test seam
Precedence is kill > stop > timeout > token_budget > turn_budget > pause. Passing `stop=True` AND `token_budget=True` composes RESUMABLE (stop wins), NOT TERMINAL_WITH_REPORT. A test that wants a budget halt must pass `token_budget=(stop or paused)` and DROP the stop flag.

## Trap: token_budget in compose_demand contradicts the operator ruling
`compose_demand(token_budget=True)` returns `Demand.STOP`. The ruling is that the token ceiling is a RESTRICTION (compaction: Respond + SummarizeTool + write escape) and must never halt. Wiring token_budget into the mid-stream seam therefore silently converts compaction into a halt. Leave it unwired and comment the trap at the call site.

## Test-authoring facts that cost a round trip each
- `make_system_notice(text, kind=...)` WRAPS the text: content becomes `[System Notice: <text>]`, role is `user`, plus `is_system_notification: True` and `metadata['kind']`. So "notice content == detail" fails; assert `detail in content`. Notices are found in history via `(m.get('metadata') or {}).get('kind')`.
- `AgentState.get_allowed_tools()` returns `[]` to mean UNRESTRICTED, so any filter must treat empty as a no-op or it hands the model an empty tool set.
- The agent's mid-stream halt seam only composes from `stop`/`paused`; a budget disposition needs a monkeypatch seam on the module-global `compose_demand` (it is looked up at call time, so `monkeypatch.setattr(agent_module, 'compose_demand', ...)` works).
- `_halt_after(n)` LATCHES true forever; a second generation (report turn) is then killed at its first event. A one-shot variant `_halt_once_after(n)` (true on exactly one poll) is required to test anything after a halt.

## Worker wall discipline (repeated, still the main cost)
The ~120 s wall is consumed BEFORE the first edit if the brief asks for a read phase. Two consecutive calls burned their entire budget reading and returned "no file was modified". Ordering that works: "apply the patch FIRST, then tests, then run, then mutation proof — if wall clock runs short, prioritise apply > test > run > mutation". Also: 118 s requested still gets cut at ~120 s with `cut_by: agent_turn_restriction`, so treat 110 s as the practical ceiling and keep each call to one file edited + one file run.

## 2026-12-02 — Measure the tree before you measure the report; and a doubtful premise must not become a shipped control
**L1. Two instruments or it is a rumour.** The timeout wiring went through: worker reported `73 passed`, and I read the guard line and the new test verbatim off disk before committing — the mutation receipt (`assert 2 == 1` on `interrupted`, the report turn re-halting) is what made the commit message honest rather than hopeful. Contrast the fence: worker claimed 6 applied edits, tree was pristine, and only `git status` in both trees caught it. The difference between the two is not worker quality, it is whether I spent one read verifying.
**L2. A worker that soft-times-out mid-task leaves a tree in an unknown state.** Both timeout events this session left "edits applied, nothing run". Treat a timed-out worker's file claims exactly like a timed-out worker's test claims: unverified, and the destination tree must be re-read before any commit. Better: brief a timeout-prone worker to land *code first, tests second, run third*, and to say plainly what it did not reach — both workers did this well, which is why nothing false got committed.
**L3. When the fix's premise is contested, stop at the doc, not the diff.** The fence fix hung on one unresolved question: which counter restarts, the handle's latched epoch or the persisted registry store? The worker's own note said `_allocate_generation` reads a persisted sidecar — contradicting my KB's "per-process latch". Rather than pick, I parked: branch + a dated decision doc carrying both candidate rules (R1 weaken-and-recover, R2 adopt-and-recover), the F1 consequence of each (a generation-current but unregistered body would dispatch while the operator's view shows another incarnation), and the resume checklist. A permissive fence shipped on a doubtful premise is worse than no fence, because it fails *open* in the one area ranked first (what the user SEES must not lie).
**L4. `_epoch`'s own docstring was the objection I nearly overrode.** "Never re-derived ... a value that drifted with the live worker would make the fence agree with whatever it found." Any fix that has the fence consult the live body must answer that sentence in the same commit or it is re-introducing the exact hole the author documented. Read the docstring of the field you are about to compare against.
**L5. Write-first survives contention.** The fence design existed only in a worker's final message until it was a file with a sha. If the draft had been lost in the tree mix-up, the doc would still have carried it. D1 is not bureaucracy; it is the only reason this session's discarded work is recoverable in one call.

## Worker substrate: measured, 2026-12-03 (Gen 74)

**`Worker(action="reset")` then `spawn` is the clean way to get a fresh worker context.** `Worker(spawn, force=True)` is what leaks server children (8 orphans measured with `ps`: one per force-spawn). A worker instance saturates at ~85-100k tokens and then restricts itself to Respond/SummarizeTool/WorkingDocument; after that every further instruction is wasted. Reset frees the slot and the next spawn gets instance 1 with a clean context. Never force-respawn to "refresh" a worker — reset.

**Worker file tools are rooted at the HOST repo root.** Absolute container paths like `/workspace/...` are refused; use relative paths (`.worktrees/<name>/tools/x.py`). Their shell, however, sees the tree at `/workspace`. Same bytes, two names.

**DockerCodeRunner has a ~30 s DEFAULT command timeout** — a batched recursive grep over /workspace (with .venv) is killed with empty stdout, which is NOT "no hits". Pass an explicit longer timeout, one command per call, and exclude `.venv`/`.worktrees`/`node_modules`.

**pytest in the sandbox:** `/workspace/.venv/bin/python -m pytest` is broken (venv built for 3.12.3, the sandbox `python3` is 3.13.5, so site-packages is invisible). Working incantation: `cd <worktree> && PYTHONPATH=<worktree>:/workspace/.venv/lib/python3.12/site-packages /usr/local/bin/python3 -m pytest <file> -q`.

**`git` is absent inside the worker container.** Any brief that says "commit" or "git status" will fail there; the main session owns git. Worker edits are verified by `git_read status` in the worktree from the main session.

**Two-instrument rule pays for itself.** Dispatched an independent adversarial reviewer (purpose=reviewing, fresh instance) on each finished change: it found 10 real defects in the crash-forensics module (false-death on unreadable boot_id, marker clobbering on pid reuse, 0644 postmortem, swallowed retire failure, unbounded growth) and 5 in the worker-handle fix (a second birth path, an unreachable raise, the loud failure swallowed by `except Exception` → WARNING, non-atomic force loop, a test that could pass with the wiring deleted). Both rounds were worth more than the implementation round.

**A refusal at the wrong layer cries wolf.** Making `ExecutionTracker.register()` refuse every pid-less `subprocess` record would have fired on EVERY tool call, because a `tool_call` event without a pid is a call-START, not a birth. The rule that survived: a record is created only where a child is born; "no child was started" creates no kill-target record and logs once at DEBUG.

**PR bodies** live in `.thoughtmachine/tmp/pr-bodies/<branch>.md`; write them from the same authored text as the commit message (one text, reused verbatim). `git_write push` is refused (network:banned) — pushes and PRs remain the operator's.

## 2026-12-02 — GEN 74 — instruments that lie by name (and two worker-substr...

GEN 74 — instruments that lie by name (and two worker-substrate defects).

1. A `-k` FILTER IS NOT A CENSUS. `pytest tests/ -k "census or inventory or pin or count"` came back 326 passed / 0 failed while `tests/test_tool_host_execution_gate.py` — which owns this repo's spawn census — had TWO red pins, because neither test's NAME contains those tokens (`test_total_tools_spawn_surface_is_three`, `test_debt_entries_name_the_host_run_async_blocker`). The green was real for the tests it selected and worthless as a statement about the census. Rule: to check a guard, run the guard's file by path (or the full suite); never infer a guard's health from a name-matched selection.

2. THE SPAWN CENSUS HAS THREE PINS, NOT ONE. Adding `subprocess.run` to `tools/crash_forensics.py` tripped (a) the undeclared-file assertion, then after declaring it (b) a global pin `total == 3` (now 4, test renamed `..._is_four` — a test named "is_three" asserting 4 is the same lie it guards against), and (c) a literal debt-path set. Per-file count, global total, and set membership must ALL move together. Only `tests/test_tool_host_execution_gate.py` consumes `DECLARATIONS`; no second consumer exists.

3. `policy` vs `debt` in DECLARATIONS is a factual claim, not a mood. `policy` means "refused fail-closed unless the workspace declares allow_host_resources" (precedent: `tools/ci_read_tool.py`). The crash-forensics sysctl read has no such check, so it went in as `debt` with the exit condition named. Gating it on workspace policy would have DELETED the boot identity on unconfigured workspaces — degrading evidence, not gating execution.

4. BROKEN MACHINERY, worker substrate (needs fixing in the original TM workspace):
   - `ApplyEdits` refuses a multi-line find string that starts and ends on whole-line boundaries: "matches only part of line <n> … not a whole line", with a bogus column (12206 on a 740-line file). It appears to model the file as a single line. Workaround used: python string insert in the container + `ast.parse` check. This cost three retries across two turns.
   - `DockerCodeRunner` images have NO `git` binary, so a worker can never run `git status`/`git diff` to confirm what it changed. The orchestrator must always verify the tree itself before committing. Cheap fix: install git in the image, or add a read-only repo-status verb.
   - `/tmp` and `/dev/shm` are mounted `noexec` in the runner, so any test that plants an executable stand-in on PATH cannot work there. Design tests that need no exec: extract the pure part (parse/decide) and pin that; leave the subprocess glue to the platform gate.

5. WHEN AN INSTRUMENT CANNOT RUN, CHANGE THE INSTRUMENT, NOT THE CLAIM. My first portable-test design required a fake `sysctl` on PATH; noexec made it unexecutable and the honest move was to extract `_parse_boottime` and pin the parse (no binary needed) — which then gave a cleaner mutation receipt than the original ever would have.

## 2026-12-03 — the squash-merge tax: measure the COMMIT GRAPH, never the PR page (re-appended: the first copy was wiped by a `reset --hard` in the main checkout)

Stacked PRs + squash merges produce a conflict that looks like a real disagreement and is not. Instance: #557 was squash-merged into dev, so its commit `0c3e1157` is no longer an ANCESTOR of dev though its CONTENT is. #558 (branched on #557) therefore shows "conflict" on every hunk both sides "added" — `<<<<<<< feat/worker-body-visibility / >>>>>>> dev` — when both sides are the same work in different commits.

How to tell the difference, in this order:
1. `git merge-base <dev> <branch>` — if the merge base is BELOW the PR branch's parent, the branch carries commits dev never had. Measured: merge base of dev@87ece62b and #557's tip was `81916b90`, and `42c77565` (a docs commit the branch was built on) was an ancestor of NEITHER dev NOR origin/dev. That is how unrelated content rides into a merge.
2. `git diff --name-only <merge-base> <branch-tip>` — the PR's TRUE changeset. #557 = 7 paths, two of which were not worker work at all (docs/respond-render-audit.md + the .gitignore negation that makes it versionable). The PR page said "worker body records"; only measurement said otherwise.
3. `git rev-parse origin/dev` vs local HEAD — local dev was ONE UNPUSHED COMMIT AHEAD of origin/dev. Merging into "dev" in the UI touches origin/dev, not the tree in front of you.
4. Two-dot `git diff A B` mixes directions and shows dev's own commits as if the branch deleted them. Use merge-base scoping before concluding a branch reverted work.
5. `cat-file commit <sha>` prints the PARENTS. That is how `4944cc1` was cleared: parents `87ece62b` (an unpushed UI fix) + `fe82dd9` (post-#557 dev) — a benign "merge origin/dev into local dev", not a detached-HEAD accident. Reverting it would have orphaned the UI fix.

Resolution rule: keep the PR-BRANCH side of every conflict, because the branch is a SUPERSET (squashed content + its own additions). But resolve by hand ONLY with a gate afterwards — grep for one symbol from EACH side and run the tests. Hand-resolving a merge on code that kills processes, ungated, is how a block silently disappears.

Corollary: when a stacked PR merges, the PR below it must be rebased onto the new dev or its diff silently re-includes the parent's commits.

Delivery corollary: name the rider in the squash message ("also carries docs/X.md + its .gitignore negation from local commit 42c77565, which never reached dev"). Provenance that is not written down is unrecoverable.

WORKTREE corollary (cost us a polluted dev): `worktree_add base=<branch>` CHECKS OUT that branch. To isolate a workstream you must create a new branch FIRST, then a worktree from it — otherwise "work in a worktree" silently means "commit to the shared branch". Always verify: `git branch --show-current` inside the new worktree must name YOUR branch, not the base.

GITIGNORE corollary: `docs/*` is a catch-all. A new doc under `docs/` is INVISIBLE to git until a `!docs/<file>.md` negation is added. A worktree containing only an ignored file reports a CLEAN status — so "status is clean" is not evidence that work was saved. `git add -f` is the wrong fix: it makes the file tracked while every .gitignore-respecting tool (search, globs, lint, agents' own file discovery) still skips it. Prior art to copy: `!docs/DESIGN_STATE_MACHINE.md`, `!docs/respond-render-audit.md`, `!docs/DESIGN_INNER_SIGNALLING.md`.

## 2026-12-03 — the "verify the readers of a renamed signal" probe (cheap, caught nothing twice — keep doing it)

When a change alters the MEANING or TYPE of something other code reads (a flag split into two, a bool return turned into a dataclass), the risk is never the code you edited — it is the reader that now gets a silently *wrong* answer and never errors. Two probes on `fix/pause-control-plane`, ~10s each via worker grep:
1. `_park_event` split into USER PAUSE (`_pause_event`) + PARK: 52 .py refs, only 3 outside the definition file, all prose. Clean.
2. `inject_system_notice` bool -> `NoticeOutcome` (always truthy): 7 production hits, one real consumer, no truthiness coercion. Clean.
Both came back clean, and that is the point: the probe costs a grep and buys the right to say "no silently-wrong reader exists" instead of hoping.

Trap shape to grep for after any type change: `if <call>(`, `not <call>(`, `== True/False`, `is True/False`, `bool(<call>)`.
Deeper lesson (the week's thesis, one more time): a control that cannot do its job must REFUSE LOUDLY or QUEUE, never degrade into silence — three of the four repairs this week (pause, notices, bodies) were the same bug in different clothes: an advisory half that vanished while the binding half kept working correctly, which is worse than neither.

## Worker/tooling measurements (Gen 75, feat/pause-policy-seam)

**Worker turn budget is ~120 s, regardless of `timeout_seconds`.** Spawns requesting 200-300 s were cut at 120-139 s ("agent_turn_restriction"), and one that reported `final` had run 326 s vs a 200 s request. Consequence: a brief that cannot finish in ~2 minutes will lose whatever is last in it. Put the highest-value step FIRST, and split meaty tasks across passes instead of extending the timeout. Always read the diff; a `final` with a soft-timeout shape is not a verified result.

**Container cap does NOT block execution — reuse beats creation.** At 6/6, `DockerCodeRunner` and `ContainerStartTool` both refuse ("Workspace container limit reached (6/6 ...)"), but `ContainerExecTool` against an EXISTING session container ran pytest happily all session. Never conclude "tests cannot run"; probe for an existing container first, and never remove/stop a container to free a slot (that decision belongs to the operator).

**No `git` binary inside the container.** All VCS evidence (status/diff/log) must come from the host-side git tools; in-container work verifies by `sha256sum` + `cp` restores instead.

**pytest output shape:** a project emitting many deprecation warnings will swallow the traceback in a `tail`. Always `-p no:warnings --tb=line`.

**Parallel spawns can fail at dispatch.** Two simultaneous `Worker(spawn)` calls: one landed, one returned `WorkerRuntimeLost: ... failed in the runtime: 'error'` with **`context_ignored`** (the briefing silently never arrived — it looked like the worker rejected the task). `Worker(action="check")` showed it alive with 0 context; a retry succeeded. Recovery: check, then re-spawn. Prefer sequential spawns.

**`git_write commit` file_path shape:** a multi-element array works; a SINGLE-element array is stringified and rejected as `Invalid file path '["x"]' ... pathspec wildcards not allowed`. Pass a plain string when committing one file.

**Attribution technique that paid for itself:** `git_write worktree_add` at the parent commit gives a clean baseline tree; "green on parent, red on HEAD, green again with the mutant flushed out" is the only real causal proof. Removing the worktree afterwards keeps the operator's checkout tidy.

**Switchability recipe (reusable).** To make a design decision flip in one line, a constant alone is not enough — three tests are:
1. AST `Name`-Load count on the constant == 1 (prose naming it cannot inflate the count);
2. the non-default branch pinned explicitly;
3. the DEFAULT exercised UNPINNED plus an explicit value assertion carrying the decision and its date.
Numbers 1 and 3 are what make a flip *loud*. In this session every "configurable" seam initially survived its own mutant (flipping the default left the suite green, and unpinning the duplicate-reply guard left it green) — a mutant that survives means the rule is a rumour, not a safeguard.

**A scoped test run is not a repo-wide one.** Committing on "the files I touched pass" shipped a broken test (`test_pause_reaches_sleep_tool.py::...inside_the_child_process`). A semantic default-flip needs a `-k "<concept>"` sweep across the whole `tests/` tree before the commit, not after.

## Worker and tooling measurements

## 2026-12-05 — 2026-11-25 (Gen 76) · WORKER SLOT TOKEN EXHAUSTION IS UNRECO...

2026-11-25 (Gen 76) · WORKER SLOT TOKEN EXHAUSTION IS UNRECOVERABLE BY THE AGENT. Measured twice, consecutively.
- After ~92k cumulative tokens on one worker slot, tools are stripped to `Respond, SummarizeTool, WorkingDocument`: `Tool 'ContainerExecTool' not allowed. Reason: token.` No read tool, no exec tool, no file edit.
- `Worker(action="spawn", force=True)` does NOT reset the budget. The new instance reported the identical block at 5.7 s elapsed while `token_usage` kept climbing (90,880 -> 92,936). The budget is attached to the WORKER SLOT, not to the conversation/thread. So "respawn fresh" is not a recovery path, and neither is `action='query'`.
- Consequence: once the slot is spent, the session has NO execution instrument left, because the other routes are closed too (`host_bash: banned`, `ci: banned`, container unreachable without exec, container has no git/DNS). Everything degrades to "ask the operator to run it", which spends his time — the exact failure mode the charter ranks most expensive.
- Also note the envelope shape: a token cut reports `cut_by: "agent_turn_restriction"` and `cut.effective_seconds: 300` while `restriction_reason: "token"`, at 13.6 s and 5.7 s elapsed. Time is not the thing that fired; the literal cannot say so (this is §7 item 1 of docs/DESIGN_CONTROL_AUTHORITY.md, reproducing live). And `requested_timeout_seconds` is `null` while I asked for 420 -- the request is silently replaced by the slot's budget and reported as `clamped: false`.
REQUESTED FIX: operator-level reset of the worker slot (restart) must clear the token counter; and a spent slot should REFUSE new dispatches loudly rather than accepting them and returning 5-second "blocked" reports that look like work.

## 2026-12-05 — 2026-11-25 (Gen 76) · CI-visibility channel is closed to the...

2026-11-25 (Gen 76) · CI-visibility channel is closed to the agent, measured turn-by-turn.
- `host_bash` FLAPS between turns. Last turn: `allow` (worker ran gh 2.45.0 + host git). This turn, same worker, verbatim refusal: `Tool requires host_bash:allow, but the effective grant is host_bash:banned (denied by: session grant)`. Any briefing that asserts "host_bash is allowed" is a claim about a past moment — the worker must probe it, and did (D4 worked as designed).
- There is a read-only CI tool (`ci_read`) that would answer `gh run list` / `--log-failed` without a host shell. It is ALSO denied: `requires ci:read, but the effective grant is ci:banned (denied by: session grant)`. This is the broken bit: read-only CI triage currently costs a full host shell, and when the shell flaps shut there is no fallback that is not a full shell.
- Container route is closed for CI work, measured on `audit-probe`: no `git`, no `gh`, `curl` fails DNS (`Could not resolve host: api.github.com`), no GH_TOKEN. So "use the container instead" is not an option for gh/git evidence.
REQUESTED FIX (operator): grant `ci:read` for the session (preferred — read-only, no host shell) or accept that agents cannot observe CI, keeping CI verdicts operator-side. Do not build more workflows that assume the agent can read checks.
- Cost model worth remembering: every push to the PR branch resets 6 workflows x ~15 min. Batch commits (code + doc correction) into ONE push rather than spending a fresh CI cycle per small fix.


## UI legibility: transient system banners are GREY, core context injections are RED (dispatch 069)

Two completely different kinds of text arrive in the same place in the chat UI today, and the UI does not distinguish them:

1. **Core context injections** — the system prompt, a dispatch from the Main agent, a KB/ruling note. These are *contract*: they change what the agent is allowed to do. They must be visually distinct (red / framed), persistent, and never silently scrolled away.
2. **Transient system events** — worker paused, container exited, `git` normalised file modes, a permission grain changed, a slot token hit its wall. These are *status*: they say what the machinery just did. They must be grey toasts — deduped, auto-expiring, cumulative-counted ("3 workers paused") — and **must never be appended to the chat stream**.

Failure mode observed (engineer, dispatch 069): grey banners pile up in the chat stream, push real context out of the window, and are indistinguishable from instructions. A later reader — human or agent — cannot tell which lines are contract and which are an event log. That is the same class of defect as an "upload" watermark on a resumed transcript: the UI is asserting provenance it does not have.

Rule of thumb, cheap enough to apply every time: *if deleting the line would change what the agent may do, it is red and persistent; if it only reports what just happened, it is grey, transient and dedupable.*

Second rule: **one producer of user-visible status per transition.** If a pause is announced by both the REST response and the event bus, the user sees the same event twice and learns to ignore both. Pick one, and make the other silent.

Third rule (same family, from dispatch 069): a long-running transition must not be represented as a dead UI. Pause/stop is a four-boundary distributed transaction (React → FastAPI → Supervisor → Worker → Docker) with no atomicity anywhere, so the button must snap to "Pausing…" immediately and poll, not block on a round trip that may never return.

## 2026-12-07 — Pause/stop control plane ("nervous system") — gen80 session,...

Pause/stop control plane ("nervous system") — gen80 session, measured on dev c128e57c..5941b04f. Full record: docs/gen80-nervous-system-report.md; defects D1-D6: docs/defect-ledger.md.
Six defects: D1 a paused turn persists `content` but drops `reasoning` (agent.py:2664-2668 vs :2048 vs :2679-2680) so a resumed turn cannot recall what it was producing; D2 the resume notice is gated on a one-shot flag (:1617-1619, armed :1540) and never re-reads restriction_reason, unlike the pause nudge (:1572) - so pause->resume->pause injects "Tool calls are allowed." while paused; D3 a mid-stream pause delivers NO notice (the nudge needs pending tool_calls, :1574, and the mid-stream break returns at :2104 before any checkpoint); D4 a paused worker's reply never resolved the caller's future, so the caller waited 420+60 grace+1.05 = 481.05 s and then lost the report (FIXED a3dfae4a); D5 the pause notice reaches the model's context (byte-identical in both main agent and worker) but no operator-visible surface - all three worker_paused sites carry five keys, no text; D6 an interrupted exec reported "NOT killed" as a constant even when the manager's receipt proved the kill ran (FIXED b202751d).
Method lessons, the transferable ones: (1) the operator's screen is an instrument and outranks a code read of one variable - I twice declared "nothing was lost" after checking `content` while the user watched reasoning stream. (2) A missing thing in a transcript is a hypothesis, not a measurement (I claimed no pause notice existed; the code had one, and its GUARD was the defect). (3) Absence is not []: a receipt without a `survivors` key is UNCONFIRMED, never zero survivors. (4) Convert "mystery latency" into arithmetic before theorising: 481.05 s = 420 requested + 60 QUERY_WAIT_GRACE_SECONDS + 1.05 overhead. (5) A constant prose sentence in a tool result is a lie waiting to happen - find its twin (the same sentence existed in docker_code_runner.py, which proved it was copied prose, not an observation). (6) When a probe measures something, it keeps measuring after the dispatcher goes dark: an in-container watcher writing timestamped /proc state to a file beats any read that depends on the caller being alive.
Tooling wrinkle observed: a Worker spawn with timeout_seconds=540 was cut at ~180 s (telemetry cut.effective_seconds 180, cut_by unknown, requested_timeout_seconds null in the envelope) and still delivered its work; treat "status: timeout" envelopes as advice, never as failure, and verify the artifact on disk.

## Provider-layer audit (docs/DESIGN_PROVIDER_LAYER.md, branch docs/provider-layer)

**Web-research techniques that paid off** (all via the sandbox container's curl; host_bash and MCP banned):
- **Capture vendor error envelopes with an unauthenticated POST.** POST to the chat endpoint with a bogus key and you get the real 401/400 body — no credentials needed. Cheapest possible way to pin a schema. Caveat: auth is validated *before* model id, so you cannot observe the unknown-model shape with a bad key.
- **Mintlify docs**: append `.md` to the pretty URL (docs.litellm.ai, docs.anthropic.com, docs.cline.bot). Without it you get 404.
- **Microsoft Learn**: no `.md`/`?download=1`. Fetch `<section>/toc.json` to enumerate exact slugs in one call, and fetch the published **JSON schemas** directly (`developer.microsoft.com/json-schemas/...`) rather than reading schema-generated doc tables. Version-probe by requesting adjacent versions — the 404s are informative (that is how declarative-agent v1.9 / plugin v2.4 were established as newest).
- **JS-rendered docs look like 404s**: openrouter.ai marketing pages, and docs.continue.dev's `/customize/*` returns a 10 KB shell (no `<main>`, no anchors). `/reference` still renders server-side.

**Worker shape that worked for a 4-round research + 3-round writing job**: `purpose=researching|coding`, `style=precise`, `force=true`, ~300 s for research (budget ~28-32 tool calls; expect a token cut near 85k), ~480-540 s for writing. Always state "mark UNVERIFIED rather than guess" explicitly — it produced honest gap lists instead of invention. Give the writer the **evidence file path** (`.thoughtmachine/working_docs/<doc>.json`) instead of pasting evidence into the prompt; the worker can read it and it saves ~20k tokens of prompt.

**Failure mode to design against in writing rounds**: a worker asked for "phases P0-P4 with a specified mapping" silently re-mapped the phases to its own (defensible) ordering and dropped two required phases. Read the output before committing. Fix with a follow-up round scoped to "close these named gaps, touch nothing else" — that recovered cleanly.

**Landing rule that keeps biting**: `.gitignore` has `docs/*`, so every design doc needs its own `!docs/DESIGN_*.md` negation in the same commit. Verify with `git status` (the file must appear as `??`, not be absent) *before* staging. Never `git add -f`.

## 2026-12-05 — live defect: `Worker` refused twice by a token restriction, and the envelope has two shapes

Housekeeping/UI-truth seat. Two dispatch tasks (a doc revision and a new doc) were blocked on two consecutive turns by the same `Worker` error: a token-restriction reason, not a grant and not a timeout. The work was well-specified and a single 94 s spawn executed it once the restriction cleared. Cost: two turns of the orchestrator's context spent re-deriving the same brief, plus one `SummarizeTool` round. Recorded because the failure mode is *not* self-diagnosing — the refusal reads like a permissions problem, so the tempting next move is to re-scope the task or route around it, when the correct move is to wait or to prune context.

### What worked (reuse this)
- `force: true` on a payload-heavy spawn. Worker context accumulates across spawns in a session; without force the previous task's text competes with the new brief.
- One spawn per deliverable, `timeout_seconds: 560` under the documented 600 s ceiling, `style: "precise"`, with the full delta list *and* the explicit "do not touch these files" fence in the same `query`. 94 s / 20 tool calls / 54 k tokens to produce 203 revised lines + a 207-line new doc + a `.gitignore` negation.
- Asking the worker to report **measured** artefacts (`wc -l`, exact heading text, verbatim inserted lines) made the orchestrator's review a diff-read rather than a re-derivation, and it surfaced five places where the existing file contradicted the brief (it named and resolved each instead of silently choosing).
- `meta.struggles` earned its keep: the worker flagged that `FileSearchTool`'s *rendering* doubles `**`, which it had to disprove with `cat -A`. That is a tooling lie that would otherwise be reported as corrupted files.

### DEFECT — the `Worker` result envelope has two incompatible shapes
Same session, same worker, same tool: the first `spawn` returned the worker's JSON at the top level (`content`, `status`, `confidence`, `meta`, `telemetry` all sibling keys). The second `spawn` returned `{"spawned": false, "status": "ready", "response": "<the worker's envelope, JSON-encoded as a STRING>"}` — so `content` had to be parsed out of a string, and `spawned: false` was false (the worker had fully run, 29 s, 24 calls). The third call (`action="query"`) used the same second shape with a `job_id` added. An orchestrator that reads `result["content"]` uniformly gets `None` on half its calls and would then believe the worker returned nothing.
Fix direction: one envelope, always parsed, with a discriminator field; never return the payload as a JSON string; and `spawned` should mean "a new thread was created", which is an orthogonal fact from "a task ran", so it should not sit where readers look for "did work happen".

### Related, same session
`git_read show_file` rejects `file_path` and requires `path` — the error message names the rule ("does not honour file_path"), which is the right error style; worth keeping that phrasing as the template for other argument mismatches.

## P0/S0 provider-layer implementation (branch fix/provider-p0, 2026-12)

**Recon-before-code paid for itself three times.** The audit (written weeks earlier) was wrong on three points that each would have produced a no-op or a wrong fix: (1) the leak surface is **8** sites, not 5 — the three extras are WS-side in `web_ui/backend/server.py`, including `save_provider` echoing the client's payload *verbatim* (`'provider': provider_data`), which leaks the key without touching the registry at all; (2) `TokenCounter.get_model_context_window()` was **dead code** — the live resolver was a duplicate in `tools/workspace/worker_thread.py:3166`; (3) `config_manager.py` does not exist, the 65000/80000 literals live in `agent/config/models.py`, `session_config.py`, `agent/models/worker_definition.py`. Lesson: re-verify path:line claims against current `dev` before briefing a coding worker — a stale line number sends it hunting.

**Also check for an existing precedent before inventing a mechanism.** `agent/config/secret.py` (Secret str subclass + `reveal()`) and `AgentConfig(api_key=Field(exclude=True))` already existed from an earlier wave, with `tests/security/test_api_key_not_logged.py`. The gap was only that the *registry* model (`ProviderProfile`) used neither, and six call sites hand-built dict literals that bypassed the model — so `exclude=True`/Secret alone would NOT have fixed it. The fix that worked: one `public_dict()` view model, every site projects through it, plus a **source-scan test** that fails if a raw `"api_key":` literal reappears in the response modules. Hand-built dicts defeat model-level redaction; grep-style tests are the only durable guard.

**AST-based source scans, not text scans.** A test asserting "the fabricated literal is gone" must scan *code* literals; a raw-text scan fails on the docstring that explains the removal. Cheap, reusable trick.

**Worker round budgeting (measured).** Fresh instance, `style=precise`, `purpose=coding`: S0 slice (8 sites + atomic 0600 write + 10 new tests) = 270 s / 66 tool calls / hit the 85k token wall and still finished. P0 slice = 610 s / 98 tool calls / hard timeout mid-extra-run but all mandated work + suites green. Frontend slice = 577 s / 83 calls, full 903-test suite. Verification sweep = 505 s / 30 calls / 2579 tests. Conclusion: **3 code rounds + 1 verify round** is the right decomposition for a multi-file fix; one round could not have held P0+S0+UI. Tell the worker the priority order explicitly for token-wall partial completion, and always demand exact pass/fail counts *plus* an honest "what I did not run".

**Sandbox facts.** vitest 3.2.7 in the worker container fails to collect anything unless `TMPDIR` points somewhere writable. A worktree has no `node_modules`; symlink it from the main tree (and note a `node_modules` symlink is NOT matched by a `node_modules/` .gitignore rule, so it shows as untracked — never `git add -A` in such a tree).

## Delivery shape, corrected by the operator (Gen 80, 2026-12-07)
Operator's preference, stated directly: **do not write helper scripts for him. Give the few lines inline, write long text to disk.** Reasons he gave: he wants to see what he is doing, and a script hides the commands from him.
Calibration that follows:
- **Short command sequences (<=10 lines)** — inline in chat, he pastes them himself. No wrapper script.
- **Long or repetitive text** (PR bodies, reports, runbooks) — a file on disk, referenced by path. Never a heredoc, never a 90-line chat payload.
- A script is only justified when the thing is genuinely re-runnable and long; even then treat it as a file to hand over, not a convenience wrapper around five commands.
Evidence: the one script I produced for him needed three corrections in 40 minutes (`git rev-parse --short` is single-revision mode and dies on multiple refs; `gh pr view --jq` takes the program as its own value so `-r .state` is invalid; `[ -d "$REPO/.git" ]` is false inside a linked worktree). Three self-inflicted round trips, zero of them about the actual code — the expensive mistakes are the ones that spend his time.

## Authoring a command for the operator is a TOOL SURFACE claim (Gen 82, 2026-12-08)
I handed the operator `gh pr create --branch fix/w4-worker-authority-scope …`. There is no `--branch` flag; it is `-H/--head`. He hit `unknown flag` and had to babysit a failed command — the exact D2/D4 failure mode ("probe the shell, never assume it") applied to the one place I did not apply it: the command *I* author for *him*.

Two errors in one command, only one of them visible:
1. **Invented a flag from memory.** I never probed `gh pr create --help`. D4 says probe capability first; I applied it to my own tool calls all session and not to his.
2. **Assumed the branch existed on the remote.** It did not — I cannot push (credential/egress policy), so a *local* commit is invisible to `gh pr create`. A PR command has three preconditions: the branch is local AND pushed AND the head name matches the remote. I checked none.

**Rule that would have caught both, cheaply:** before putting a command in a message, list its preconditions and measure each with a read-only tool — here: `git_read remote` (origin exists), `git_read rev_parse <branch>` (head = 2ed5b04b), `git_read show_ref refs/remotes/origin/<branch>` (ABSENT ⇒ must push first). Those three reads cost seconds; the failed command cost the operator a turn and his trust in the next command I write.

**Second rule:** if I cannot perform an action myself (push, merge, CI), the handover must state that constraint *in the same message as the command*, not assume he knows. He should not be discovering my permission boundary by hitting it.

**Checklist for any operator-facing command:** (a) does the flag exist — probed, not remembered; (b) do its preconditions hold — each measured; (c) is there a step only he can do (push/merge/CI) — named explicitly; (d) ≤5 lines of why, long text on disk.

## Provider P0/S0 completion — worker-harness lessons (Agent 2)

- **Time is the binding constraint, not tokens.** Rounds that "hang" are almost always long test runs: the full `tests/` tree OOM-kills the ~4 GB worker container at ~5–45 % (`stderr: Killed`, and a piped `| tail` masks it as exit 0). Scope pytest to subdirs/`-k`; always wrap in `timeout N` and pipe to `tail`.
- Full frontend vitest run costs ~400–420 s on this host. Give it its own round with a ≥520 s cap and redirect to a log file, or you lose the summary line to the timeout.
- `vitest` rejects `-q` (CACError); use `--reporter=dot`. Needs `TMPDIR=/workspace/tmp_vt`.
- **Split rounds by surface** (backend commit → frontend commit → payload/plumbing commit) instead of one giant brief. Every split committed cleanly; the two monolithic briefs both blew the wall and returned nothing.
- Demand "report after batch 1" in the brief: a worker that calls Respond early survives a soft timeout; one that saves everything for the end returns silence.
- Docker runner `/tmp` is ephemeral per call — stage intermediate files under `/workspace`.
- Import-time `from x import PROVIDERS_FILE` silently defeats every test that rebinds the store path; read the module attribute at call time.
- Recon before code paid off twice: the operator's "two different provider stores" premise was wrong (one store, a stale WS-pushed frontend slice), and the fix became three small commits instead of a schema migration.
- Committing: stage explicit path lists, then commit with **directory** pathspecs (a deleted file cannot be staged by path in this tool). Never stage `web_ui/frontend/node_modules` (untracked symlink).
