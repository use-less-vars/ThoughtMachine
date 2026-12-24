## 2026-11-18 — ## ACTIVE PLAN — "bring the guarantee machine to a good poin...

## ACTIVE PLAN — "bring the guarantee machine to a good point" (2026-11-18)

Branch `ci/contract-ledger-tripwire` created at `f66345da` off `dev`. Worktree to be added. Goal: convert the contract ledger from *documented* to *machine-guarded*.

**Order is forced by a measured finding** (see bugs_and_fixes "The citation verifier is not forgotten"): `scripts/verify_doc_citations.py` is red on its own target (34 failures). Wiring a red check destroys trust in the gate.

| # | Step | State |
|---|---|---|
| 1 | Fix verifier SHORT-inheritance scoping (document-wide `last_full` → contiguous-block/line scoped) | TODO |
| 2 | `RUNTIME_ARTEFACTS += heartbeat.json` | TODO |
| 3 | Repair 4 genuine defects in `docs/design-worker-lifecycle.md`: un-backtick `agent/core/docker_executor.py` (doc:46, doc:1780), fix off-by-one `worker_execution.py:427-459`→`427-458` (doc:904, doc:959) | TODO |
| 4 | `--doc` support (repeatable) so one run can guard both docs; default unchanged | TODO |
| 5 | Self-test `tests/test_verify_doc_citations.py` (doctored doc → fails; clean doc → passes) | TODO |
| 6 | Repair `docs/CONTRACTS.md:21` `tools/base.py:302-307` → `308-313` (or the `tool_executor.py:800`/`:489` pair) | TODO |
| 7 | Wire into `contract-gate.yml` as a step guarding both docs | BLOCKED on 1-6 green |
| 8 | Node-id pinning in `tests/test_contracts_ledger_parity.py` (PR 2) | TODO |
| 9 | Harden `tests/security/test_git_hardening.py:85-96` skip → hard fail (PR 3) | TODO |
| 10 | Operator-only: add `push: branches:[dev]`; verify required status checks via `gh api repos/use-less-vars/ThoughtMachine/branches/dev/protection` | OPERATOR |
| 11 | Queued separately: `_action_stop` silent skip (`worker_thread.py:9042-9047`) | TODO |
| 12 | Open: crash evidence (traceback above shutdown banner + exit code + checkout) | AWAITING OPERATOR |

**Verification budget note:** running `verify_doc_citations.py` walks the tree with `ROOT.rglob("*")` — likely 1-3s, may brush the container exec kill window. Prefer one command per invocation and expect to hand the full run to the operator.

## 2026-11-18 — ## STATUS 2026-11-18 — PR 1 READY TO PUSH on `ci/contract-le...

## STATUS 2026-11-18 — PR 1 READY TO PUSH on `ci/contract-ledger-tripwire`

Two commits on top of `f66345da` (dev), worktree `.worktrees/contract-ledger-tripwire`, tree CLEAN:

1. **`ba7a587d` fix(scripts): make the citation verifier truthful, and test it** — `scripts/verify_doc_citations.py` (+534/−71 across 2 files) + NEW `tests/test_verify_doc_citations.py`.
2. **`8fbc711d` ci: guard the contract ledger's citations, and fix the one that lied** — `docs/CONTRACTS.md` + `.github/workflows/contract-gate.yml` (2 files, +33/−8).

### What the checker now is (this is the durable part)
SHORT `:NNN` binding = three documented rules, in order: **(a)** same line, PRECEDING only; **(b)** enclosing heading section, never across a heading, blank lines do NOT end a section; **(c)** table rows never inherit. Anything unbound = `unresolved` = FAILURE. BARE paths count only inside inline code spans, via document-level backtick parity pairing runs of EQUAL length. `heartbeat.json` added to `RUNTIME_ARTEFACTS`. `--doc` repeatable. `check_doc(doc, root)` is injectable so tests use fixture trees.

### Measured state
- `docs/CONTRACTS.md`: **64 citations, 64 clean, exit 0** (was 60/60 before the known-gap item was added).
- `docs/design-worker-lifecycle.md`: **exit 1, 76 failures = 1 missing + 20 out-of-bounds + 55 unbound shorthand**. Deliberately NOT gated; recorded as known gap 7 in the ledger + a comment in the workflow.
- `tests/test_verify_doc_citations.py` 9 passed; `tests/test_contracts_ledger_parity.py` 4 passed; workflow YAML parses, 7 steps, 16-file pytest list.

### Next actions
1. **Operator**: push + open PR `--base dev`; run the gate suite. Host path `~/PycharmProjects/ThoughtMachine-dev/.worktrees/contract-ledger-tripwire`.
2. **Operator-only, still open**: add `push: branches:[dev]` to contract-gate.yml; verify required checks via `gh api repos/use-less-vars/ThoughtMachine/branches/dev/protection`.
3. **Next PR**: design-spec citation repair — 76 failures. 55 are table rows that name no file in a code span; the fix is to name the file in the row. A useful prerequisite is a `--repair-suggestions` mode emitting doc line + the section's file, so a human reviews rather than researches. 20 out-of-bounds look like genuine drift (e.g. `:5398` on a 183-line file, `:3189` on a 458-line file). 1 is a backticked negative mention at doc:1780 to un-backtick. Then flip the gate to `--doc` both docs.
4. **PR 2 queued**: node-id pinning in `tests/test_contracts_ledger_parity.py` (its regex can only match backticked `tests/*.py`, so it cannot express `web_ui/backend/tests/test_auth_boundary.py`; nothing checks node-ids or verdicts).
5. **PR 3 queued**: `tests/security/test_git_hardening.py:85-96` — autouse module fixture skips 14 tests when git is absent.
6. Queued separately: `_action_stop` silent skip (`worker_thread.py:9042-9047`); crash evidence (traceback ABOVE the shutdown banner + exit code + which checkout).

### Honest limit of PR 1 (say this in the PR body)
The checker proves citations point at a file that exists with lines that exist. It cannot see that a citation points at the WRONG thing — which is exactly the bug found in `docs/CONTRACTS.md:21` by reading the code, not by running the tool. Machine-checked existence is not semantic truth; the ledger still needs a human reader. Do not oversell the gate.

## 2026-11-18 — ## PICK UP HERE 2026-11-18 — handoff for the next session (w...

## PICK UP HERE 2026-11-18 — handoff for the next session (worker runtime design pass)

### Decided / delivered
- **PR #410 open** (`ci/contract-ledger-tripwire`): citation verifier rewritten + tested, ledger gated at 64/64 clean, semantic fix to `CONTRACTS.md:21`. Waiting on CI. Operator-only leftovers: add `push: branches:[dev]`, verify required checks.
- **Images feature**: approved Option B (sibling `images` field + in-memory bridge store + per-adapter merge), NOT block-lists-in-`content`. Full brief handed to the operator to paste to the other session (worktree `.worktrees/feat-pasted-images`, off dev AFTER 410 merges; must not touch `docs/CONTRACTS.md` or `contract-gate.yml` until then). Their three answers: ephemeral-across-restart YES with honest placeholder; OpenAI-compatible only + raise `UnsupportedContentError`; client-side-only display. Pre-fixes required: `ws_max_size` (re-verify the 1 MiB default against the installed `websockets`), image-only paste rejection (`server.py:1555/:1598`), one `estimate_message_tokens` instead of three estimators, log redaction, and check the duplicated `_normalize_for_frontend`.
- **My claim "workers are threads" was WRONG** — default is `MODE_PROCESS` (env `WORKER_RUNTIME_MODE`). Corrected in `system_architecture`. The "four stores of state" alarm is retracted.

### The worker defect, now correctly diagnosed
Incomplete thread→process migration. `_resolve_worker_thread` name-only path (`worker_thread.py:1047-1052`) filters on `is_alive()`, which is **False forever** for a healthy process-mode worker ⇒ "Worker 'X' is not running". Both `_action_query` and `_action_submit_query` call this resolver BEFORE their mode-aware `worker_is_dispatchable` gate, so the downstream fix never runs for the default call shape. Passing `instance_id` bypasses it.
**Consequence for me:** the agent's only multi-turn mechanism is broken for ordinary calls; every follow-up is a cold re-brief.

### Ordered work (agreed direction: design pass first, then fix; not 100 turns of everything)
1. **Audit the residual raw `is_alive()` sites** for process-mode correctness and severity: `:7049` spawn cap, `:7215-7238` spawn dedupe (**possible duplicate children**), `:8337/:8344` join, `:9213` stop, `:9284` reset, `:8253/:8264/:8307` list/inspect, `worker_registry.py:459` shutdown sweep.
2. **Design-pass deliverables** (scoped to the worker runtime + its state seams, not the whole system): (a) one runtime-state contract doc: who writes `status`, who reads it, what "present" means in each mode; (b) ONE presence predicate replacing all supervisor-side `is_alive()`; (c) contract tests that spawn in process mode and assert query/submit/stop/join/reset/list behave; (d) fix the resolver at the source.
3. **Pause-state seam**: `_action_pause:9099` latches on the proxy and never persists; two clocks (run loop `:4810/:5110` vs tool `:9099`, cleared at `:3027` and `:3674`; `_fence()` passed but not enforced as a total order). Fixes the red `test_worker_tray_truth_fields.py:154` and the lying tray. Also repair-or-delete that file's broken `_registry_teardown:36-57` (dead `t.join()`, overwritten keys never stopped).
4. **Grant workers `git_read`** (never `git_write`). git's absence from the executor is DELIBERATE: executor installs only `nodejs npm` and tmpfs-shadows `/workspace/.git`; git lives in a separate `tm-resource-git` container ("the resource container IS the security boundary", hooks allowed there; host path neutered). Do NOT install git.
5. Still queued from earlier: design-spec citation repair (`docs/design-worker-lifecycle.md`, 76 failures: 55 table rows needing a file named in the row, 20 likely drift, 1 backticked negative mention at doc:1780); node-id pinning in the parity test; `test_git_hardening.py:85-96` autouse skip hides 14 tests.

### Unverified / to confirm
- Whether the worker-template `enabled_tools` can carry `git_read` (UNESTABLISHED).
- Whether anything overlays git onto the *executor* on demand (UNESTABLISHED; all overlay refs name the resource image).
- Whether `query` with an explicit `instance_id` works today (the discriminator that would have caught my error — test it first).
- The docs quoted for the git contract declare their own scope (branch `feat/workspace-panel`, HEAD `b23c26b`); re-verify `git_info_tool.py:1034-1044` fail-closed refusal before relying on it.

