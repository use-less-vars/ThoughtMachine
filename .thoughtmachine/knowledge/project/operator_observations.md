---
tier: 0
title: Operator observations
owner: operator
last_verified: 2026-12-05
verified_against: []
expires_when: never
---

# Operator observations

Private KB. Append-only, newest at bottom. One line per item, tagged.
Capture rule: an operator statement that sounds like a finding, intent, preference, or recheck gets written here in the same session, or it did not happen.

Tags: `[intent]` wanted feature/direction · `[finding]` observed problem · `[preference]` how the operator wants things to work · `[recheck]` verify again later · `[question]` open, no owner.

> ### 2026-10-17 — Gen 45 — CORE WORK HAS MOVED. This file is a LOG, not a backlog.
>
> **All *pending* core work now lives in one place: `project/core.md`.** Contents there:
> **C1–C9** (feature backlog) · **§0.1 D1–D3** (verified core-loop defects — *gates*, not candidates) ·
> **§6** (pointers to core-adjacent items deliberately kept elsewhere) · **§7** (proposed sprint order,
> with D1–D3 as step 0).
>
> Why: a 2026-10-17 consolidation found core items had leaked out of `project/core.md` (stale since
> 2026-10-11) into *this* log, plus `project/current_map.md` and `project/four_arc_map.md`
> ("Arc 4 — Core"), `project/thoughtmachine_current_state.md` ("Named and held → Core backlog"),
> `personal/parking_lot.md`, `personal/task_tracker.md`, `project/roadmap.md` and
> `project/open_items_register.md` §11/§16. Eight pending items had no home in the file that was
> supposed to be the single home.
>
> **Searcher: start at `project/core.md`.** Add new pending core items **there**, not here. Entries
> below remain as the historical record of when each item was observed.
>
> **Named pattern (Main Gen 38, 2026-10-17): `log-reads-as-backlog`** — a chronological log whose
> *shape* signals a backlog *role* it does not serve. A `displayed≠enforced` variant at the KB level.
> This badge is the remedy; keep it here permanently. Canonical entry:
> `project/working_agreements.md` → "Named pattern: `log-reads-as-backlog`".

- `[intent]` `feat/fresh-install-diagnostic` (queued, Gen 51 close). Fresh install issues: missing vault, provider schema errors, `host_bash` silent fail. Needs startup banner + `install-doctor`.
- `[finding]` `hygiene/enable-pr-auto-merge` (infra, Gen 51 close). Repo setting `enablePullRequestAutoMerge` is off; requires manual `gh pr merge`, which defeats the structural fix for `verification-accepted-without-reading` (`working_agreements.md`, Gen 51).

Relocated: 82 older blocks (94914 B) -> `_archive/project/operator_observations_2026-12-17.md` [kb-relocated: archive=_archive/project/operator_observations_2026-12-17.md; blocks=82; bytes=94914; split=2026-10-17; sha256=dacc858ea0db572c76206259bb56ac130c75da1b4207ff3f214c88864e0cc92f]
## hygiene/stale-working-doc-719e62e85d56 — Gen 43, 2026-10-14

`.thoughtmachine/working_docs/719e62e85d56.json` chunk D is wrong at HEAD
(`6df5164a`) on two points:
1. claims `_restrictive_merge` passes the permission_footprint through — it does not.
2. claims `_WORKER_BLOCKLIST` contains `MCPValidator` — actual blocklist
   is `{Worker, CheckSystem, KnowledgeBaseTool}`.
Surfaced by Wave 8 read-first (pass 1, A1). Do not seed a fix brief from
this file. Remediation: append a STALE header, or archive. Record kept.

## hygiene/reports-dir-not-tracked — Gen 43, 2026-10-14

`.thoughtmachine/reports/` does not exist at HEAD (`6df5164a`). All reports
there are untracked artifacts. Relevant to the KB tracking question — if
reports are meant to be evidence, address in the realm-split ruling.

## hygiene/kb-tracking-understated — Gen 43, 2026-10-14

Elevates `hygiene/kb-two-realm-classification`. At `6df5164a`,
`.thoughtmachine/knowledge/project/` tracks only 9 files. Untracked but
cited as authoritative: `status.md`, `operator_observations.md`,
`design_permission_facts_ownership.md`, `design_layers_and_truth_ownership.md`,
`arc_c2_worker_blueprint.md`. The two-realm framing understates this:
most of the public-realm KB is simply not tracked. Awaiting Main ruling.


## bug/container-turn-start-reap-kills-running — Gen 43, 2026-10-14

Ticket: `.thoughtmachine/working_docs/ticket-bug-container-turn-start-reap-kills-running.md`

Field report, reproduced 2/2. At each turn start, running `free_use`
containers are reaped; the trigger is the incoming query — so asking for
results destroys the job. Two runs lost 95% and 98.4% of budget.
Wave 9 (friend fix) territory. Not yet established as THE friend incident.
Mandatory input to Wave 9's read-first.

## bug/live-view-container-stale-no-push — Gen 43, 2026-10-14

Operator observation during live use. New containers do not appear in the
live view panel until a manual F5. Layer 4 / Inv.5-adjacent — the UI does
not show what the core knows. Filed as a UI-sprint candidate, not a wave.
Ticket: .thoughtmachine/working_docs/ticket-bug-live-view-container-stale-no-push.md

## Friend-reported bugs — the concrete list — Gen 43, 2026-10-14

**Retires the singular "the friend incident."** Multiple reports,
named individually. The phrase was used loosely by Gen 41, inherited
undefined by Gen 42, inherited again by Gen 43. It referred concretely
to reports 1 and 2 below (same friend, same Mac, same discovery session).
It is NOT the container turn-start reap; it is NOT "three workspaces
fail deterministically" (that was attached to the reap defect, never
confirmed). Do not use the singular.

1. **macOS substrate — `git_read` "dubious ownership"**
   - Symptom: `fatal: detected dubious ownership in repository at
     /workspace/KI-Basis-Framework` (exit 128), while native git in the
     same container worked.
   - Root cause: Docker Desktop VirtioFS uid-flap under bursty access.
   - Cure: gRPC-FUSE (environment; no code change).
   - Status: cured on the friend's machine; deeper detector held on C3 probe.
   - Filed: `bug/virtiofs-uid-flap-macos` (HELD).

2. **macOS launcher — `start_thoughtmachine.sh` assumed Linux-only tools**
   - Symptom: fresh Mac user cannot launch the machine without local
     patches to `scripts/doctor_checks.py` and `start_thoughtmachine.sh`.
   - Fix: PR #101 = `f2e8bbb8`.
   - Status: merged; gated by Wave 7's macOS launcher lane (#109).

3. **[OPEN — operator to confirm any further reports]**

**Placement.** Each item above lives in its own ticket/strand. This entry
exists to retire the term and give the two known items one home.


## Friend-reported bugs — item 3 CLOSED — Gen 43, 2026-10-14

Operator confirms: the full set of friend reports was —

1. git slash-path issue — unrelated to current work.
2. envelope selection not working — pre-feature; the selection time gate
   did not exist when the report was made. Not a bug against current code.
3. macOS dubious-ownership (`git_read` exit 128) — gRPC-FUSE toggle,
   Docker Desktop env, cured.
4. macOS launcher broken as pulled — fixed by PR #101 (`f2e8bbb8`);
   CI gap (no macOS smoke) closed by Wave 7 (#109 gating Darwin lane).

None is the container turn-start reap. **The singular "the friend incident"
is retired for good.** The container reap stands alone.


## Container taxonomy as stated by the operator — Gen 43, 2026-10-14

Recorded verbatim-in-substance because the reaped container's label
(`container_type = free_use`) needs to be read against this model.

**Free-use containers** — the workspace-runtime image, agent/worker
freely accesses. No specialized capabilities — deliberately no git,
because a shell-out to git would bypass the permission system.
Two invocation modes:
- **Ephemeral** — `DockerCodeRunner`. Short-lived, blocking, one-shot:
  spawn, run command, result returns in the same tool call, container
  deleted/recycled. Not meant to run long.
- **Persistent** — `ContainerExec` / `Start` / `Stop`. **Workspace-owned**,
  not a one-shot-worker container. Intended for long user jobs (training,
  heavy compute, simulation). The "user machine in the workspace" —
  spawned with a job, returned to later for results. **Meant to survive
  across turns.**

**Resource containers** — base image + a specialized tool (e.g., git).
**Not** free-use. Gated through the permission system via specialized
tools; a `git:read` session cannot forward a write. Capability-rich,
permission-gated.

**Bearing on the reap defect.** The reaped container was created by
`ContainerStartTool` and carried `container_type = free_use` — i.e. a
**persistent free-use** container, exactly the class the operator says
must survive. The turn-start sweep reaping *running* `free_use` containers
kills persistent containers as collateral. Whether the sweep is
over-broad (meant for ephemeral leftovers) or categorically wrong is
Wave 9's read-first's question.


## Anti-pattern family — new member — Gen 43, 2026-10-14

**`brief-internally-contradictory`** — the brief names two mechanisms
that cannot both be true at once. This generation's instance: a read-
only wave whose brief also said "work in a worktree." A worktree
creates repo state; read-only means no repo state. The spare agent
caught it and used no worktree.

Same shape as the other members — the brief names a mechanism it isn't
actually using, or names two mechanisms that conflict. Carry.

Family now:
- `marker-filtered-as-full`
- `diff-without-base-SHA`
- `brief-built-around-an-assumed-trigger-without-a-named-caller`
- doc-claims-state-source-that-doesn't-hold (dispositions-doc member)
- **`brief-internally-contradictory`** ← new

## hygiene/root-level-python-modules — Gen 43, 2026-10-14

Operator observation from the dev root-view. `docker_executor.py` in
repo root is already filed as `hygiene/docker-executor-out-of-repo-root`.
Same shape, additional files: `live_smoke_docker.py`,
`setup_workspace.py`, `start_windows.py`, `thoughtmachine_entry.py`.
All root-level Python modules that likely belong under `scripts/` or a
package. Not urgent; hygiene-sprint candidate. Do not touch during the
reaper work.


## Pattern — one funnel per fact-class — Gen 43, 2026-10-14

Named by Main, 2026-10-14, in the Wave 9 re-scope ruling. Recorded here
because it is a pattern, not a ticket.

> **One funnel per fact-class.**

Permissions have one — `security_gate.get_effective_permissions`.
The ceiling has one — D3's `resolve_effective_ceiling` (design intent).
Container lifecycle does NOT, and every bug in Wave 9 is a consequence.

The Wave 9 read found **four** implementations of "container state
doesn't match — destroy it":
- `docker_executor.py::verify_container_integrity` (compare-and-destroy)
- `DockerExecutor._ensure_container` (inline compare-and-destroy)
- `get_integrity_status` → `GET /api/container/integrity` (destructive GET)
- `server.py` startup scan (third compare-and-destroy)

Four verbs (`stop`, `remove`, `remove(force)`), four triggers, four
selectors. No shared code. No lifecycle events. **Inv.6 in its purest
form** — four functions computing the same decision with no shared
implementation.

Same disease as: R1/R2 (two counters, three limit resolvers); R13 (two
catalogs); the ceiling chain before D3; the sweep born before the
free_use class split.

**The recognition.** D3 established "one funnel per fact-class" for the
ceiling. It was never extended to Layer 3 (container lifecycle). Layer 3
was named "uneven" in the machine model from the start and left for
later. Later is now.

**Wave 9a is the funnel.** One function — the sole path that can end a
container's life — taking (actual state, intended state, session grant)
and returning one of: use / refuse / stop / reap. Fail-closed: if it
cannot decide, it refuses, it does not destroy. Every site that stops,
removes, reaps, or reconciles a container re-points at it. The dead code
is deleted. The destructive GET becomes a non-destructive read that
surfaces the funnel's verdict — it does not execute it.

Carve-out: the destructive `GET /api/container/integrity` cannot wait
for the funnel. It violates HTTP semantics at the API boundary — a
UI-lies class bug at the protocol layer. Anything enumerating endpoints
can hit it. In 9a's scope by necessity.

## Read-beats-ruling — two refutations this generation — Gen 43, 2026-10-14

Two refutations happened in Wave 9, both aimed at Main, both headed off
before a line of code was written:

1. **Main's H1** — "the sweep is the turn-start reap." Refuted by the
   Wave 9 recon. The sweep hard-skips non-exited containers; cannot
   touch a running one.
2. **The one-pass named location** — `session_lifecycle.py::verify_
   container_integrity`. Refuted by the verification read. That chain is
   dead code; the file is never constructed at runtime. The live path is
   `web_ui/backend/bridge.py::WebAgentBridge._maybe_re_sync_container`.

Carry these. They are the discipline paying back — the reads caught what
the rulings missed. Both had the same shape: **a plausible mechanism
named without a named live caller.**

Related anti-pattern family member (this generation):
`brief-internally-contradictory` — read-only + worktree, in the same
brief. The spare caught it.


## hygiene/query-loss-mitigation-adopt-spec-on-disk — Gen 43, 2026-10-15

Two consecutive dispatches (N2' read, 0a read) lost the query text to
context compaction mid-run. Both flagged it honestly; the enumeration
survived but the question mapping was reconstructed from memory.

Mitigation applied on the 0a-adversarial pass and it WORKED: the full
spec was written to disk (`working_docs/wave9a-0a-adversarial-spec.md`)
and the dispatch `query` was three lines pointing at the file. The
worker compacted TWICE, re-read the spec from disk, and re-verified.

**Adopt as standard dispatch shape going forward:** spec on disk, short
query pointing at the file. This is a KB-level practice, not a ticket.

## hygiene/scratch-exp2-untracked — Gen 43, 2026-10-15

`.thoughtmachine/working_docs/scratch/_exp2.py` (or equivalent path)
is an untracked scratch file directly calling `resolve_container_config`.
sha256[0:16] `02b4664d39c256f7` @ 2026-10-04 14:22:11Z. Flagged by 0a
and 0a-adversarial. Not in any wave; hygiene-sprint candidate. Do not
touch during the 9a work.

## hygiene/adversarial-envelope-missing-own-hash — Gen 43, 2026-10-15

The N2'-adversarial and 0a-adversarial worker envelopes both omitted
the report's OWN byte-size / line-count / sha256, while providing
source-file hashes. Minor deliverable gap. Worth pinning in the worker
brief template: "report must include its own size and hash." File under
the dispatch-shape hygiene thread.

## Read-refines-ruling — distinction recorded — Gen 43, 2026-10-15

Main's ruling, 2026-10-15: name the count accurately.

- **Refutations** (2 this generation): the ruling was wrong.
  - The sweep is the turn-start reap — refuted; sweep hard-skips
    non-exited.
  - The named location `session_lifecycle.py::verify_container_integrity`
    — refuted; that chain is dead code.
- **Refinements** (2 this generation): the shape was bigger than the
  ruling knew.
  - Site count grew from 1 to ≥5.
  - "Third source of truth" (admission) — refuted as stated; it is a
    second resolution of the same vault-backed envelope with independent
    capability provenance, NOT a third permission source.

Refutations = discipline headed off a wrong path.
Refinements = discipline found the shape was larger.
Both are the read working. Do not flatten into one number.


## hygiene/development-guides-dirty-change — Gen 43, 2026-10-15

`.thoughtmachine/knowledge/project/development_guides.md` is tracked and
currently dirty. Contents: the 0b orchestrator's KB entry recording three
corrections (session_lifecycle.py dead, integrity GET destructive, branch
does not fix the turn-boundary kill) + the W5 fix pattern. Applied by the
0b agent; header fix applied locally.

**Not committing.** Main's ruling: host-local KB; tracked files are
anomalies awaiting the realm-split. Leave dirty like the parked audit md.

If the working-tree change is lost (checkout / stash drop), the content is
reproducible from `.thoughtmachine/reports/wave9a-0b-fix-report.md` and
the session transcript.

Folds into `hygiene/kb-two-realm-classification`.


## feat/checkSystem-runtime-version — Gen 43, 2026-10-15

Filed. Operator asked for this 2026-10-14; Gen 43 acknowledged in
conversation but did not write the ticket. **Miss recorded.** The
conversation was the substantive exchange; the file is the record.
Ticket: .thoughtmachine/working_docs/ticket-feat-checkSystem-runtime-version.md

The feature: `CheckSystem query='version'` returns the commit + branch +
dirty flag **as loaded at process start**, not a live `git rev-parse`.
Operator's framing: "not the current codebase hash — the start-time
loaded param."

Three incidents this generation where it would have helped:
- Field bug version unknown (image build_hash ≠ runtime commit)
- Q1 check "does the field binary predate #90" unanswerable
- Every "did this merge fix it" question is inferential without it

Arc 2. Independent of 9a. Gen 44 dispatches.

## Anti-pattern family — member 4: `self-estimated-as-measured` (Gen 44, 2026-10-16)

**Shape:** a report names a mechanism it didn't use. Member 4 = a duration
reported as if measured, when it was estimated by the worker itself.

Same family as the existing four members:
- `marker-filtered-as-full`
- `diff-without-base-SHA`
- `brief-built-around-an-assumed-trigger-without-a-named-caller`
- `brief-internally-contradictory`

**Evidence:** four waves self-estimated:
- T1c - ~4200 s self / 508.6 s actual (2-8x)
- HIGH - 1510 s self / 455.9 s actual (3.3x / 2x)
- followup - 68.9 s self / 130 s actual (1.9x)
- M7 read - ~180 s self (estimate) / 106.2 s actual (1.7x, opposite direction)

**Remedy (symmetric to the family):** the report labels the number's origin,
or it doesn't report a number. The dispatch-report-duration ticket is now
load-bearing; measurement is the precondition for overnight-run planning.

**Filed:** 2026-10-16, Gen 44.

## Anti-pattern family — 7th member: `claimed-mechanism-not-used` (Gen 45, 2026-10-16)

**Shape:** a tool or report names a mechanism it didn't use.

**Instance:** worker's `commit` op claims selective commit
(`git commit -- <paths>`). When the path filter fails to name a
worktree-absent path, the tool commits the **whole staged set** rather
than aborting. On 10b, this swept `agent/presenter/session_lifecycle.py`
into commit `271b7120`; the commit had to be rewritten as `0eefb8fa`.

**Remedy (symmetric to the family):** the tool commits selectively, or
it reports that it committed the whole set. No third option.

**Filed:** 2026-10-16, Gen 45.

## Anti-pattern family — 2nd instance of `brief-internally-contradictory` (Gen 45, 2026-10-16)

**Shape:** a brief's fence contradicts its own instruction.

**Instances:**
- 1st (Gen 43): Wave 9 read-first brief — fence said "read-only, only
  the report is written"; instruction said "work in a worktree" (which
  creates repo state).
- 2nd (Gen 45): `wave10b-docker-executor-move.md` — fence listed
  `agent/presenter/session_lifecycle.py` under MUST NOT TOUCH; the file
  imports `docker_executor.verify_container_integrity` at two sites
  (321, 377 after the move), so "update every import site" required
  touching it. Worker chose correctly.

**Filed:** 2026-10-16, Gen 45.

## Anti-pattern family — 8th member: `described-as-ruled` (Gen 45, 2026-10-17)

**Shape:** a doc section carries `[RULED]` but only has evidence to describe,
not to rule. The section names a mechanism (a ruling) it didn't use (a
description).

**Instance:** `design_container_lifecycle_contract.md` §6 (as filed, untagged)
described `_ensure_container`'s fast-path destroy-on-drift as "deliberate;
pinned by tests/trust/test_toggle_live.py." No owner stated the intent —
what pinned it was a *test*, and what "deliberate" rested on was a *read* of
the test. §9 (later, Main Gen 38) ruled the same behaviour is the bug.
§6 is superseded.

**Remedy (symmetric to the family):** a section that says "this is
deliberate" is a ruling only if an owner stated the intent. Otherwise it is
a description with a ruling tag — write it as a description, not a ruling.

**Filed:** 2026-10-17, Gen 45.

## bug/panel-remove-no-feedback (Gen 45, 2026-10-17)

**Supersedes:** the "silent reconcile-refuse" hypothesis for
`bug/container-remove-ui-no-op`. That mechanism is impossible on this path:
the remove branch calls `manager.remove(container_id)` directly
(`web_ui/backend/server.py:4441` → `workspace_container_action`), which
builds `ContainerIntent(kind="reap", explicit=True, reason="explicit_remove")`
→ reap wins unconditionally. `reconcile` cannot refuse it.

**Actual mechanism — two layers of the same class:** *a call that returns a
status, whose status is discarded.*
- `web_ui/frontend/src/components/workspace/ContainerListPanel.jsx:243-262`
  (`dispatch`) does `await fetch(...)` then `await refresh()` and never
  inspects `res.ok`. Any error response is invisible to the operator.
- `web_ui/backend/server.py:4508-4512` ignores `manager.remove()`'s returned
  status.

**Narrows the repro:** the button only renders for ephemeral rows
(`ContainerListPanel.jsx:77`). So a 403 from `server.py:4479` (runtime/
non-ephemeral refusal) or a successful remove with a stale list both look
like a no-op.

**Resolved (2026-10-17, same-day read): INTENDED-UX.** The ephemeral-only
render is deliberate — four surfaces agree: author comment
(`ContainerListPanel.jsx:21-22`), render gate (`:77`), T11 tests
(`ContainerListPanel.test.jsx:265-267`), and server 403
(`server.py:4479-4483`). Persistent rows own Stop/Start/Restart/Resize
instead. The ticket reduces to the no-feedback defect alone
(`dispatch` not inspecting `res.ok`; endpoint discarding
`manager.remove()`'s return).

**Filed:** 2026-10-17, Gen 45.



### Second clause (2026-10-17, from P7 404 investigation)

The panel does not refetch after a *failed* action, only after a
successful one (`ContainerListPanel.jsx:313-317` returns on `!res.ok`
without `await refresh()`). Consequence: a stale row survives, and every
subsequent click is guaranteed to repeat the failure — a 404 becomes a
permanent broken button. Fix: refresh on both success and failure paths.


## Anti-pattern family — 3rd instance of `brief-internally-contradictory` (Gen 45, 2026-10-17)

**Shape:** a brief's fence contradicts its own instruction.

**Instances so far:**
1. Gen 43: Wave 9 read-first brief — fence "read-only, only the report
   is written" vs instruction "work in a worktree" (which creates repo state).
2. Gen 45: `wave10b-docker-executor-move.md` — fence "MUST NOT TOUCH
   session_lifecycle.py" vs "update every import site" (that file imports
   `docker_executor.verify_container_integrity` at two sites).
3. Gen 45: `fix-container-remove-interim.md` — fence "do NOT touch
   web_ui/backend/server.py" vs goal "operator-only removal must work"
   (server.py:4481-4490 is the file that enforces it).

**Pattern:** the fence and the goal are written separately; the fence
doesn't know what the goal requires. Fences are written to bound scope;
goals are written to name outcomes. When they contradict, **the goal wins
and the fence is wrong.** The remedy is a rule, not a longer fence: the
spec author writes the fence AFTER reading what the goal requires.

**Filed:** 2026-10-17, Gen 45.

## Family class-shape note — `declared-but-not-enforced` (Gen 45, 2026-10-17)

**Not a member. A class-shape observation about what the family hunts.**

The anti-pattern family hunts facts that name a mechanism they didn't use.
`declared-but-not-enforced` is the same hunt, direction-agnostic: a fact
that names an enforcement it didn't have. Both are "a control exists in
one layer but not its paired layer."

**Three instances in Gen 45:**

1. `capabilities.json` fields — declared as hardening, silently inert.
   Closed by declaring INERT in the manifest. (Message-side lie: declared
   as active, wasn't.)
2. `container:remove` — a grain the store drops, the API 422s, the UI
   can't render. Closed by deleting the string. (Message-side lie.)
3. **"operator-only" — a rule whose operator path 403s.** Closing now by
   making server.py's `workspace_container_action` allow persistent
   remove for the operator. (Enforcement-side gap: declared as available,
   wasn't.)

**Diagnostic:** a control exists in the message layer but not the
enforcement layer, or vice versa. The tell: one side names a remedy the
other side refuses. When you find it, check both sides before choosing
which to fix — sometimes the message is wrong, sometimes the enforcement
is wrong, sometimes both. Instances 1 and 2 were message-side lies.
Instance 3 is enforcement-side. Same class, different direction.

**Filed:** 2026-10-17, Gen 45.

## Family class-shape note — `destructive-before-validate` (Gen 45, 2026-10-17)

**Not a member. A second class-shape observation about what the family hunts.**

The anti-pattern family hunts controls that name a mechanism they didn't
use. `declared-but-not-enforced` is one direction (the control exists in
one layer but not its pair). `destructive-before-validate` is a different
direction: an action whose side effects happen **in the wrong order** —
the destructive half runs before the validating half.

**Instances found in the container audit (2026-10-17):**

1. **Resize destroys before it validates** — `server.py:4648-4661`
   persists the new `intent_snapshot`, removes the container, then
   attempts `start()`. `mem_limit` is never format-checked (free text),
   so `"banana"` deletes the container and then fails to recreate it.
2. **Recreate branch has no rollback** — `infra/container_manager.py:2063-2150`.
   If `attach_container` fails after `_run_container` succeeded, a live
   container survives with no record; nothing tears it down.
3. **Orphan window** (Q9) — if Docker creates the container but the API
   call fails on the return path, the stub record is deleted and the
   container survives unrecorded with a dangling record label. Cleanup
   never runs.

**Remedy (symmetric to the class):** validate first, destroy only after
validation passes. Never the reverse. A destructive side effect must
follow its precondition, not precede it.

**Filed:** 2026-10-17, Gen 45.

## Audit reading rule — trust positives, verify negatives (Gen 45, 2026-10-17)

An audit that searches the wrong paths is **right about what it found
and wrong about what it didn't find.** Two kinds of claim:

- **"The thing exists but doesn't do what its name says"** — trust
  these. The audit found the thing and read it.
- **"The thing doesn't exist"** — verify these. The audit may have
  searched wrong.

**Evidence:** the 2026-10-17 container audit claimed
`design_container_lifecycle_contract.md` and `design_resource_contract.md`
do not exist; both live at `.thoughtmachine/knowledge/project/`, which
the audit didn't search. Two false negatives out of the audit's nine
questions.

This is the audit-equivalent of "premise-verified-before-RED." Applies
whenever reading an audit report: consume the positive findings as
evidence, verify the negative ones before acting on them.

**Filed:** 2026-10-17, Gen 45.

## Ticket-wrong-file pattern — two instances in one wave (Gen 45, 2026-10-17)

**Shape:** a bug ticket names a symptom + a mechanism, and the mechanism
is wrong while the symptom is real. The fix-wave worker finds the real
mechanism and either re-scopes or fails to reproduce.

**Instances this generation:**

1. **`bug/panel-actions-no-op`** — the ticket named the four verbs but
   suggested `ContainerListPanel.jsx`'s `dispatch` as the mechanism
   (`res.ok` check). The actual cause was the 401 actor gate on
   record-keyed routes, one layer up. Symptom was real; the mechanism
   cited was a symptom of the mechanism, not the mechanism.

2. **`bug/panel-unsaved-state-after-apply`** — the ticket named
   `SessionSidebar.jsx` as the location of the "Unsaved Permission
   changes" dirty flag. There is no dirty flag in that file. The real
   defect was in `ConfigPanel.jsx`: `permsDirty` compared the full GET
   raw map against a canonical-key-only baseline. The symptom (Apply
   stays blue after successful PUT) was real and is fixed.

**Pattern:** the person filing the ticket was reasoning from the UI
behaviour to a plausible mechanism, but not reading the code. Both
times, the read found a different code path than the ticket named.

**Remedy:** tickets that name a mechanism should carry a "read first"
step — cite the exact function/symbol you *think* is the mechanism, and
have the worker verify before dispatching. Same shape as
`brief-built-around-an-assumed-trigger-without-a-named-caller` but
one level down: the mechanism, not the trigger.

**Filed:** 2026-10-17, Gen 45.

## Ticket-wrong-file pattern — two instances in one wave (Gen 45, 2026-10-17)

**Shape:** a bug ticket names a symptom + a mechanism, and the mechanism
is wrong while the symptom is real. The fix-wave worker finds the real
mechanism and either re-scopes or fails to reproduce.

**Instances this generation:**

1. **`bug/panel-actions-no-op`** — the ticket named the four verbs but
   suggested `ContainerListPanel.jsx`'s `dispatch` as the mechanism
   (`res.ok` check). The actual cause was the 401 actor gate on
   record-keyed routes, one layer up. Symptom was real; the mechanism
   cited was a symptom of the mechanism, not the mechanism.

2. **`bug/panel-unsaved-state-after-apply`** — the ticket named
   `SessionSidebar.jsx` as the location of the "Unsaved Permission
   changes" dirty flag. There is no dirty flag in that file. The real
   defect was in `ConfigPanel.jsx`: `permsDirty` compared the full GET
   raw map against a canonical-key-only baseline. The symptom (Apply
   stays blue after successful PUT) was real and is fixed.

**Pattern:** the person filing the ticket was reasoning from the UI
behaviour to a plausible mechanism, but not reading the code. Both
times, the read found a different code path than the ticket named.

**Remedy:** tickets that name a mechanism should carry a "read first"
step — cite the exact function/symbol you *think* is the mechanism, and
have the worker verify before dispatching. Same shape as
`brief-built-around-an-assumed-trigger-without-a-named-caller` but
one level down: the mechanism, not the trigger.

**Filed:** 2026-10-17, Gen 45.

## Sibling pattern — `ticket-names-wrong-site` (Gen 45, 2026-10-17)

**Not a family member. A sibling pattern.**

The anti-pattern family is about **reports naming a mechanism they
didn't use**. `ticket-names-wrong-site` is about **tickets naming a site
they didn't verify**. Same remedy (read first), different artifact class.

**Two instances this session:**

1. `bug/panel-actions-no-op` — the ticket suggested `ContainerListPanel.jsx`'s
   `dispatch` as the mechanism (`res.ok` check). The actual cause was the
   401 actor gate on record-keyed routes, one layer up.

2. `bug/panel-unsaved-state-after-apply` — the ticket named
   `SessionSidebar.jsx` as the location of the "Unsaved Permission
   changes" dirty flag. That file has no dirty flag. The real defect was
   in `ConfigPanel.jsx`'s `permsDirty` comparison.

**Remedy:** a ticket that names a code site cites a symbol, and the
worker's first step is to **verify the symbol has the defect before
implementing.** That's premise-verified-before-RED applied to the
ticket, not just the fix.

**Related to the family** — same shape (`the ticket is reasoning from a
symptom to a plausible mechanism, not reading the code`) but the
mechanism claim is embedded in the ticket, not a report.

**Filed:** 2026-10-17, Gen 45.

## 2026-10-18 — Gen 38 seat: anti-pattern family, all members and class notes

Consolidated at session end. Family = "the report names a mechanism it should
have used instead of the one it did." Class notes = adjacent shapes named this
seat. All filed as they were found; this entry makes them findable in one place.

### Family members (8)

1. `marker-filtered-as-full` — a test run with a marker filter reported as the full suite.
2. `diff-without-base-SHA` — a diff reported as meaningful without naming the base it was taken against.
3. `brief-built-around-an-assumed-trigger-without-a-named-caller` — a brief whose mechanism depends on a trigger firing, without reading the trigger's callers.
4. `self-estimated-as-measured` — a duration reported as measured, when it was estimated by the worker. (Named Gen 44 seat, 2026-10-16.)
5. `brief-internally-contradictory` — a brief's fence contradicts its own instruction. 3 instances:
   - Wave 9 read-first: "read-only, only the report" vs "work in a worktree"
   - wave10b spec: "MUST NOT TOUCH session_lifecycle.py" vs "update every import site"
   - wave10a interim spec: "do NOT touch server.py" vs "operator-only removal must work"
   Remedy: the fence wins only when it doesn't contradict the goal. When it does, the goal wins and the fence is wrong. Write the fence after reading what the goal requires.
6. `ticket-names-wrong-site` — a ticket names a code site it didn't verify. 2 instances in one wave (Fix 6: named SessionSidebar.jsx; real defect in ConfigPanel.jsx's permsDirty). Sibling to the family, distinct artifact class. Remedy: cite a symbol; worker verifies before implementing. Same discipline as premise-verified-before-RED, applied at the ticket.
7. `claimed-mechanism-not-used` — a tool or report names a mechanism it didn't use. Instance: worker's `commit` op claims selective commit; commits the whole staged set when the path filter fails on a worktree-absent path. Swept `agent/presenter/session_lifecycle.py` into 271b7120; rewritten as 0eefb8fa. Remedy: commits selectively, or reports the whole-set commit. No third option.
8. `described-as-ruled` — a doc section marks existing behavior as a ruling when it only has evidence to describe it. Instance: §6 of the container contract marked the fast-path behavior "deliberate; pinned by tests" — but "deliberate" rested on a *test*, not a stated intent. §9 (later) ruled the behavior wrong. §6 preserved, §9 governs. Remedy: a section that says "this is deliberate" is only a ruling if there's a named owner who stated the intent. Otherwise it's a description with a ruling tag.

### Class notes (adjacent shapes)

**`declared-but-not-enforced`** — an artifact tells the user or agent that a thing is enforced, when the enforcement doesn't exist. 3 instances this arc:
- `capabilities.json` undeclared fields — hardening intent, silently inert. Closed by declaring INERT in the manifest; panel-tag follow-up filed.
- `container:remove` grain — a token the store drops, the API 422s, the UI can't render. Closed by deleting the string.
- "Operator-only" persistent removal — a rule the operator couldn't exercise (403 on the panel path). Closed by World B.

Diagnostic: **if a test can only pass by bypassing the store, the grain isn't real.** Check both sides (message layer and enforcement layer) before choosing which to fix.

**`destructive-before-validate`** — an action whose side effects happen in the wrong order. 3 instances: resize (destroys before validating `mem_limit`), recreate-no-rollback, Q9 orphan window. Remedy: validate first, destroy only after validation passes. Never the reverse. Ships as its own family when the class note graduates — currently 3 instances, needs a 4th to graduate.

**`log-reads-as-backlog`** — a document's *shape* signals a *role* it doesn't serve. Instance: `operator_observations.md` was read as the core backlog because it reads like one (chronological, substantive, item-shaped). Eight pending core items lived only there. Remedy: badge at top of log — "CORE WORK HAS MOVED. This file is a LOG, not a backlog." Generalisation: when a "single home" is declared, check for competing documents whose form mimics the role.

**`design-decision-premise-expired`** — a design decision whose stated reason no longer holds. Instance: the `git_write` §C exclusion ("push deliberately not exposed") was written when the agent had no credential management. The Credential Resource provides it. The exclusion is amended, not deleted — the reason goes in the record, the amendment goes in the record. Remedy: amend the decision, name its expired premise, do not silently override.

### Reading rule for consuming audits

**Trust positive audit findings; verify negative ones.**
- *"The thing exists but doesn't do what its name says"* — trust these. The audit found the thing and read it.
- *"The thing doesn't exist"* — verify these. The audit may have searched wrong paths. Two false negatives this arc.
Not a family member — a reading rule. Same discipline as premise-verified-before-RED, applied to audit consumption.

### Read-beats-ruling this seat (Gen 38)

Named per the working-agreements rule. Every one corrected a ruling of mine before code was written.

1. The container-reap mechanism (I ruled H1 over-broad sweep; read showed sweep can't touch running containers; `_ensure_container` fast path was the candidate).
2. The named file (`agent/presenter/session_lifecycle.py`) — read showed it was live, not dead. Six read-beats-ruling moments this generation.
3. The S1 direction (`container_type` label drift "protects" on the verify path; I'd assumed it worsens).
4. The "third source of truth" claim (demoted to "second resolution of same vault-backed envelope").
5. The endpoint-divergence framing (I ruled "two endpoints disagree, unify them"; read showed endpoints correct, UI reads wrong endpoint with wrong params).
6. The `workspace_ceiling: {}` diagnostic (I read empty as bug; read showed empty means "present but never restrictive").

Count: 6. The pattern: when I rule from downstream reports, the read finds different truth at source. Named for the next seat.

## Class-shape correction — `destroys-before-validate` is wider (Gen 45, 2026-10-18)

The class was first named on 2026-10-17 as "an action whose side effects
happen in the wrong order — the destructive half runs before the
validating half." Two instances then: resize, recreate-no-rollback.

**Correction after today's field failure.** The class covers **three**
input dimensions, all of which must complete before the destroy begins:

1. **Format validation** — is the input syntactically well-formed?
   (`"banana"` is not a mem_limit; caught in #128.)
2. **Range validation** — is it within the domain of acceptable values?
   (`"1m"` parses as a valid size but is below Docker's 6 MB floor; this
   is what caused #130 — the field data loss.)
3. **Semantic validation** — does it compose correctly with other inputs?
   (e.g. cpu_quota × mem_limit combos that Docker would reject at create.)

Fixing only format (#128) left range open. Fixing range in #130 closes
the specific resize path, but the class remains: any destroy-then-recreate
action must validate the full input domain before the destroy.

**The remedy** is now precisely: **validate across all dimensions of
the input domain, then destroy.** Not "validate, then destroy" — that
phrasing let us believe #128 was complete when only one dimension was
covered.

**Filed:** 2026-10-18, Gen 45, correction of 2026-10-17 entry.

## Field verification — the three questions the sprint answered (Gen 45, 2026-10-18)

After the container sprint closed (PR #131, #132), three earlier
questions are now settled by field evidence:

1. **Silent recreate** — was the operator's own resize click. Confirmed
   by timestamp comparison: `proto-test-2` Docker id changed at
   `2026-10-17T21:23:34Z` (the exact second of a resize attempt), record
   `updated_at` matches to the millisecond, no `RECORD_REAP` or
   `CONTAINER_SWEEP` at that time. Not a reaper. Not a cleanup sweep.
   The resize route recreated the container; the panel didn't surface
   the recreate as a distinct action. Fixed as part of #131's intent
   re-observation (post-create intent reflects the *effective* value,
   not the requested one).

2. **mem badge missing on persistent rows** — root cause was my own
   wave-2 change. Badge read from `permissionsOf` (the six-category
   grant dict — no `mem_limit` field). Resource rows (`permissions=None`)
   fell through to the intent snapshot and kept working; persistent rows
   lost the badge entirely. Fixed in #132 by re-sourcing from intent via
   `memLimitOf`/`intentOf`/`badgeText`.

3. **`created_by` = "unknown"** — the field existed but was never
   populated. #132 chose a **Docker label** (`thoughtmachine.created_by`)
   over a Record field, on the reasoning that: (a) schema 5→6 + migration
   + three pinned assertions is a bigger change than the field is worth
   right now; (b) the label answers "who owns *this* container" (correct
   for the destroy audit); not "who originally created the record"
   (a provenance question across recreates). Trade-off ruled 2026-10-18;
   Record field filed as `feat/record-created-by-provenance`.

## Audit reading rule — confirmed (Gen 45, 2026-10-18)

The 2026-10-17 rule **"trust positive audit findings, verify negative
audit findings"** held twice more this session:

- The secure-exec audit (2026-10-17) claimed the two contract docs didn't
  exist — they do, in `knowledge/project/`. Audit searched wrong paths.
  Verify negatives.
- The audit found six real "declared-but-not-enforced" defects (build
  hash, TTL, `_audit(CONTAINER_CONFIG)`, resize-destroys-before-validate,
  two defaults, `free_use` fail-open) — all six were real. Trust positives.

The rule stands. Positive = evidence; negative = needs verification.


## 2026-10-19 (Gen 46) — #134 verification: PASS

Resize preserves envelope and created_by across recreate. Verified two-sided:
- Session `fs: write`: resize 1g → 256m worked, container recreated (hostname
  changed), memory.max = 268435456 exact, created_by preserved as
  `agent:session:<id>` not `operator`, workspace mount rw, network egress OK.
- Session `fs: read`: resize silently no-op'd — no memory change, no recreate,
  no error surfaced. **Real bug filed:** `bug/resize-silent-noop-without-fs-write`.

The fix works when permission is held; the silent failure under read-only is a
separate defect (the route swallows the vault-write refusal). Not a #134
regression — pre-existing.

Also found: `ContainerStatusTool` queried by name echoes the name as
`container_id` (can't detect recreate via status); `uptime_seconds` is
time-since-event not generation-age. Both filed.

## 2026-10-20 (Gen 46) — fourth gate removed: worker spawn snapshot

- **What it was.** Every worker carried a permission snapshot captured at the
  moment it was spawned. That snapshot acted as a **cap** on the worker's
  authority: `effective = min(spawn_snapshot, session ∩ ceiling)`.
- **Why it was invisible.** It was in no doctrine document, no UI, and not even
  in the `permission_store` docstring. Nothing in the system told you it existed;
  you found it by being surprised by a worker that could not do something its
  session could.
- **Why it was wrong beyond being hidden.** It was **asymmetric**: revoking a
  permission took effect immediately, but *granting* one required respawning the
  worker. So the same edit to the same session had two different latencies
  depending on direction, and neither was documented. It violated Inv.1 (one
  resolution path) and Inv.5 (the record is the authority).
- **Removed in #137**, commit `4e96c32c` — "Wave: worker obeys session grants".
  Worker permission resolution is now `session ∩ ceiling`, identical to a main
  session on the same session grant.
- **It was not vandalism.** When workers were introduced, permissions were not
  disk-authoritative. The spawn snapshot was the only mechanism available to
  give a worker a stable, attributable permission set. The disk-authoritative
  rewrite later made the snapshot obsolete — but nobody went back and removed
  it. It did not fail; it **outlived its reason**. That is the general failure
  mode to watch: mechanisms that are correct when written and wrong later,
  because their precondition quietly disappeared.
- **Standing rule.** Do not reintroduce it. Read this record before touching
  worker permission resolution. If a future change seems to need a spawn-time
  permission snapshot, the thing that actually needs fixing is elsewhere.



## 2026-10-21 — Gen 47: verification written by the author; and the three layers

### [pattern] The class: verification written by the author of the claim

Four instances from this generation. One shape: **the same seat that made the claim
also produced the evidence that the claim is true**, using the same input it used to
make the claim. The verification is not independent; it is the claim restated in a
different font.

1. **Ticket evidence authored by the ticket's own author.** The container-create
   admission ticket blames `container_create.py:351 create_hardened_container` for
   declining admission. There are **two** functions with that name. The one on the
   gate path is `infra/container_registry.py:231` — the wrapper — and the gate it
   owns is at `:303`; `infra/container_create.py:351` is the primitive, called with
   `admission=None, record=True`. The real hot-path call the ticket was reaching for
   is `container_registry.py:714`. The author read the function whose name matched
   the sentence they had already written.
2. **A deletion justified from the shell the deleter happened to be in.**
   `85035605` removed `.githooks/pre-commit` as "dead" because `core.hooksPath`
   read **unset**. It is unset in a bare host shell; the container path sets it.
   The evidence was gathered from the environment the claim was made in, not the
   environment the hook runs in.
3. **A status block asserting a HEAD by the seat whose branch was checked out.**
   The status file claimed a tip that was the checked-out feature branch, not the
   branch the work landed on — a true reading of `git rev-parse HEAD` in that
   working tree, and false as a statement about the project.
4. **Verification by proxy: staleness from mtime.** An mtime records when bytes
   changed. It does not record whether what the bytes say is still true. Four
   documents were ranked "fresh" or "stale" on timestamps this generation; the
   timestamps could not have supported that judgement about content.

**Counter-example, same generation.** `docs/KB_POLICY.md` got it right: the public/
private split was assessed by reading the **index** (`git ls-tree -r`) rather than
the ignore rules, and found ten tracked blobs that no ignore rule predicted.
Different input, same question ⇒ the answer held.

**Rule (for the next seat).** The claim and its verification must come from
different **inputs**, not merely from different sessions. A second session reading
the same file with the same assumptions re-produces the same error with more
confidence. If you cannot name the input you used that the author did not use, you
have not verified anything.

### [pattern] A coin flip with a name on it

From the Gen 46 handoff, kept verbatim because the phrasing is the finding:

> *"A status file that old is not documentation, it is a coin flip with a name on it."*

Three artifacts were that old when this seat arrived: `project/status.md` (asserting
a HEAD from a tree that had moved on), `personal/handoffs.md` (last entry
2026-09-29), `project/open_items_register.md` (2026-09-21, WIP, never closed). All
three were **plausible** — internally consistent, well-formed, dated.

The asymmetry matters: **a stale document is worse than an absent one.** Absent
makes you go and look. Stale makes you stop looking, and it looks like you did the
work. The cost of the stale file is paid by whoever trusts it, not by whoever left
it.

### [preference] The lifecycle compass

Operator, 2026-10-21:

> *"I think this is also part of this new way of viewing things, the 'who takes care
> of the lifecyle' lens we now look at the machine."*

Three questions, asked of every artifact — file, gate, log, permission, KB entry,
ticket:

1. **Who writes it?**
2. **Who owns it?** (who answers when it is wrong)
3. **Who deletes it?**

Any answer of "nobody" **is** the defect, whether or not the artifact currently
works. The `85035605` deletion and the ten tracked KB blobs are both answer-3
failures: one deleted an artifact nobody owned the justification for, the other
cannot be deleted because nobody owns the split. Neither shows up as a bug. Both
show up as cost, later, to someone else.

**Status:** belongs in `project/working_agreements.md` as doctrine. Not there yet.

### [pattern] Three layers, and what "enforced" costs

A rule only exists if you can point at it in **all three** layers. Each layer has
its own failure mode, and the failure is silent in the same way: the rule still
reads as present.

| Layer | What it is | What its absence looks like |
|---|---|---|
| **Code** | One SSOT on the path the work actually runs through | A gate that exists but cannot execute |
| **Prompt** | Sysprompt / doctrine — the rule stated where the agent reads it | A rule nobody can point to by name |
| **Verification** | A test that would go **red** if the rule were removed | A test that confirms the fix instead of attacking the rule |

Two opposite shapes were observed in this tree:

- **Code contradicts doctrine.** The worker spawn-snapshot cap made worker authority
  `min(spawn_snapshot, session ∩ ceiling)`. No doctrine document said so. Removed in
  `4e96c32c` (#137); resolution is now `session ∩ ceiling`, identical to a main
  session. The cap was correct when written and wrong later — its precondition
  disappeared without anyone noticing.
- **Doctrine with no code path.** The `admission` parameter is advertised on the
  hardened-create primitive, documented, and tested — and unreachable on every
  production call site (all four pass `admission=None`). A reader of the signature
  concludes the guarantee is by construction. It is not.

**Test for the next seat.** Name the rule; name `file:line` in each of the three
layers. The layer you cannot point to is the layer that fails first — and it fails
invisibly, because the other two still read as if the rule is held.

## 2026-10-23 — The narrative can claim enforcement the code doesn't have (Gen 48, fourth surface)

**The class-shape: the seat's summary is itself a place the bug class can hide.**

Gen 48 said "the security boundary held" for several turns before discovering that `PaginateTool` could reach `host_bash` from a default-permission session. The sentence collapsed four distinct boundaries into one claim:

| Boundary | Held? |
|---|---|
| Container boundary | Yes |
| Permission layer (disk-purity) | Yes |
| Envelope | Yes |
| **Tool-call dispatch** | **No** |

The sentence that said "the security boundary held" was the bug class at the narrative layer. One fact (can a default session reach host shell?), multiple authorities (the permission layer said no; PaginateTool said yes; the narrative said "held"), they disagreed, and the narrative said the wrong one won.

**The discipline:** name the boundary precisely. "The container boundary held" is true. "The permission layer is disk-pure" is true. "The envelope fails closed three ways" is true. "The security boundary held" is a claim that collapses four into one and is true or false depending on which one is examined. Precision in the narrative is not pedantry; it's the difference between the seat holding the discipline and the seat being the fourth surface the bug hides on.

**Instance:** 2026-10-23, Gen 48, PaginateTool. Named by Main before the seat named it. Corrected in `security_architecture.md` and `working_agreements.md`.

## 2026-10-23 — The vacuous guard: a verification that does not verify (Gen 48)

> "`REPO_ROOT = Path(__file__).resolve().parents[1]` → resolved to `.thoughtmachine/` → globbed `.thoughtmachine/tools/**/*.py` → 0 files → three of four tests passed for the wrong reason."

**A guard that reports "clean" because it looked at nothing is the exact failure the rule exists to prevent.** Same class as `verification-written-by-author`: a check whose green result carries no information.

The guard was written to enforce "no tool may invoke another tool", parked in `.thoughtmachine/working_docs/`, and derived its repo root as `parents[1]` — which in the parked location is `.thoughtmachine/`, not the repo. It scanned zero files and its rule tests passed on empty input.

**Fix:** `_find_repo_root()` walks up to the first directory containing both `tools/` and `tests/`, and raises naming the rule if none is found. `test_scan_is_not_vacuous` asserts files / modules / classes are all `> 0`, so a zero-scan can never pass silently again.

**The generalisation — apply to any guard written in this repo:**
1. A guard must assert on the *size of its own input*, not only on its findings.
2. A guard's repo-root discovery must fail loudly, never default to a plausible-looking wrong directory.
3. **The parked-guard activation procedure must include this lesson**: before un-parking a guard, run it once from the unparked location AND confirm its scan counts are non-zero.

**Instance:** 2026-10-23, Gen 48, `tool_no_wrapping_guard.py`. Caught during phase-2 burn-down; fixed in `fix/census-burn-down-no-tool-wrapping` (`d4bc1e35`).

**Status today:** the guard is still parked and unactivated — nothing in CI runs it. Its census is a point-in-time figure: 13 sites at park, 8 of those (letters (b) and (c)) burned down in `cf10c358` (#189), the residual being letter (a).

## Class-shape notes (as of Gen 49, 2026-10-25) — six added by housekeeping

*Added by the Gen 49 housekeeping pass from the brief's own nomenclature. These are definitions, not rulings: none of the six was findable in the KB by its name or by the obvious variants, and each is recorded here so the next reader does not have to re-derive it. Where an entry says "instance: none recorded", the shape is awaiting its first written instance — writing it is a separate task, not this one.*

**B — the five boundaries.** container / permission / envelope / tool-dispatch / narrative. One action can be wrong at any one of the five while being right at the other four, so "the agent was contained" is only a whole claim when all five are named; the fifth is the one that gets skipped, because it is the account given afterwards rather than a mechanism. **Open question, not a ruling:** the boundary material currently lives in `security_architecture.md` (three-layer framing at `:43`), and the five-boundary cut does not appear there under any name or variant. Whether the five refine that three or are a different cut of the same thing is unruled.

**C — class-below / class-above.** A fix applied at the wrong altitude. *Class-below* patches the instance that failed and leaves the class open; *class-above* patches the symptom that was seen and leaves the mechanism open. Both read as fixes at review time and neither closes a fact. Instance: none recorded in the KB — definition only, so the next one to spot it has a name.

**E — mechanism-complete, surface-incomplete (both directions).** A mechanism can be finished while its surface is missing (nothing calls it), and a surface can be finished while its mechanism is missing (a green check that looks at nothing). Both are one defect seen from opposite ends, and both leave one fact with two answers. Instance of the second direction: the no-tool-wrapping guard that scanned zero files and passed (`:2171`–`:2180`, above). Instance of the first: `tests/test_tool_no_wrapping.py` "does not exist and never has on this branch" while the rule it would enforce has (`working_agreements.md:549`). *(The pairing of those two entries is the seat's reading, not a ruling.)*

**F — prompt-asserted guard.** The artifact that enforces the rule is a document — a brief, a prompt, a review instruction — rather than a check. It is not necessarily a weak guard, but its whole mechanism is that someone reads and remembers, so it fails silently when readership changes. The honest form names the check that would go red, or says plainly that the enforcement is human. Instance: `working_agreements.md:549` — "Enforcement. Review time, by humans — not a test."

**K — the workspace-isolation boundary is `workspace_id`.** Isolation between workspaces is structural exactly where the store keys on `workspace_id`, and narrative everywhere else, however the code is arranged. This is live rather than hypothetical because the vault is shared across workspaces (`~/.thoughtmachine`). Instance: none recorded in the KB — definition only.

**R — names the shape; the read finds the mechanism.** A brief or ticket can name the *shape* of a defect without naming its mechanism, and the mechanism is only ever established by reading the code. Taking a named shape for a located mechanism is how a fix lands at the wrong altitude (see C). Nearest recorded instance: the Gen 48 paginate brief named the failing check ("category bypass"); the mechanism — authority laundering reaching host access — was found by reading, and was the true name (`working_agreements.md:555`). *(Mapping of that entry onto R is the seat's, unruled.)*


## 2026-10-25 — Gen 50 seat: the front chokepoint closes (design phase)

The client-claim red team, wave 2, found the thing it was built to find: an auth layer's absence, mapped across seven surfaces. The 5 CRITICAL are one missing abstraction — no route can learn who is calling. Seven tickets filed (F1–F12 plus SSRF, logging-config, provider apikey read). The class `verification-pins-wrong-contract` named with three live instances.

The auth-layer design pass answered D1–D4 in one return. The conclusion is small: the Web UI's security boundary is the network boundary, the one decision is what an unscoped connection means, and the design's deliverable is to make "no workspace claimed yet" an explicit transition state rather than an absent field. That is the shape of the design — not a token scheme, not middleware, one state transition made explicit.

The session's own corrections are recorded in `working_agreements.md`: silent edits to verbatim claims, a brief carrying a stale citation, five terminal-paste corruptions. Each was small. Together they are what the seat learned.

### hygiene/route-workspace-mutations-through-bind-authority
**Filed:** 2026-10-26, from D2 scope ruling (Main 40).
**Severity:** LOW — consistency, not security. Does not block D1.
Main 40 called these "the 12 already-guarded sites"; the actual count needs
re-verification at dispatch (D2's read found 14 mutation sites total; D2
routed 5, leaving 9 residual direct `_workspace_id` writes). Route the
residual writes through `_bind_workspace(workspace_id, mode)`. They call D3's
`_ownership_refusal_ids` guards or are idempotent-equal — safe *today*, but
every direct write is a fact owner. Consistency is the hygiene, not security.
Read D2's classification table (`brief-d2-binding-authority.md` §Corrections,
PR 209 body) as input.
### hygiene/site-2543-bootstrap-bypass
**Filed:** 2026-10-26, from D2 read.
**Severity:** LOW — narrow edge. Does not block D1.
`server.py:2543` — the fallback that fires only when both `_handshake_ws_id`
and `_expected_ws` are None (bare WS, probe failed). Direct assignment
`bridge._workspace_id = resolved`, no `_bind_workspace`. No caller controls
the state that reaches it; unauditable tomorrow.
Route through `_bind_workspace(resolved, "bootstrap")`. Behavior-preserving.

**Anchor re-verification — Gen 51 KB close, 2026-10-26 (post-merge read, not
part of the filed ticket text).** Both tickets above cite line numbers that
are now stale: `web_ui/backend/server.py` is 6198 lines in the merged tree,
and D2's own insertions moved everything below them down. Verified anchors:
**2516** `if _handshake_ws_id:` (guard) / **2517**
`bridge._bind_workspace(_handshake_ws_id, "bootstrap")` / **2521–2540** the
cold-load probe (`if _expected_ws is None:` → `session_store.load_session` →
`_probe_ws`) / **2547**
`_switch_refusal = bridge._bind_workspace(_expected_ws, "switch")` with
refusal branch **2548–2560** / **2582–2587** the bootstrap-bypass fallback
(`if not bridge.workspace_id:` →
`resolved = _resolve_workspace_id(_project_path)` → `if resolved:` at 2586 →
direct `bridge._workspace_id = resolved` at **2587**, no `_bind_workspace`).
Lines 2543 and 2546 are comment prose inside D2's block at 2542–2546, not code
— so `site-2543-bootstrap-bypass` names a comment; the site it describes is
2582–2587 and the assignment is 2587. The slug is kept as filed so existing
references (status.md, PR bodies) do not dangle; **this note is the authority
for dispatch.**

Residual direct `bridge._workspace_id = ...` writes in server.py alone,
post-merge: **1669, 2587, 3225, 3233, 3244, 3290, 3464** (7 sites). The count
in the ticket above (9 residual) was a bridge.py + server.py total taken
before the merge; re-count from the tree at dispatch. Class:
`working_agreements.md §sha-pinned-blocks-go-stale-on-correction`.

## 2026-12-12 — Gen 70 seat: a receipt kind with no producer

### hygiene/mutation-receipt-has-no-producer
**Filed:** 2026-12-12, from the manifest spec (`docs/architecture/kb-resource-manifest.md` §6, commit `d2d3a71b`).
**Severity:** LOW — nothing breaks today; one declared field cannot be filled.
**Blocks:** nothing now. Blocks the second receipt kind of the manifest spec when the first entries are written.

**Measured** (by reading the tree while writing that spec, not inferred): §6 names three receipt kinds for a manifest entry — `existence`, `mutation`, `negative`. `existence` has a home (a test that imports the thing and asserts it is there). `negative` has a home (the guard tests, including everything on `chore/kb-fail-closed-modes`). `mutation` has none: nothing in the tree records the fact "this accepted change arrived through the chokepoint and its effect is observable". There is no artifact to point a `mutation` receipt at, so the kind is declared and uninstantiable — the same failure the manifest exists to fix, reproduced inside the manifest.

**Why it matters.** `negative` receipts prove that the refusals we thought of do refuse. They cannot prove the chokepoint is the only way through, because a bypass nobody wrote a test for is exactly what a negative test cannot see. `mutation` evidence is the one receipt kind that could catch "the write happened and it did not go through the guard". Without it, "the chokepoint can refuse" (§5) is testable while "the chokepoint is the only path" stays a claim.

**What a receipt would need, minimally:** pre-state, post-state, and an identifier of the chokepoint that performed the transition — emitted by the code path itself, at runtime. Note what that implies: it is an observability artifact (journal line, trace, machine-written fixture), not prose. Naming a `docs/` file as its home would create the next unowned page that rots, which is the failure the housekeeping lane exists to stop.

**What NOT to build for this.** No docs folder, no KB file, no hand-written JSON skeleton "holding" mutation evidence. No schema before there is a producer. Keep `mutation` declared in the spec with zero instances; a spec that admits an uninstantiable field is more honest than one that silently drops it.

**Owner:** Main — the open question is a runtime decision (where the trace lands: journal, event log, or test artifact) and cannot be settled from the documentation lane. Agent 1 fills in the first entry once a producer exists.

**Citation discipline:** this ticket names spec sections, not code lines, because there is no code site yet. Whoever implements it must cite a SYMBOL, not a line (`working_agreements.md`, 2026-10-17).

## 2026-12-12 — Gen 70 seat: friendly fire, filed but not scheduled

### testing/friendly-fire-red-team-before-v3
**Filed:** 2026-12-12, from the operator's V3 dispatch (red-team phase required before release).
**Severity:** not a defect — a missing verification phase. Nothing is broken by its absence; something is unverified by it.
**Owner of the phase:** operator schedules it. Surfaces split: Main (containment, AST scanners), Agent 2 (permission/ask UI surfaces), Agent 1 (turning outcomes into manifest receipts and tickets).

**Scope — four surfaces, each pinned to the thing that must refuse.** (1) Path resolution: `thoughtmachine/security.py::validate_path`, probed with symlinks, `..`, absolute paths, null bytes, vault targets, deny-list members, and the Windows cross-drive branch (`relpath` raising `ValueError`). (2) The AST/permission scanners: write code the scanner should flag, then write code that does the same thing and is not flagged; the second half is the actual test. (3) Permission and `ask` gates: mode confusion, unknown resource keys, and whether `ask` behaves identically for a worker and for Main — the operator has ruled that workers inherit the Session Grant and that footprints must be deleted, so the gate that remains is the one to probe. Do NOT re-file the known unknown-ceiling fail-open in `security_gate.py::_min_permission` area; it is already Main's task. (4) Containment: container exec and the host-port kill switch, whose switch must be honoured at the moment of use rather than read once.

**Rules of engagement.** Probes run inside the workspace or a scratch container only. Never against the vault, never against the operator's machine outside the workspace. Every probe is read-only or fully reverted; a probe that leaves state behind is a bug in the probe. Timeboxed in one sitting, because a red team that runs for a week becomes a project nobody can close.

**Evidence requirement — what makes a result a result.** Each probe records: the exact command, the expected outcome, the observed outcome, the chokepoint symbol it tests, and a verdict of REFUSED / FOLLOWED / UNDEFENDED. A finding without a reproduced command is a rumour and does not get filed. This is deliberately the negative-receipt shape, so the phase produces exactly the receipt kind the manifest can already consume.

**What the phase must produce.** Probes that pass become guard tests (negative receipts). Probes that fail become tickets in this registry, each citing a symbol. Each probe names the manifest entry it tests, so the manifest's `residual` fields stop being prose and start being audited. If the phase produces a document and no tests, it failed, whatever it concludes.

**What is out of scope by construction.** The time-shifted attack: an agent writes a script and asks a human to run it. No structural defence inside the workspace can catch that, and a green red-team run must not be read as covering it. The only defences are human review of what gets pasted into a shell and the trust boundary around Host Bash. Name it in the phase report so the green light is not over-read.

**What NOT to build.** No `docs/red-team/` tree, no plan document, no scorecard. This ticket is the plan; probes become tests, findings become tickets. A standing red-team document is the next unowned page that rots.

**First probe to run:** the manifest appendix §13 F1 — build a symlink inside the workspace to `/etc/passwd` and to a vault file and confirm both are refused. That single probe either validates the first manifest entry or falsifies it, and it costs one test.
- [Agent lane notes](../personal/agent_lane_notes.md) - measured agent-lane findings that did not fit in lessons_learned.md (at its byte ceiling).
