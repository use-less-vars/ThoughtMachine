## 2026-10-17 — Gen 45 seat, operator intent (token-restriction surface)

### [intent] Critical token warning must re-appear on EVERY tool-call attempt while critical
Operator, 2026-10-17 (relayed via Main Gen 38): *"we need the critical token warning to appear with
 each attempt to call a tool when in critical token state. Otherwise the agent tends to forget how he
 can get out of the tool restrictions (that is: by summarizing). The message should turn up every
 time, not just once."*
Today the notice is **edge-triggered and latched** — a single CRITICAL crossing, then silence; the
state that *justifies* the notice stays on while the notice stops being delivered (mechanism in
`project/core.md` §C3). Main's ruling: this is the **surface half of D2** and ships **with D2's fix**,
not as its own strand. Recorded as the operator's chosen verdict in `project/core.md` §C3 and
cross-referenced from §0.1 **D2**. **No new ticket number** — it belongs to **C3**.
**Adopted 2026-10-17 (Main Gen 38).** C3 at **full strength** (100% duty cycle while CRITICAL)
confirmed. The **refusal payload** (`ToolExecutor._create_tool_rejection_message`) is ruled the
**primary** carrier — shape 3 in §C3 — on the reasoning that it is not an extra emission but the
emission the agent already provoked. Shape 1 + shape 3 ship **together**, in the same wave as the
surface half of **D2**. The Gen 45 session's own critical-threshold hit is banked in §C3 as the live
reproduction C3 was missing. Open gaps accepted, not urgent: **C8** has no description anywhere
(re-derive from the truncation path before briefing) and **C6**'s dispatch choke point is unpinned
(hard rule: timing is descriptive only, never parsed back into control flow).

## 2026-10-08 — Gen 36 seat, operator additions (UX, vault, pipeline, GC, host_bash logging)

### [finding] Frontend messages to main panel persist and share color with core messages
Two distinct issues in one surface:
  - Frontend-emitted messages (e.g. the "pausing" message when user presses
    pause) persist in the transcript until F5. They need a dismissal
    mechanism — either auto-clear on state resolution, or don't inject
    into the transcript at all.
  - Frontend-emitted messages use the reserved red-ish color, which
    should be core-system-messages only. Non-core emitters need distinct
    colors so the user can tell at a glance: this is not the core.
Extends the 2026-10-02 "display color conventions" observation.
Needs: a read to see which emitters write to the main panel and how they
currently persist/clear. Then a decision: dismiss mechanism + color scheme.

### [finding] Vault integrity check shows ~11 issues; mechanism is incomplete
The vault integrity tool exists for the user to see if the vault is
"old" or has drifted. Currently shows ~11 problems that the operator
believes are not real. Historical approach (delete and rebuild the vault)
is no longer feasible. Need a mechanism that knows:
  (a) what vault files SHOULD look like,
  (b) what they ACTUALLY look like,
  (c) what to do about a mismatch (repair, ignore, warn).
Must be future-proof — new schema versions must produce clean reads, not
false positives. Related: "Vault integrity check still shows errors.
Root cause unknown" (from Bugs / suspected, 2026-10-01). Not urgent,
but the machine's vault is becoming load-bearing; opaque integrity is a
state-layer violation.

### [finding] Core stops but response doesn't come through — pipeline loss
Agent halts at what should be end-of-turn; the response is logged as a
"final message" in core logs but never renders in the GUI. User asks
"please repeat your answer" — works. So the loss is in the delivery
pipeline, not the core. Related: earlier-named "final message sometimes
not shown in GUI" and bug/main-panel-drops-empty-content-assistant-message.
Operator suggestion: tackle one-by-one. Needs a read to trace where the
message is lost (bridge? bridge normalization? WS? frontend store?).
Not urgent; user-facing confusion.

### [finding] Systematic pollution check — who writes what where, and who cleans up
Discovered by luck: an infinitely long list of dead containers found
during an unrelated host docker command. The system polluted itself and
nobody noticed. Container cleanup has had an effort, but the broader
question is unanswered: every subsystem that writes to disk (vault,
containers, records, logs, event streams, caches, ephemeral artifacts)
needs a named reaper and a named owner. Systematic sweep needed:
  - Enumerate writers.
  - For each, name the reaper.
  - For each, name the trigger condition (age, TTL, event, orphan).
  - Report gaps.
Related: existing hygiene items (dangling-image-accumulation,
storage-reaper-gaps, resource-record-reaper). This is the meta-ask:
a single audit that names every reaper and every gap.

### [finding] host_bash needs logging
host_bash is a "dangerous command" by definition. It should produce an
audit trail — who called it, when, with what command, on whose session.
Check whether logging exists today; if partial, name what's missing.
Extends the security-layer "cameras" principle to the highest-risk tool.

## 2026-10-08 — Main Gen 36: R2 scope ruling (container ceiling)
### [ruling] Workspace container ceiling scopes persistent containers only
Resource containers are NOT in scope. Ephemeral containers are NOT in scope.
Rationale:
- Operator intent (container flow, 2026-10-01): "Persistent = 'office
  machines,' not scratch. Container cap 2-6 per workspace: avoid UI
  overwhelm AND discourage lazy container creation." Both purposes attach
  to persistent only.
- Three classes have different creation authorities: persistent = user,
  capped; resource = workspace import, bounded by resource type; ephemeral
  = session, churning, not a durable thing to cap against.
- User sense: "6 containers in my workspace" means 6 office machines, not
  "6 machines including the git room and dead scratch."
- The label-based count was expedient, not designed. Intent and mechanism
  diverged on scope. This ruling restores intent.
Consequences:
- R2 (container-ceiling divergence) is NOT security-adjacent. The
  permission ceiling is untouched; container-quota overruns are a
  resource-discipline concern, not a gate bypass.
- Fix shape: enforcement counts persistent-labelled containers only. The
  ignoring sites read config.json. ResourceContainerManager is out of cap
  scope; its bound is resource-import count. Ephemeral reaping is its own
  problem.
- Folds into `bug/container-quota-two-counters-one-fact` strand — same
  correctness argument, "correct scope of what counts toward what."
- Separately: this is the answer to Gen 35's container-counter pain.
  Permission testing filled the quota because ephemeral containers were
  counting. They shouldn't have been.

## 2026-10-08 — Gen 36 seat, operator side notes (out-of-context, other TM user + UX)

### [finding] Agent loop has two stop conditions, formatted differently
The agent loop stops either on a `respond` tool call OR on an assistant
message with no tool call. Both terminate the turn but produce differently
formatted outputs. Decision needed: unify to one mechanism for stopping
the loop, so the end-of-turn output has one shape. Not urgent, but the
inconsistency will keep surfacing in the GUI.

### [finding] Final message sometimes not rendered in GUI
The agent's final message is sometimes not shown in the UI; the user has
to re-query to see the last output. This is a delivery-pipeline bug, not
a display-cosmetic. Confusing for the user. Solve in a timely manner.
Related: `bug/main-panel-drops-empty-content-assistant-message` may be
adjacent — check whether same surface.

### [finding] UI performance — tab switching slow, CPU pegged
Tab switching is slow. Operator observes the CPU being overly used;
source unknown. Not profiled. Related to existing named item
"session tab switching slow (cause unknown)" from 2026-08-25 handoff.
Needs the performance investigation (Phase C, Kind A, thread 1 — "Slowness").
Operator says: soon, not urgent.

### [finding] Two distinct scroll behaviors in main vs worker panel
- Main agent panel: when scrolled up and a new message arrives, the view
  is pulled back to bottom. Annoying — interrupts reading.
- Worker panel: screen does not auto-scroll on new content; view sticks
  at a random point; user scrolls manually.
Different problems in different panels; different fixes. UX, not urgent,
but user-facing and confusing.

### [preference] Plan adherence confirmed
Operator: "Lets stick with the plan, but not forget about stuff."
None of the above is ultra urgent — recorded so it is covered soon, not
jumped. Queue order stands: Edge 5 → Pass 2 → container lifecycle design
pass. Side notes above queue as they surface for scheduling.

## 2026-10-04 — Gen 35 seat entry, operator Q&A

### [intent] Core LLM injections — `design/core-injection-and-message-truthfulness`
Permissions used to be part of core agent config; when core config changed, a core mechanic injected a change-summary into the LLM context at the next pause, keeping the LLM aware of its environment. Permissions are now a separate layer, so that injection path does not fire for permission changes — the LLM does not learn its permissions changed. Need a general external-injection mechanism: bounded token count, fired only at points where needed, rejected when too big, must go onto `user_history` (the core's backbone). Same realm as the sysprompt-addendum; handle with care before building, not after.

### [finding] Core messages must be truthful to where they enter `user_history` — `bug/core-messages-not-truthful-to-user-history`
Observed: "API failed" messages (red-ish, GUI) accumulated, duplicated, disappeared on F5, switched position. Interpretation: composed outside the core and rendered without deterministic queueing into `user_history`. Target principle: *what the user sees in the red-ish color on the GUI is what the LLM sees, at the point where it shows up.* Three requirements: (1) truthful queue point, (2) allow external injections, (3) allow live sysprompt updating (analyze diligently before building the addendum).

### [intent] Sysprompt addendum
Purpose: agent writes down what does not fully work + workarounds, permanently. Example: "remember to name the worker you want to query" — avoids a wasted correction turn. Or user-driven: "remind the agent not to use host bash when not absolutely necessary." This is live sysprompt updating; analyze before building.

### [preference] "Forgives operator error" — reframed
Not a Stage 1/2/3 gate. About non-technical users. Defensive sysprompts / beginner modes that warn when private data is bound for a public LLM API, warn about readable keys/passwords/secrets, explain when host bash is requested and remind user to switch it off after, help set permissions correctly, explain security implications on request.
Catastrophe taxonomy, ordered:
  - catastrophe: attack host
  - very bad: destroy user data
  - annoying: destroy rebuildable/recoverable files
  - benign: extra turn due to tool misuse
Timing: sysprompts and modes are last, near V3. Also remove user-blockage on sysprompt/tool editing in pre-set modes (engineer, agent) — modes must become flexible and extendable. Named: `design/beginner-mode-and-guidance`.

### [intent] Modes roadmap — `design/modes-and-worker-tool-split`
Modes to exist: welcome/setup (help user configure workspace), async multiagent, sync multiagent, normal agent (no workers), more TBD.
Problem today: async main agent polls for worker completion, filling its own context — the exact thing multiagent exists to avoid. Worker tools for async (`sleep`, `join`, TBD) not built. Current `worker` tool does sync and async; split into `worker_sync` / `worker_async` with per-mode sysprompts. Not urgent but should work before V3.

### [preference] Queue handling
"I am not in a hurry. Keep working one by one." No imposed urgency.

### [intent] Miscellaneous bucket
Cross-partition workspace creation (workspaces only on C: today) — not urgent, "someday, don't forget." Also: no delete-workspace button, workspace-level container metrics, worker config panel gap. Queue opportunistically.

## Persist-verbatim recheck — escalation threshold (2026-10-03, Main Gen 34)
- `[recheck]` Brief verbatim loss — 5 instances in one session. Watch. If it
  crosses 7, it's a brief-format design question, not just practice. The
  architecture question at that point: does the brief format itself need a
  pinning primitive?

## Edge 4 complete (2026-10-03, Main Gen 34)
- `[ruling]` Edge 4 landed. PR #59, 4 commits. Container record's state field
  is now a resolver (live cross-check with freshness marker), heal reads
  intent_snapshot (not current policy), updated_at mutation-only under test.
  Semantic ruling: creating + absent-within-expiry stays fresh=True; the
  original ruling's expiry qualifier was load-bearing and restored by the
  agent.
- `[ticket]` bug/container-record-periodic-lifecycle-sweep filed. Boot scan
  catches stuck-at-boot; periodic scan gap is real, not urgent.

## Edge 4 residual — no lifecycle sweep (2026-10-03, Infra Gen 31)
- `[finding]` B2 deferred from the Edge 4 migration: no sweep enumerates
  container-bearing records while holding a Docker client. The boot-time drift
  scan runs once at lifespan startup; there is no periodic lifecycle check.
  Stuck-creating records created AFTER boot will not be flagged until the next
  process restart.
- `[ruling]` Ticket `bug/container-record-periodic-lifecycle-sweep` filed,
  read-first, queued behind Edge 4 + the two queued reads. Not urgent (boot
  scan catches the common case), but the gap is real.

## bug/knowledgebase-tool-update-duplicates-section (2026-10-03, Main Gen 34)
- `[finding]` `KnowledgeBaseTool` `mode=update` **inserts/duplicates** the targeted section body instead of replacing it (observed during the Edge-4 pass; the damaged region was repaired and verified by hash). Do not use `mode=update` on a live section until fixed.
- `[ruling]` Ticket filed; read-first; queued behind Edge 4.
- `[source]` Folded from Main Gen 34's brief as relayed through this session's handoff; wording is condensed, not verbatim-verified — see the next entry.
- `[finding]` 2026-10-08: sibling defect of the mode=update bug — `KnowledgeBaseTool` `mode=append` WITHOUT `append_section` fabricates a spurious top-level heading (`## <date> — <first ~60 chars of the text>`) and lands the body as a NEW end-of-file section instead of the intended section. Observed 3 instances this session (status.md Pass-2 evidence bullet; operator_observations.md CI addendum; b3-ticket stub) plus 4 legacy stubs in `working_agreements.md`. Workaround: use `append_section`, or `mode=update`, to target a section.

## Verbatim-loss recheck (2026-10-03, Main Gen 34)
- `[recheck]` Brief verbatim content was lost to the context roll ~4 instances this session. Practice: pin must-survive content via keep-last, or write-to-file-and-read-back before the summary lands. The fix is **practice, not code**.
- `[principle]` The operator's sysprompt-upgrade intent covers the mechanism at a higher level; this is the low-level complement, not a duplicate.

## Edge 4 read finding — latent divergence (2026-10-03, Main Gen 34)
- `[finding]` Container record's `state` field is WRITE-ONLY today: no consumer
  makes a decision on it (verified this session; only display read at
  web_ui/backend/server.py). Not a divergence-family instance (two holders, no
  reconciler) — a LATENT one: one holder, no reader, meaning unanchored. The
  divergence activates on the first real reader. Different sub-shape, same
  class. Evidence for `design/layers-and-truth-ownership`.

[attribution] The two blocks below are Infra Gen 31 fold-ins from Main Gen 34's
ruling. Main's verbatim block text was lost when this session's context was
summarised before the fold-in landed, so the wording is reconstructed from this
session's independently verified evidence plus the ruling's own summary.
Overwrite if the wording differs from Main's.

## CI — web_ui/backend/tests sits outside testpaths (2026-10-03, Infra Gen 31; Main Gen 34 ruling)
- `[finding]` `pyproject.toml` pins `testpaths=["tests"]`, so `web_ui/backend/tests/`
  (11 files) is NEVER collected by the default suite — a green run says nothing
  about the directory that holds router/permission tests. Measured on
  `fix/edge4-record-vs-live-state`: configured suite = 4037 passed / 62 skipped /
  0 failed, while `web_ui/backend/tests/` = 19 failed / 106 passed.
- `[finding]` All 19 failures are PRE-EXISTING, proven by running that directory
  against the branch base `5e90c71` in a throwaway worktree: identical 19 node
  ids, identical 19 failed / 106 passed. Separately, `web_ui/backend/tests/test_ws_mock_provider.py`
  is a 0-BYTE file. A branch `fix/pre-existing-test-failures` already exists for
  the failures themselves.
- `[ruling]` Ticket `ci/web-ui-backend-tests-outside-testpaths` filed. Not fixed
  on Edge 4 (Edge 4 = record-vs-live-state; this = CI coverage).
- `[principle]` A green run only speaks for the paths it collected. "Suite is
  green" must name its `testpaths`, or it is a claim about a subset reported as a
  claim about the whole.
- `[addendum]` 2026-10-08 (Edge 3 Stage 1 close-out re-check, Main Gen 35): the
  pre-existing red set in this directory includes
  `web_ui/backend/tests/test_permission_routes.py` (9 reds). Appended here so the
  ticket `ci/web-ui-backend-tests-outside-testpaths` NAMES the file; the addendum
  does not re-scope the ticket (Edge 3 does not fix CI coverage). The earlier
  text here named only `test_ws_mock_provider.py` (0-byte) and the directory
  totals (19 failed / 106 passed).

## Installer distro assumption — addendum (2026-10-03, Main Gen 34)
- `[ruling]` Ticket `bug/installer-linux-distro-agnostic-tool-check` — filed,
  read-first, queued behind Edge 4 (restates the ruling recorded above; no change).
- `[ruling]` Ticket `ci/linux-distro-matrix-fedora` — filed, queued: exercise a
  non-Debian path in CI instead of only reasoning about it.

## Brief-template rule — no line numbers (2026-10-03, Main Gen 34)
- `[ruling]` Report citations must be symbol + file. Do NOT emit line numbers —
  they rot and mislead. If you cannot name the symbol, say so rather than cite
  a number. Line numbers are allowed inside a worker's own scratch work; not in
  reports or briefs. Enforce in brief templates.

## Installer distro assumption (2026-10-03, operator + Main)
- `[finding]` Linux install script assumes Debian-derived distro: hardcodes
  `apt-get` for package install and gates tool presence on Debian package
  names. On Arch, `util-linux` is base system (`sg` present), packages install
  via `pacman` — script fails at tool check even though tools exist. Third
  recent instance of a Debian-shaped assumption tripping a non-Debian path
  (Windows CI earlier, Arch now).
- `[intent]` Make distro detection a first-class step. Check capability
  (`command -v sg`), not package name. Detect package manager
  (`apt-get`/`pacman`/`dnf`), do not assume.
- `[ruling]` Ticket `bug/installer-linux-distro-agnostic-tool-check` filed,
  read-first. Queue behind Edge 4. Not urgent.

## Design pass 2 evidence — duplicate normalizer (2026-10-03, Main Gen 34)
- `[finding]` `web_ui/backend/bridge.py::_normalize_for_frontend` and `web_ui/backend/session_manager.py::_normalize_for_frontend` hold BYTE-IDENTICAL gate logic (same `if assistant_msg.get("content"):` drop condition, same sibling drop). One fact, two holders, no reconciler — divergence-family instance. Bug fixed in bridge.py first; session_manager mirror required a separate fold-in because the initial brief scoped one file. Evidence for `design/layers-and-truth-ownership`.

## Merge-gate KB correction — mergeStateStatus (2026-10-03, Main Gen 34)
- `[correction]` Observed 2026-10-03 (PR #57): `gh pr view --json mergeStateStatus` returned BLOCKED with all 13 required checks green; `gh pr merge` succeeded anyway. Cause not isolated. Two candidates: (a) state changed between view and merge, or (b) `gh pr merge` does not gate on `mergeStateStatus` as previously documented. Do not rely on `mergeStateStatus` alone as a pre-merge check until this is isolated. Required-checks green + a manual look at the merge button state remains the operative check.
- **CAUTION:** This is about how the CLI reports merge eligibility, NOT about Edge 8. Edge 8 was about required checks being configured. Edge 8 stands; the ruleset + required checks held (13 rows ran, 13 succeeded). Do NOT conflate. Do NOT reopen Edge 8.

## Banner-hygiene + worker-tool-call-started (2026-10-02, Infra Gen 31)
- `[ruling]` Ruling 1: server.py:1991-1994 stale banner comment folded into
  fix/banner-docstrings. Comment-only, branch now 4 files (3 test files + one
  backend comment).
- `[ruling]` Ruling 2: toolcalls_streaming_backend_contract.md flipped to
  reflect the built tool_call_start event. Scope: flip stale assertions only,
  no new prose. Folded into feat/worker-tool-call-started.
- `[finding]` Read B follow-up: dominant empty-content case is (b) tool-only
  turns - assistant messages with empty content but populated tool_calls,
  dropped at bridge.py::_normalize_for_frontend, condition
  `if assistant_msg.get("content"):`. Design question pending Main: should the
  main panel render a tool-only turn as a tool-call block, or deliberately
  not render?

## Network grain ticket + design pass 2 evidence (2026-10-02, Main Gen 34)
- `[finding]` Read C resolved: `network:write` and `network:outbound` are NOT synonyms and NOT different grains. They are two ordinal levels of the SAME session-level network grain. `security/resource_catalog.py::GRANT_LEVEL_RANKS` write=3, outbound=3.5; `WORKSPACE_CEILING_LEVELS_RANKS` write=3.0, outbound=4.0. Both resolve to Docker `network_mode="bridge"`. Requirement string `network:outbound` used by git_write_tool clone and mcp_manager HTTP/SSE; absent from every YAML/JSON/MD schema.
- `[ruling]` Ticket `bug/network-grain-outbound-vs-write` filed, marked "blocked on design pass 2". Not fixed now. The read named the shape; the shape resolves by design decision, not by a fix brief.
- `[evidence]` For `design/layers-and-truth-ownership`: "The fact 'what does network:write mean' is held in four places — GRANT_LEVEL_RANKS (3), WORKSPACE_CEILING_LEVELS_RANKS (3.0), the Docker mapping (both → bridge), and the requirement-string surface (absent from every schema). Four holders, no reconciler."

## Ticket rename — bug/main-panel-swallows-assistant-only-without-thinking-block (2026-10-02)
- `[correction]` Ticket premise refuted by read. No thinking-block guard exists anywhere in the render path. The actual drop site is `web_ui/backend/bridge.py::_normalize_for_frontend`, condition `if isinstance(content, str) and content.strip() == "": continue` — empty content, thinking block or not. Ticket RENAMED to `bug/main-panel-drops-empty-content-assistant-message`. Old name preserved here for lookup. Fix PR will name the actual surface.

## Display color conventions (2026-10-02, operator)
- `[preference]` Whoever writes to the display needs their own color. Core system messages use the reddish color — that's correct and stays. Non-core emitters must use a different color so they don't read as core messages. Earned: the "Session <uuid> loaded. Click Run to continue." banner rendered in the system-notification color, misleading the operator into reading a UI confirmation as a core internal message.
- `[intent]` Original intent of the "session loaded" banner was to signal a cold load (session loaded from disk, took a little longer) vs a cached session. Intent is now retired — banner removed entirely rather than re-homed to status chrome.

## Context/summary mechanism — sysprompt upgrade (2026-10-02, operator)
- `[intent]` The context/summary mechanism belongs in the final sysprompt upgrade before V3 release. Mechanism: agents run forever; context rolls via summarization; previous context replaced by summary + fresh context; keep-last-n-turns rescues verbatim; worst case paste-again. No micromanagement — works ~99%; failures are usually misunderstanding the mechanism, not the mechanism failing. Do not forget this in the sysprompt upgrade pass.

## DockerCodeRunner pool fix — landed (2026-10-02, Main Gen 34)
- `[finding]` DockerCodeRunner reused pooled exec containers by name alone. Docker fixes network mode at container-creation time; a container created under `--network none` keeps that mode forever. A permission change silently reused a stale container. Root: the container name (= pool key = durable label/record key; same string) did not include the capability envelope.
- `[ruling]` Fix landed PR #53, commit `5208d3c` on dev: container name keyed by lifecycle class + envelope. `agent-exec-persistent-{ws_hash}-{env_hash[:8]}` / `agent-exec-ephemeral-{ws_hash}-{session_tag}-{env_hash[:8]}`. `env_hash = sha256(f"{network_mode}:{workspace_mode}").hexdigest()[:8]`. All three name-computation sites route through `build_container_name`. Evidence for design pass 2 (`layers-and-truth-ownership`) — the class reproducing on itself: intent vs state, no reconciler.
- `[finding]` Sibling sites remain unfixed by design: `docker_executor.py` `_build_image` (~L1006), `_remove_container_by_workspace` (~L1121), `get_container_status` (~L1240). Ticket `bug/docker-executor-name-sites-remain`. Queued, not scheduled.
- `[finding]` Legacy-named containers (`agent-exec-{hash}` with no envelope segment) will never be re-found by the new lookup (miss → create fresh). Ticket `hygiene/legacy-agent-exec-container-gc` — name-agnostic sweep, delete if no session holds them. Queue behind current work.
- `[finding]` Three name-computation sites in `docker_executor.py` were found during the adjudication read; grep-before-naming rule worked. Not a defect — the discovery.

## Tickets filed (2026-10-02, Main Gen 34)
- `bug/docker-executor-name-sites-remain` — three sibling `agent-exec-*` name-computation sites unfixed by design (`docker_executor.py` ~L1006 `_build_image`, ~L1121 `_remove_container_by_workspace`, ~L1240 `get_container_status`). Different reuse-or-lookup arguments; not folded into PR #53 to keep one PR = one correctness argument. Queued, not scheduled.
- `hygiene/legacy-agent-exec-container-gc` — name-agnostic sweep for old `agent-exec-{hash}` containers with no envelope segment, not held by any session. Queue behind current work. Not folded into Edge 4 (Edge 4 = structural; this = cleanup).

## Container/session permission model — final (2026-10-01, Main Gen 34)
- `[ruling]` Rule: session may use a container iff container.capability ⊆ session.grant. One comparison, at selection time. No state machine.
- `[ruling]` No per-session container ownership. No session-scoped persistent containers.
- `[ruling]` Drift: if grant tightens mid-job, job continues; new calls in out-of-bounds container denied; Live View tags it; user decides (wait / kill / re-grant).
- `[ruling]` Live View marks out-of-bounds containers with reason ("needs network:write; session has network:none"). Per-row tag only when out of bounds — not a warning on every shared container.
- `[ruling]` No call-time internet gate exists today. Container network config IS the enforcement. Comm gate (future) is per-host/per-protocol/credential egress, not a second on/off layer.
- `[correction]` Earlier ruling said "gate checks session permission at call time." That is the destination, not today's state. Today's check is at container selection.
- `[correction]` Second ruling of the same form: "session may use a container iff container.capability ⊆ session.grant" (this block, above) is ALSO a destination, not current state. Verified read 2026-10-02: the gate is session grant × workspace capability; no container object is ever passed in (agent/core/tool_executor.py::ToolExecutor.execute_tool_calls → _execute_single_tool invokes security/security_gate.py::get_effective_permissions / get_workspace_capabilities / check_required_categories per tool call). Container capability enters only downstream in-tool. Same shape as the first correction above: intent vs state, no reconciler.
- `[preference]` Do NOT build a full session×container permission matrix. Common case is matching grants; matrix serves a rare case and costs real complexity.
- `[read]` Does the tool-executor gate consult container capability, or only session grant? One brief. If only session grant, small change at tool-executor boundary.

## Container flow (2026-10-01, operator)
- `[ruling]` Persistent container flow: session looks for container whose capability envelope contains its grants; uses it. If none, creates one at session's grant level (not higher). If cap full, surfaces to user — user decides.
- `[preference]` No session-to-session guarding. Everyone in a workspace is friends. Sticky notes on containers are the social mechanism.
- `[recheck]` Does the container record have a note/annotation field for "don't kill — long job running"? Confirm; add if missing.
- `[preference]` Persistent = "office machines," not scratch. Container cap 2–6 per workspace: avoid UI overwhelm AND discourage lazy container creation.

## Bugs (2026-10-01, operator)
- `[finding]` Worker panel doesn't show tool calls while pending; shows only after result. Main panel shows correctly. Ticket: `bug/worker-panel-tool-call-not-shown-while-pending`.
- `[finding]` Main panel swallows assistant-only messages without a thinking block; suspected cause of missing final messages. Ticket: `bug/main-panel-swallows-assistant-only-without-thinking-block`. Read-first: check render condition.

## Phase 3 / future vision (2026-10-01, operator)
- `[intent]` Model: global = catalog; workspace = imported set; session/worker = what this employee/intern can use, bound by permissions + ceiling. Same shape for session and worker config.
- `[intent]` Worker config gap: no UI for a worker's tools, provider, sysprompt, core config. Strand: `ui/worker-config-panel`. Rule: only workspace-imported items appear in a worker's picker.
- `[intent]` Phase 3 shape: full resource configurability — landing page to set up resource → import to workspace → use in session/worker.
- `[intent]` Query runtime statistics — turns, wall-clock, tokens per turn. Design pass: `design/query-statistics-and-observability`.
- `[intent]` `respond` tool carries a timestamp. Strand: `feat/respond-tool-timestamp`.
- `[intent]` Per-workspace default container settings. Strand: `backend/workspace-container-defaults` (already named/held).
- `[intent]` Workspace page must become a real page, not a blocking panel. Full container control: resize, restart, stop, remove, edit Dockerfile/size/CPU quota/tmpfs.

## Session construction and modes (2026-10-01, operator)
- `[ruling]` Session = mode (sysprompt + tools) + defaults (core params + provider) + user-set permissions + workspace-imported resources/workers, bound by workspace ceiling.
- `[ruling]` Mode is a template; session owns its own sysprompt/tool copy after edits.
- `[ruling]` "Save as default" stores: temperature, max_turns, truncation_limit, token_max, provider. NOT permissions.
- `[ruling]` Tools unavailable in workspace are masked from session's effective set.
- `[intent]` Rename: engineer/agent → sync-multiagent / single. Async multiagent is future.

## Live View tab (2026-10-01, operator + Main)
- `[ruling]` Live View shows: workspace path, session mode, running workers, current permissions, active containers (persistent tagged `shared`, ephemeral while alive, resource). No birth certificate log — that's the workspace page.
- `[ruling]` Show all workspace containers, tag `shared`. Do NOT track per-session container usage.
- `[preference]` Office/employee/intern model confirmed: workspace/office, session/employee, worker/intern, persistent container/machine, resource/gated room.
- `[preference]` Shared banner stays.

## Q-1 / Q-2 rulings (2026-10-01, Main Gen 34)
- `[ruling]` Q-1: shared containers do NOT render cross-session permission divergence. Container row shows its own state; session-relative affordances live on buttons, not rows.
- `[ruling]` Q-2: no starter-ownership. Persistent containers are workspace property. Session-panel stop/restart gated on idle (no worker holds it); held rows show holder. Removal is workspace-page only.

## Layers and structure
- `[intent]` Three-layer mental model: Layer 1 Global (building — workspaces, resources, providers, creds, sysprompts, modes, recent sessions). Layer 2 Workspace page (office — imported creds/resources, resource run-mode host vs container, allowed tools, worker config, persistent workspace containers). Layer 3 Session view (three panels: config/session panel, main agent, worker panel).
- `[preference]` Workspace is its own page, not a panel inside a session.
- `[preference]` Session config panel should be named "session panel," not "config panel."
- `[preference]` The session panel's "workspace" tab should be renamed — it's the *live view* of workspace machinery, not the workspace itself. Candidates: activity, live view.
- `[preference]` The session's workspace tab should show containers again: persistent (workspace-shared), resource, ephemeral.
- `[preference]` Shared-banner stays: "these are workspace containers, not necessarily used by this session." Do not track per-session container usage; simpler is better.
- `[preference]` Workspace containers are few (2–6) — number manageable from the workspace page, not the session tab.

## Modes
- `[intent]` Modes become user-editable: tools + sysprompt pairings, not fixed. Currently agent/engineer/custom, hardcoded.
- `[intent]` Rename: engineer/agent → multiagent/single-agent.
- `[intent]` Future: multiagent split into async vs sync. Not now — tooling and sysprompts insufficient.
- `[intent]` Future modes: "introduction" (helps user set up a new workspace — explain permissions, resources, write Dockerfile), "website building," others.
- `[question]` If a mode expects a tool the workspace hasn't imported, what happens? Probably mask out. Rule later.
- `[finding]` Tools cannot currently be changed by user. Was called "a stupid idea" in retrospect.

## Save as default
- `[intent]` "Save as default" button: persist a session's setup so the next session uses it. Contents: agent core config (temperature, truncation limit, token limit, max turns) + provider. *Not* permissions — new sessions set those fresh.
- `[recheck]` Sysprompt ownership: who owns the session's sysprompt? Does a session file reference a global sysprompt, or carry its own? Operator preference: users can edit; this is their machine.

## Session/agent config
- `[recheck]` Are tools part of agent core config? Same class as permissions were (permissions were ripped out because agent config only updates at idle). If tools are in agent config, same surgery awaits.
- `[finding]` Permissions were ripped out of agent core config because agent config only updates when agent is idle; permission changes took effect only on next run. Same problem may exist for other config.

## Workspace features missing
- `[finding]` No delete-workspace button.
- `[finding]` Users cannot create workspaces on other partitions (e.g., D: on Windows).

## Bugs / suspected
- `[finding]` CheckSystem tool — does it show what the machine actually has? Unknown.
- `[finding]` Worker changes — do they propagate to all sites where the worker is shown? Unknown.
- `[finding]` Vault integrity check still shows errors. Root cause unknown.
- `[finding]` WorkingDocument tool ignored a requested id and minted a hash.
- `[finding]` Agent halts mid-strand (ticketed).
- `[finding]` Container/workspace-id mismatch (ticketed).
- `[finding]` Session workspace tab lost containers in recent migration.

## Preferences / communication
- `[preference]` Panel shows machines, not records. Live state, not history. Dead records collapse behind "show archived."
- `[preference]` "Shared" banner on resource containers is good — keep.
- `[preference]` Lead with concrete, then name the abstraction.
- `[preference]` Rulebook is a plan; code is enforcement.
- `[preference]` Five-thermostats analogy for the design pass.
- `[preference]` `user_history` precedent — LLM output goes somewhere it can't be changed.

## Process
- `[intent]` Mandatory-stop onboarding doc for new Main engineers — see `MANDATORY_STOP.md`.
- `[intent]` "Write it once and forget about it" — the operator has repeated these points to every Main; they must persist somewhere permanent.

## Banner UX (2026-10-01)
- `[finding]` The one-shot "Session <id> loaded. Click Run to continue." banner persists in the transcript after the session is live — permanently in sight, above the agent output. Annoying even after the accumulation fix (#50). Two candidate remedies, operator undecided: (a) auto-dismiss after first user action / first query; (b) demote out of the transcript to a less prominent surface.
- `[recheck]` Operator recalls an earlier "session reloaded" behavior that did not persist this way — an earlier UX existed and was lost. Confirm against git history before designing.
- `[intent]` Separate ticket from accumulation. Suggested name: `ui/session-loaded-banner-persistence`.

## Method — ticket-name drift (2026-10-01)
- `[finding]` Ticket names can describe a different surface than where the fix lands. When closing, the PR body names the actual surface, not just the ticket name. Earned: `bug/session-workspace-tab-missing-containers` was closed by PR #51, but the fix landed on `WorkspaceDetailPage` (the workspace page's container tab), not the session panel's workspace tab. Fourth live instance of the divergence family — name vs. actual surface, no reconciler.

## HAR resolution — two fetch paths (2026-10-01)
[finding] The session panel's "Live View" (ex-"workspace") tab and the workspace page (`#/workspace/:id`) use entirely separate fetch paths. HAR-verified 2026-10-01: the panel fires only `/workers/active?session_id=…`; the page fires `/summary`, `/domain_allowlist`, `/dockerfile`, `/containers`, `/workers/blueprints`. The panel never calls `workspaceStore.fetchWorkspaceConfig`, so PR #51 had no effect there. Infra's "six siblings fire together" clue is retracted — a filtered-capture artifact.

## Two retracted premises, verified (2026-10-01, branch ui/session-panel-live-view → 73b6521)
[correction] (a) "The retired panel's shared-banner wording must be recovered verbatim from `d395b35^:WorkspacePanel.jsx`" — FALSE. `show_file ref=d395b35^ web_ui/frontend/src/components/WorkspacePanel.jsx` shows the retired panel had NO banner element at all. Its container block was exactly `<label><strong>Containers</strong></label>` + `<ContainerListPanel workspaceId={workspaceId} />`; the re-mount now reproduces that block byte-for-byte — nothing to recover. The only "shared" affordance is ContainerListPanel's own per-row chip (SHARED_TITLE = "Stopping affects other sessions in this workspace.", folded into the stop/remove confirm), restored transitively by the re-mount.
[correction] (b) "[candidate] no live consumer of the containers store slice → 5th divergence-family instance" — FALSE. `workspaceStore.currentWorkspace.containers` IS live: SessionSidebar.jsx:87 reads it and renders the Containers section (SessionSidebar.jsx:224-259), mounted SessionTab.jsx:1253 behind the "Details" toggle (SessionTab.jsx:1136). Only `workspaceList[*].containers` is write-only (written workspaceStore.js:597/599; read only by tests). d395b35 did NOT remove a store-slice reader (it removed the ContainerListPanel/WorkerBlueprintPanel mounts, and ContainerListPanel self-fetches). NOTE: verify a slice is genuinely unread before claiming a divergence instance.
[observation] Consequence of the re-mount: the session view now shows containers on TWO independent paths — SessionSidebar (store slice via fetchWorkspaceConfig/:419 + fetchContainers/:597) and the Live View tab (ContainerListPanel, self-fetch `/api/workspace/{id}/containers`, ContainerListPanel.jsx:176). Same data, two fetch paths — the same divergence shape as the HAR finding above, now surfaced inside one screen.

## Session panel label/tab rename (2026-10-01, ui/session-panel-live-view @ 73b6521)
[decision] Panel header "Config" → "Session Panel"; tab key `'workspace'` → `'live_view'`, label "Workspace" → "Live View" (default tab + pane guard flipped, ConfigPanel.jsx:128/:491/:492/:606). No other 'workspace'-as-tab-key existed in src/. Only 2 assertions repo-wide referenced the old header text; both flipped, none weakened. Full suite 47 files/572 tests green (dev baseline 46/569 + 1 new file/3 tests).

## Session panel / workspace page vision (2026-10-01, operator)
- `[intent]` Session panel (Live View tab) is the primary view. In one place: workspace path, session mode (engineer/agent → sync-multiagent/single; async future), current workers + agent-property controls, and all workspace containers.
- `[preference]` Show ALL workspace containers in the session view, tagged `shared`. Do NOT track per-session container usage — the cross-session state machine is explicitly rejected as a nightmare. Simpler is correct.
- `[intent]` Ephemeral = session-private (shown while alive). Persistent + resource = workspace-shared (shown always, tagged).
- `[intent]` Workspace page must become a real page, not a blocking panel. Full container control: resize, restart, stop, remove, edit Dockerfile / size / CPU quota / tmpfs.
- `[intent]` Per-workspace default container settings (the "stronger office computers for the training workspace vs. HR office" model).
- `[intent]` Container cap per workspace (2–6). Purpose: avoid UI overwhelm AND discourage agent laziness creating persistent containers. Persistent = "office machines," not scratch.
- `[question]` Q-1: cross-session permission divergence on shared containers — if session A grants network:write, session B does not, and a shared container has internet on, does A show "out of sync with session permissions" while B doesn't?
- `[question]` Q-2: container ownership model across sessions — is there a rule (only starter may free) or is it "everyone be careful"?

## F5 permission revert (2026-10-07, Edge 1 strand close)
- `[finding]` F5 permission revert -- the operator flagged that after Apply + F5, filesystem showed `read`, not the expected value. He thought it was a fail-closed default. It was Class B: an unreadable grants read on the enforcement path returning the pydantic permissive default. Confirmed post-hoc. **He was right before the mechanism was named.** Tag as catch, not note.

## design/b3-fold-strongest-vs-smallest (2026-10-08, Main Gen 35 close-out)

- `[deviation 30]` B3 (`8f59d03`, Edge 3 Stage 1 sub-strand B) ships a
  STRONGEST-WINS fold across the stacked permission tables. The plan prose said
  SMALLEST-WINS.
- `[ruling]` PRESERVE strongest-wins. The 12 tests in the B3 set are the
  authority; the plan prose is wrong. Do NOT change code.
- `[ticket]` `design/b3-fold-strongest-vs-smallest` — reconcile the plan text with
  the shipped fold (or record the plan prose as superseded). No code change.

## bug/docker-build-egress-not-gated
Filed 2026-10-12 from spare-agent live test on `fierce-owl-43`. Severity: security.
Class: UI-lies — the config panel says `network: banned`, the build path egresses anyway.

Reproduction: session with `network=banned`, `container=true`. `MCPValidator(test_connection=true)` denied as expected. `ContainerBuildTool(tag="tm-r2-build-probe")` succeeded, pulled ~60 MB from PyPI (fastapi, uvicorn, pydantic, openai, anthropic, tiktoken, docker, mcp, cryptography, lxml, uvloop), built and tagged image.

Root cause: `ContainerBuildTool` declares only `container:true` (`tools/container_control.py`). Egress happens inside the Docker daemon's build path; TM's permission layer never sees it.

Impact: `network=banned` does not prevent remote fetch via build. Config UI gives the operator a false sense of egress control.

Candidate mitigations: (a) declare `network:outbound` on `ContainerBuildTool`; (b) pass `--network=none` to build steps when network is banned; (c) gate `RUN`/`FROM` fetches behind explicit build-time egress allowance.

Regression test: assert build under `network=banned` cannot reach network.

Sequencing (Main Gen 38): fix-strand, not emergency. Queue after testpaths, in the container-envelope group. The container infra audit informs the fix.

## bug/container-ceiling-three-sites
Filed 2026-10-12 from spare-agent live test. Severity: needs-ticket.
Three contradictory ceiling counters:
- `security/admission_gate.py::_counts_toward_ceiling` — counts by lifecycle class `persistent`, no status filter ⇒ exited containers occupy slots. Enforces at `:442-456`.
- `infra/container_manager.py` — enforcement site ~1590-1599; the counting
  helper `_counts_toward_limit`/`_active_containers` lives earlier in the
  same file (~745-775). Corrected on recon 2026-10-12.
- `infra/container_registry.py:529-535` — third counter.

Admission gate wins; the other two are misleading. `DEFAULT_MAX_CONTAINERS = 6`.

Reproduction: stop `tm-cap-5`, try create `tm-cap-8`/`tm-cap-9` ⇒ both refused `container limit reached (6/6)`. `ContainerListTool` count never drops.

---
RECON UPDATE 2026-10-12 (Infra Gen 38): the "three counters" framing is
too coarse. Accurate shape is ONE live contradiction + ONE dead path.

- (a) `security/admission_gate.py::_counts_toward_ceiling` — status-BLIND,
  enforcer, UNTESTED (gate fakes carry no `status` attribute),
  UNDOCUMENTED. Executed mutation: patching it to exclude terminal states
  → 0 tests fail across the two counter suites.
- (b) `infra/container_manager.py::_counts_toward_limit` — status-FILTERED
  (excludes exited/dead/removing), documented, 8 tests.
- (c) `infra/container_registry.py::ContainerRegistry.request_container` —
  DEAD. Zero shipped callers. `use_container_registry` is a retired
  session-config key popped by a legacy shim; factory now passes
  feature_check=None.

Fix shape: one-file fix in `admission_gate.py` + new tests in
`tests/test_admission_gate.py`, pending Main's STOP-CHECK ruling on
whether `exited` persistent containers should occupy a ceiling slot.
Do NOT fold dead-counter cleanup into this fix.

---
RULING 2026-10-12 (Main Gen 38): INCLUDE — a stopped persistent container
DOES occupy a ceiling slot. A stopped container still clutters the panel,
still takes disk, still exists as workspace property. The manager's
message — "Stop or remove a running container to free a slot." — is the
bug. Correct message: "Remove a persistent container to free a slot."
Stop does not free; only Remove does.

Supersedes the "pending Main's STOP-CHECK ruling" clause above.

The gate's include-behaviour is CORRECT as-is. What is missing is the
tests: `tests/test_admission_gate.py` carries status-less fakes, so the
behaviour is currently unenforced by the suite. Same fix-strand: add
tests pinning Include.

The final line above — "Do NOT fold dead-counter cleanup into this
fix." — still stands.

## bug/container-build-false-success
Filed 2026-10-12 from spare-agent live test. Severity: needs-ticket.
`ContainerBuildTool` with same tag returns `success: true` in 11–17 ms with empty `build_log` — a silent no-op reported as success. No `force`/`rebuild` parameter; passing `build=true` is silently ignored.

Fix: add `force`/`rebuild`; distinguish `built: false, reason: "image up to date"` from an actual build. Never return `success: true` with empty log for a skipped build.

Also: docstring at `tools/container_control.py:504-513` contradicts observed behaviour re `requirements.txt` staging.

## bug/container-remove-tool-missing-from-schema
Filed 2026-10-12 from spare-agent live test. Severity: needs-ticket.
CAVEAT: likely session-staleness; the machine has been restarted since. Re-verify before fixing.
`ContainerRemoveTool` exists in the tree, is registered in `tools/__init__.py`, but was absent from the running session's tool schema. `CheckSystem runtime_state` reported `enabled_tools_count: 0`. A fresh import returns 37 tool classes including it.
Impact: both Bug 1 (round 1) and the reuse-with-different-image message (round 2) instructed the user to remove a container via a tool the session didn't expose.

## bug/file-editor-line-numbers-list
Filed 2026-10-12 from spare-agent live test. Severity: needs-ticket.
`FileEditor line_numbers=[1, 6]` errors "Invalid line_numbers parameter: [1, 6]" even though the tool's own schema documents a JSON list as valid. `"1-6"` (string) and bare ints work.

## design/exec-blocked-by-fs-read
Filed 2026-10-12 from spare-agent live test. Severity: needs-ticket.
Only `ContainerExecTool` overrides the base `container:true` category — it *adds* `filesystem:write`. Under `filesystem=read`, exec is denied; the coupling silently disables the entire in-container execution surface (exec + DockerCodeRunner) when filesystem is tightened. Non-obvious from the config UI.

Two decisions: (a) allow exec under `fs=read` in a read-only-inspection mode; (b) or document the coupling prominently in the permission panel.

## hygiene/respond-requires-fs-write
Filed 2026-10-12 from spare-agent live test. Severity: hygiene.
`Respond(report_body=…)` is gated on `filesystem:write`. Under `fs=read` the agent cannot deliver a downloadable report — correct in spirit (it writes a file), but the user experience is a silent loss of the delivery channel.
Fix: explicit message, or fallback to inline content.

## hygiene/cross-session-container-reach
Filed 2026-10-12 from spare-agent live test. Severity: hygiene, security-adjacent.
`ContainerStop` / `ContainerExec` / `ContainerStatus` accept any container_id in the workspace, including other sessions' containers. `ContainerStatusTool recent_commands` exposed other sessions' command history via the shared host-bind `/home/agent/.local/usage.log` (9.7 MB append-only — a cross-session command-history leak).
Not exercised destructively. Two decisions: should one session reach another's containers? Should the shared usage.log be per-container?

## design/inv5-readonly-audit-gap
Filed 2026-10-12 per Main Gen 38, live Inv.5 violation.
Pass 2a's Inv.5 — "an agent cannot be refused by a mechanism it cannot inspect." Under `filesystem=read`, exec is denied (per design/exec-blocked-by-fs-read), and `ContainerStatusTool` does not report network mode or mounts. A read-only operator therefore cannot audit what a running container can reach.
Fix: add network mode + mounts to `ContainerStatusTool`, so read-only inspection is possible without exec.

## bug/agent-response-lost-in-transit
Filed 2026-10-12 (operator, recurring).
Symptom: agent produces a report, but it does not reach the display. The log shows the core produced it; the last visible action is a random tool call. The session appears to stop mid-task.
Frequency: infrequent but recurring.
Impact: user sees the machine "stop in the middle of nowhere," loses the report, has to re-ask.
Not for immediate fix. Goal: logging in place for the next occurrence. Proposed: (a) an explicit "assistant message emitted" log line at the relay boundary; (b) a "message delivered to display" log line; (c) diff between the two when they diverge. When it recurs, the operator captures both log files and we have evidence.
Filed as a plan, not a task.
## 2026-10-12 — **RECURRENCE 2026-10-12 (Gen 38, Main) — escalation, filed a...

**RECURRENCE 2026-10-12 (Gen 38, Main) — escalation, filed at the operator's explicit request: "tell the engineer that this loss of responses is becoming a problem."**

- **Symptom:** the agent's final response is produced by the core but never reaches the display. The operator's last visible action is an unrelated tool call; the message content is simply absent. Recurs: twice today, and ≥4 times across the last 3 sessions.
- **Evidence this occurrence:** the core emitted the full consolidated report for the ceiling strand (KB append → branch/HEAD → STOP-CHECK 5 items → RED → fix → GREEN → pinning test + mutation probe → full suite → diff summary) and none of it was displayed.
- **Key diagnostic fact:** *no work product was lost.* All state survived on disk (git branch `fix/container-ceiling-include-semantics` @ 171f9b44 + five modified files). The failure is in **delivery/display of the message payload**, not in agent execution. That narrows the fix to the session/display plumbing around `Respond`, not to the agent or the worker layer.
- **Impact:** every loss costs a full verbatim re-post (expensive; also risks the operator acting on a stale view), and it silently degrades the audit trail for stop-and-report workflows where a single unsent message is the only record of a mission-critical decision.
- **Requested of the engineer (Main):**
  1. **Instrument the delivery path:** log a `response_id` + payload hash at emit and at delivery; surface any mismatch or drop instead of failing silently.
  2. **Idempotent replay affordance:** let the operator retrieve the last final response without re-running the turn (a "replay last response" escape hatch), since the content still exists core-side.
  3. **Priority:** treat as P1 in the WA refactor — same failure family as the D2 literal-loss class (content produced, content not preserved end-to-end).
- **Local mitigation currently in use:** checkpoint work to disk/KB **before** calling `Respond`, keep a compact handoff summary, and re-post verbatim on request. Adequate as a workaround; not adequate as a fix.

## bug/periodic-sweep-liveness-gap
Filed 2026-10-12. Severity: hygiene (handoff §3 framed it security-adjacent;
recon refuted the fail-open reading).

What the code actually does: the `_run_container_sweeps` table in
`web_ui/backend/server.py` guards exactly one of three rows
(`orphan-resource` gets `_periodic_registry_has_workspaces`;
`exited-workspace` and `orphan-records` get `guard=None`). The asymmetric
guard is DELIBERATE and correct: guard present ⇔ callee dangerous. The two
unguarded rows are safe because their callees fail-closed on empty input.
There is NO live fail-open path.

What IS real:
1. `_periodic_registry_has_workspaces` returns False for BOTH an empty and an
   unreadable registry — indistinguishable to callers. A persistent registry
   fault silently disables the orphan-resource sweep on every tick; WARNING
   log only, no metric, no alert.
2. `_sweep_orphan_resource_containers` guards against fault but not clean-empty
   — passes `[]` into the fail-open callee `sweep_stale_resource_containers`.
   Safety rests on caller discipline; pinned as deliberate by
   `tests/docker/test_resource_sweep_registry_fault.py::test_valid_empty_registry_still_sweeps`.
3. The two `guard=None` rows are unlocked by tests: add a guard to either
   sibling → no test fails; remove the orphan-resource guard → 2 tests fail.
   The asymmetry is enforced in one direction only.

Worst case: persistently empty OR faulting registry ⇒ all three sweeps stop
doing work; orphans accumulate indefinitely; signalled only by WARNING lines.

Fix shape when capacity opens:
- Distinct log/metric for fault vs empty on the three skip paths.
- Add entry-level tests for the two `guard=None` rows (lock the design in
  both directions).
- Do NOT change the clean-empty behaviour of `_sweep_orphan_resource_containers`
  — deliberately pinned by test.

Related slugs already in test files: `bug/periodic-sweep-no-registry-recheck`,
`bug/boot-sweep-registry-empty-not-fail-closed`. Not duplicates — this
captures the fault-≡-empty indistinguishability and the missing metric.

## [principle] 2026-10-12 — Reduce host dependency
Every arc should name what host responsibility moves to the agent's tool
surface. History: no git tool → git `ask` → git `write_on_feature_branch`.
Pattern: a capability moves from host → agent when the machine can verify
the action's safety structurally. Ask first, then allow when the gate is
proven. The relay tax reduces as a consequence.
Long-range target: a session that acts as an engineer, dispatching work to
a working session, replacing the manually-operated engineer layer.
Not now — named as the destination.
Source: operator mental-model dump 2026-10-12 §5.

## design/build-image-dockerfile-fallback-asymmetry
Filed 2026-10-12, from Branch B recon.

`ContainerManager.build_image` resolves the Dockerfile vault-first, with
a fallback to `<workspace_root>/Dockerfile` if the vault file is missing.
Requirements used to have the same shape; Branch B closes the requirements
side. The Dockerfile fallback remains.

Main's ruling 2026-10-12 scoped the fix to requirements. The Dockerfile
fallback is a separate decision — either deliberately kept (as a legacy
path) or aligned with the vault-only pattern. Not urgent; named here so
it is not forgotten.

## [findings] 2026-10-12, Infra Gen 39 — container-infra audit

Per-path execution-class table delivered to Main. Zero paths inferred-from-
failure. Four off-taxonomy call sites; the four below are independent of the
MCP severity call. MCP spawn classification deferred pending a caller-chain
read.

### hygiene/mcp-client-duplicate-file

`tools/mcp_client.py` and `tools/mcp_client_new.py` are near-identical.
`StdioMCPClient` is byte-equal modulo one method name (`_read_loop` vs
`_receive_messages`). D-class duplication (Inv.6). Which is live? Neither
file documents deprecation.

### bug/check-system-event-log-host-shell-out

`tools/workspace/check_system.py::CheckSystemTool._query_event_log` runs
`subprocess.run(["tail","-n","50",file_path], ...)` on host with no
SandboxedExecution wrapper, no class declaration, no permission check.
Fixed argv; bounded. Correctness/hygiene, not security.

### hygiene/worker-exec-docker-cli-fallback

`tools/workspace/worker_execution.py::_docker_exec_kill` falls back to
`subprocess.run(["docker","exec",cid,"kill",pid])` when
`container_manager.exec_run` is unavailable. Asymmetry worth naming: the
git family raises loudly in the equivalent situation; this one shells to
the docker CLI. Teardown context, not agent-invoked. Hygiene.

### missing/recon-note-execution-class-taxonomy

`machine_model.md:162-163` says "Open gap: one host shell-out is not yet on
this taxonomy (see recon note)." No recon note is on disk under
`.thoughtmachine/knowledge/`. `open_items_register.md:57` and `:200` repeat
the claim. Candidate: MCP stdio spawn. The pointer itself is missing; the
reference should be updated to point at a real finding, not a missing note,
once the MCP read returns.


### hygiene/mcp-validator-dead-code

`tools/mcp_validator.py::MCPValidator.execute()` returns immediately:

    return "Error: MCPValidator is deprecated. Use MCPServerConnect with a registered server name instead."

Everything below that line is unreachable — including the `create_mcp_client`
calls that would have reached `StdioMCPClient.start`. The tool is a stub.

Yet `MCPValidator` is still in `agent_config.json::enabled_tools` — so it
occupies a slot, appears in tool listings, and answers only with the
deprecation string.

Confirmation of the audit finding: the P1-shaped suspicion (agent-supplied
command → host spawn) does **not** hold. The dead body cannot execute; the
live MCP path (`tools/mcp_server_connect.py::MCPServerConnect`) routes through
`SandboxedExecution` with `required_category="mcp:connect"` and reads a
vault-only, agent-immutable registry. Live path correctly classified.

Operator ruling (2026-10-12): nothing MCP is in use, no legacy to preserve.
The MCP layer can be rebuilt fresh when Phase 3 reaches it. Recommend: remove
`MCPValidator` from `enabled_tools` and delete the stub file; `mcp_client_new.py`
is already filed as `hygiene/mcp-client-duplicate-file` (dead code, no
importers). Whether to remove the wider MCP layer (mcp_manager.py, mcp_client.py,
mcp_examples/) or keep as scaffolding is a Main ruling.


### hygiene/kb-gitignore-asymmetry

`.thoughtmachine/knowledge/project/architecture_audit_2026-09.md` is tracked
by git while the rest of `knowledge/` is gitignored. Almost certainly an
accident: a file force-added before the ignore rule landed, kept tracked by
git's "already-tracked stays tracked" behavior. Either `git rm --cached` it,
or document why it's an exception. Decide, don't leave ambiguous.

Ruling by Main 2026-10-12: KB is intentionally host-local; the audit header
exception is not intended. File as hygiene, do not fix this strand.

### design/kb-durability-and-backup

The KB is single-host by design. If the disk dies, findings die with it.
The durability mechanism is the handoff + operator carrying the machine
forward + paste-relay, not git. Named, not scheduled.

Options later: periodic backup, encrypted export, operator-driven sync.
Do not confuse "KB durability" with "tracked KB files" — the latter is
explicitly rejected (see hygiene/kb-gitignore-asymmetry).

Ruling by Main 2026-10-12: named, not this strand.


## [findings] 2026-10-12, Infra Gen 39 — post-egress-fix

### hygiene/worker-terminology-collision

"worker" means two distinct things in this project:
- **TM worker** — session sub-agent (cognitive work, `tools/workspace/worker_thread.py`).
  Product concept.
- **Dispatch** — the containerized agent that runs briefs and reports back.
  Infra's tool.

Ruling by Main 2026-10-12: do not unify; rename Infra's term to avoid the
collision. **Chosen term: `dispatch`** (short form) / **`containerized dispatch`**
(full). All future Infra briefs, reports, and KB entries use "dispatch" for
the containerized agent. "worker" is reserved for the TM product concept.

### bug/worker-tool-result-truncation-silent

Observation: the dispatch's tool result has a ~10k-token cap that silently
truncates large outputs. Observed on `pytest --tb=long` on docker-py failures
(~135 KB / 2719 lines); output was elided without a visible marker.

Two questions to answer before classifying:
1. Is the cap silent? Does truncation leave a marker in the tool result?
   If silent — real bug (UI-lies class at the tool-result boundary).
2. Is it the mechanism behind `bug/agent-response-lost-in-transit`?
   Same shape: content produced, content not preserved end-to-end.

Ruling by Main 2026-10-12: own read, **not hygiene**. Queue **after** the
container-envelope group. Do NOT fold into envelope group.


## [findings] 2026-10-12, Infra Gen 39 — post-egress-fix

### hygiene/worker-terminology-collision

"worker" means two distinct things in this project:
- **TM worker** — session sub-agent (cognitive work, `tools/workspace/worker_thread.py`).
  Product concept.
- **Dispatch** — the containerized agent that runs briefs and reports back.
  Infra's tool.

Ruling by Main 2026-10-12: do not unify; rename Infra's term to avoid the
collision. **Chosen term: `dispatch`** (short form) / **`containerized dispatch`**
(full). All future Infra briefs, reports, and KB entries use "dispatch" for
the containerized agent. "worker" is reserved for the TM product concept.

### bug/worker-tool-result-truncation-silent

Observation: the dispatch's tool result has a ~10k-token cap that silently
truncates large outputs. Observed on `pytest --tb=long` on docker-py failures
(~135 KB / 2719 lines); output was elided without a visible marker.

Two questions to answer before classifying:
1. Is the cap silent? Does truncation leave a marker in the tool result?
   If silent — real bug (UI-lies class at the tool-result boundary).
2. Is it the mechanism behind `bug/agent-response-lost-in-transit`?
   Same shape: content produced, content not preserved end-to-end.

Ruling by Main 2026-10-12: own read, **not hygiene**. Queue **after** the
container-envelope group. Do NOT fold into envelope group.


## [findings] 2026-10-12, Infra Gen 39 — envelope gate read

### bug/selection-time-envelope-gate-absent

Ruling by Main 2026-10-12. Confirmed by read-only recon.

`tools/container_control.py` declares only blanket categories:
- `_ContainerControlBase.required_categories = ["container:true"]` (line 97)
- `ContainerExecTool.required_categories = ["container:true", "filesystem:write"]`
  (line 289) — the only override

No tool body inspects the target container's envelope (`network_mode`,
`workspace_mode`, mem_limit, cpu_quota) against the calling session's grants.
All 8 use paths (Start, Exec, Stop, Status, List, Build, Logs, Remove) call
the manager directly with the container_id.

`operator_observations.md:317` already recorded the destination:
"session may use a container iff container.capability ⊆ session.grant" —
marked as destination, not current state; "no container object is ever passed in."

PR #84 keyed container *names* by envelope, which prevents stale reuse by
identity collision but is not a gate. The friend's finding (session with
`ro + network:banned` used container with `rw + internet`) reproduces today.

Fix shape (per Main ruling): one function, called from every use path — same
shape as the ceiling. Not 8 separate checks. Take a container spec + session
grants, return pass/fail. Write it so it survives the bins migration (after
bins, the check becomes "container's bin per action ⊆ session's bin per action";
do not bake rank comparisons into 8 call sites).

Coverage caveat pending one more read: `ContainerManager.exec()` and sibling
methods may check admission in the callee. Confirmatory read dispatched.

### bug/container-list-workspace-scoped-not-session-scoped

Ruling by Main 2026-10-12. Confirmed by read-only recon.

Read paths filter by {workspace-label, class, session-membership} — three
axes, none of which is the per-container envelope.

- `ContainerManager.list_containers` (container_manager.py:3260) — filters by
  label `thoughtmachine.workspace_id=<ws>`, then drops by *class*
  (`_agent_access_denial(self.class_of(container))`). No envelope, no session.
- `ContainerRegistry.get_containers_for_session` (749) — narrows by session
  against the registry's own map.
- `ContainerRegistry.list_all` (759) — no filter at all.
- `_list_workspace_live_containers` (server.py:3550) — filters by workspace
  label.
- `ContainerListTool.execute` (container_control.py:482) — passes
  `list_containers()` through unchanged.

Under `network:banned`, a session sees every container in the workspace,
including ones with broader envelopes. Partial leak.

Fix shape (per Main ruling): visibility over force — show them, tag them, do
not hide them. An action whose effective availability is denied should be
shown tagged "not available this session" (Inv.5 legibility). But *tagged*,
so the agent plans correctly.

### hygiene/dispatch-bootstrap-missing-container-provision

Ruling by Main 2026-10-12. The containerized dispatch (Infra's orchestration
tool) has no container-provision step at session start. This session's
dispatch reported no shell: `host_bash:banned`, `ContainerExecTool` unable to
find its container (persistent `egress-fix` gone), toolset without exec.

Read-only recon worked; the *next* strand (the envelope-gate fix) needs
pytest, which needs a shell. RED-first is impossible without one.

Bootstrap shape (per Main ruling): at session start the dispatch session has
`container:true` + `filesystem:write` in grants; a fresh persistent container
is created at the session's envelope; the container ID is noted in the
dispatch's initial context; if missing or unreachable, the dispatch stops
before doing work it cannot verify.

Do NOT use `host_bash:allow` for a dispatch session (contradicts security
posture). Do NOT fall back to host-side operator test runs (the relay tax).


## CI — Platform Matrix/web-ui-backend-suite (advisory) (2026-10-12)
- Check: `Platform Matrix/web-ui-backend-suite (advisory)` — workflow `.github/workflows/platform-matrix.yml`, job `ubuntu-suite` (sibling of the required `Ubuntu - full test suite`).
- Baseline: red on `dev` at run `3826225` on the same workflow; confirmed independent of PR #91.
- Recommendation: promote the advisory check to required once it is green on `dev`; today it is `[informational]`, becomes `[blocker]` on promotion.

## Wave 1b read-first - informational findings (2026-10-12)

- STALE-DOC - `design_intent_state_divergence_family.md` Edge 4 says "`_heal_missing` rebuilds from current policy, not `intent_snapshot`"; the shipped code contradicts it - the rebuild source IS the record's stored `intent_snapshot` (via `rebuild_config_from_snapshot`). The doc now describes the deleted behaviour and should be corrected.
- NAMING DEBT - the constant `_HEAL_AUDIT_RECREATED` has the value `CONTAINER_START_MISSING_HEAL`; the name implies an operator recreate but it belongs to the agent auto-heal path (`_heal_missing`). Both in `infra/container_manager.py`. The operator recreate has no dedicated audit constant (it audits via the generic `CONTAINER_CREATE source=recreate`).
- SERVICE-CLASS UNHANDLED - `ContainerManager.start()` never converts a stale `docker_id` to unbound for resource/service records (`policy_for(...).own_lifecycle is True` skips `_reconcile_record_unbound`). SERVICE is additionally skipped by `sweep_orphan_container_records`, refused by `reap_container_record`, and skipped by `_gc_should_skip`, so it retains a stale `docker_id` indefinitely. No live service records exist today (the class is declared but unpopulated), but the gap is real. In `infra/container_manager.py`.

## Operator resource edit - informational defect (2026-10-12)

- **DEFECT:** operator resource edit at `workspace_container_resources` (`web_ui/backend/server.py`, `PATCH /api/workspace/{ws}/containers/{rid}/resources`) is user-visibly broken - mem/cpu edits neither take effect nor persist. The write lands in `intent_snapshot` via `update_record`; `start(allow_fresh=True)` rebuilds from `_compute_config` (session policy), and `_run_container` sources mem/cpu from `ContainerManager.__init__` instance state. Guardrail 7 then overwrites the record's snapshot from live attrs on the same path. **Two symptoms, one finding** - fixing one without the other leaves the divergence alive under a different shape.
- **CLASS:** same divergence family as Wave 1b beta - recorded intent vs live/current-policy state; operator write to the intent is not honoured at rebuild.
- **SEVERITY:** `[informational]` today (edits are no-ops; no data loss). Promotes to `[blocker]` if the endpoint is documented as functional.

## CORE BUG — SummarizeTool + Respond batched drops the summary (2026-10-13)

- **DEFECT:** in `agent/core/agent.py`, the post-batch summary block (`_apply_summary_pruning` and everything after) sits below the `final_detected` early-return. A batch containing both `SummarizeTool` and `Respond` commits tool results, skips pruning entirely, exits. Effects: `session.summary` never written, token estimate never updated, context-builder cache never cleared, `context_summarized` event never emitted, no `[SYSTEM NOTIFICATION]` to the model.
- **SELF-SUSTAINING:** `agent/core/state.py` returns exactly `['Respond', 'SummarizeTool']` under critical token restriction — the only two tools allowed are the pair that triggers the bug. Live-lock until reload; reload restores the still-huge context. Workers affected (`worker_thread.py`).
- **GATE:** prerequisite for the system-prompt addendum / LLM-injection work. Do not start that work until this is fixed — same turn loop.

Diagnostic fingerprint: `core.summary` present, `core.pruning` absent, same turn.

## FINDING — system prompt ownership, timing, and silent locks (2026-10-13)

- **OWNERSHIP:** mode owns it, session holds the snapshot, agent re-asserts from in-memory `AgentConfig` every turn — a disk edit is invisible to a live session until restart. `docs/param_ownership_map.md` names `global_defaults` / mode resource as owner.
- **SILENT LOCK:** `SessionConfig.update_prompt()` is a no-op unless `mode == 'custom'` — returns early with no error, no log. Non-GUI clients POSTing a prompt in agent/engineer mode get an unwarned discard. GUI hides it with a read-only preview.
- **CONTEXT-WIPE:** `ensure_system_prompt` deletes every non-summary `role=='system'` message on each turn. Injecting system-role context mid-conversation does not survive. Relevant to the sysprompt-addendum work.

## [bug from use — Windows blocker] git_write mangles paths (2026-10-13)

- **DEFECT:** `git_write` resolves paths against the **Windows host** path space, then hands git a backslash path. Git runs in a **Linux container**, where `\` is a literal filename character. Result: `scripts/select_container.py` arrives as `scripts\select_container.py` — "did not match any files." Every file-explicit `git add` fails on Windows.
- **SECONDARY:** `working_dir` is ignored — git always runs from the repo root. Absolute container paths get rewritten to host paths; the tool believes the workspace root is the repo's **parent**.
- **SEVERITY:** `[blocker]` for Windows users. Workaround exists (directory-only pathspecs), but it's not general — fails when a directory contains untracked files the user doesn't want staged, or has a non-unique name.
- **CLASS:** Layer 5 (Delivery). `machine_model.md` names fresh-install / cross-OS as the sharpest untested gap. This is that gap, hit in the wild.
- **FIX SHAPE:** normalise to POSIX separators before building argv for the containerised backend; validate against the **container** path space, not the host's. In the tool, not the caller's prompt.

**Pattern:** every bug found this session is an assumption about a boundary that no test covers. #90 assumed a kwarg name (test mocked the call). The build gate assumed a live-fire test could verify (cache short-circuited it). This one assumed host paths survive to a Linux backend (CI tests code, not the tool, on Windows). **Boundaries are where untested code hides.**
## bug/network-grant-else-none-fail-open (2026-10-13)
- **DEFECT:** `networkmode=("none" if _net_mode == "none" else None)` at both build call sites (`infra/container_manager.py`, `docker_executor.py`). The SSOT is an allow-list (granted only on explicit allow); the call-site ternary is the inverse (deny only on explicit ban). They agree only because the SSOT is total. Any future mode string that isn't literally `"none"` silently widens the build network.
- **SHAPE:** invert to allow-only. Grant network only on explicit positive mode; every other value -> `"none"`. One-line change, same test surface.
- **QUEUE:** fix-strand. Distinct argument from Wave 4a (when is network granted); not folded.

## Residual — trust gate compares 2 of N envelope dimensions (2026-10-13)
- **FACT:** `_check_exec_drift`'s predicates compare `network` and `workspace_mode` only. `INTENT_SNAPSHOT_KEYS` carries more: `mem_limit`, `cpu_quota`, `oom_score_adj`, `image_ref`, `image_hash`, `hardening`, `restart_policy`, `user`. The trust gate sees two of the key set.
- **QUESTION:** for trust purposes, is the envelope just network + workspace, or the full key set? Wave 4a's brief must read the trust contract doc and D.1 and answer — close the residual with reasoning if the two-axis definition holds, else name it as a follow-up.
- **SEVERITY:** informational. Not a breach by itself; a gap in what the gate declares it covers.

## ci/fresh-install-smoke-per-os (2026-10-14, Infra Gen 41)
- **FINDING:** CI does not test that the machine boots. It runs the Python test suite; it never runs `start_thoughtmachine.sh`. A fresh Mac user could not start TM (PR #101), and no CI lane caught it because none runs the boot ceremony on any OS.
- **FIX SHAPE:** Add a CI job that runs `start_thoughtmachine.sh --check-only` on each OS in the platform matrix. Would have caught the macOS bug (PR #101). Flag surface verified present: `--check-only` also honours `TM_CHECK_ONLY=1`; the underlying checks are `scripts/doctor_checks.py --check-{tools,docker,stale-containers,port,node,dotthoughtmachine}`.
- **CAVEAT — `--check-only` IS NOT A DOCKER GATE:** a failed Docker check is downgraded to a warning and the script continues, exiting 0 (`start_thoughtmachine.sh` L242-287, L397). On a Docker-less runner the job passes vacuously. The job must assert on the doctor output, not just the exit code.
- **DOES NOT CATCH:** substrate-class bugs (VirtioFS "dubious ownership"). No CI lane uses Docker Desktop + VirtioFS. Name this boundary explicitly so the next reader does not expect one job to close both classes.
- **UNVERIFIED:** Darwin-skip location. No `darwin`/`uname` handling found in `start_thoughtmachine.sh`; expected in `scripts/doctor_checks.py`.
- **VERIFIED (this host, 2026-10-14):** the cited merge commit for PR #101, `f2e8bbb8`, is **not an ancestor of `dev`** (`git merge-base --is-ancestor f2e8bbb8 dev` → exit 1). Either the SHA is misquoted or the merge is absent from this clone. Do not restate "merged to dev @ f2e8bbb8" without re-checking.
- **CLASS:** infrastructure gap. Queue behind 4a.

## bug/resource-reap-no-user-axis (2026-10-14, Infra Gen 41)
- **FINDING:** `ResourceContainerManager.ensure_resource` stale-check compares image-id drift, `workspace_id` label, `resource` label — never `Config.User`. Stale 1000:1000 containers reused indefinitely.
- **FIX:** Mirror `ContainerManager._user_drift_axis` (`infra/container_manager.py` ~L399) into the reap predicate. Use `host_user() or "0:0"` (on Windows `host_user()` returns None). Check import direction before choosing reuse vs copy.
- **EVIDENCE:** Code gap confirmed by read. Affected-container names from the handoff are unverified on this host — do not assert "three workspaces fail deterministically."
- **STATUS — FINDING DOES NOT HOLD ON THIS TREE (read 2026-10-14):** `ensure_resource` is at `infra/resource_container_manager.py:1299` and it already consults the axis at `:1392` — `if _user_drift_axis(container, host_user() or "0:0") is not None: stale = True` (imported at `:117`, rationale comment at `:1387-1391`). The working tree is checked out on branch `bug/resource-reap-no-user-axis` — i.e. the recommended fix is present on the very branch dispatched to make it. Before acting on this ticket, re-read `:1380-1395` and establish whether the original gap was in a different reaper (session/executor class) or only on pre-fix `dev`.
- **DISPATCHED:** branch `bug/resource-reap-no-user-axis`.
- **CLASS:** correctness.

## 2026-10-14 — Gen 41 seat, operator items + strand filings

### [principle] KB is a book of memories; archive, do not delete
The KB is not a working cache. Old work is reconstructible history, and the
operator uses it. Artifacts (compiled files, logs, clones) may be removed.
Records (reports, backups, findings, handoffs) are kept — active or archived,
never removed. Encoded in `working_agreements.md`.

### [preference] Vault vs workspace naming collision
`.thoughtmachine/` in HOME is the vault (runtime state). `.thoughtmachine/`
in a workspace is the KB. Same name, two things. Rename vault to `.tm_vault`
someday; migration touches every path reference. Filed as
`design/vault-vs-kb-naming-collision`.

### [intent] Global KB revival
The global KB lives in the vault. The agent reads it at runtime. Untouched
in months, likely stale. Target: the place TM looks for "how to deal with
system problems" — the mac/git/container substrate fix is exactly a
candidate entry. Filed as `design/global-kb-revival`.

### [intent] README opens with sec-breach / trust-breach threat model
Security breach = agent reaches host. Trust breach = agent uses beyond grant.
The machine's promise is about trust; the security layer is the substrate.
User-facing. Filed as `docs/readme-threat-model`.

### [intent] docker_executor.py leaves repo root
Target: `infra/` or a new top-level `executor/` module. Design call, not a
mechanical move. Filed as `hygiene/docker-executor-out-of-repo-root`.

### [strand] design/vault-vs-kb-naming-collision — filed, not dispatched
### [strand] design/global-kb-revival — filed, not dispatched
### [strand] docs/readme-threat-model — filed, not dispatched
### [strand] hygiene/docker-executor-out-of-repo-root — filed, not dispatched

### [strand] feat/agent-ci-monitor-read-only (2026-10-14, Infra Gen 41; Main blessed)
- **WHAT:** Read-only CI/PR status reader. Reports; does not act. First probe into the Delivery (Layer 5) arc.
- **SHAPE — four rules, do not drift:**
  1. Read-only. No push, no comment, no merge, no PR modification.
  2. No credential story. Public repo: no token. Private: scoped read-only PAT. Does not touch the vault credential surface.
  3. Sibling to `git_read`, not an extension. A `pr_read` / `ci_read` tool — clean surface, one job.
  4. Reports, doesn't act. Output shape: "PR #N is red on check X, failure is Y, link." If the report says "I merged it," the shape is wrong.
- **ARC:** Opens the Delivery (Layer 5) arc. Not a between-waves slot-in.
- **SEQUENCE:** Filed. Dispatch when 4a's PR is waiting on CI anyway.
- **CONTAINMENT NOTE:** First strand that gives the agent a network read against a real service. Small and read-only, but IS a widening of reach. If any of {no credential, no write, no persistent state} changes, it becomes a different strand with a different ruling.
- **FULL PUSH AGENT:** Behind Phase 4 (credentials as resource). Not schedulable until then.

### [strand] bug/build-refusal-names-effective-not-contributing-fact (2026-10-14, Infra Gen 41; Main ruled)
- **FINDING:** 4a's refusal message names the *session* config
  (`session_permissions['container']`) but the gate keys on the ANDed axis
  (`session.container AND workspace.allow_docker`). A denial caused by the
  workspace ceiling points the reader at the wrong file.
- **FIX SHAPE:** message names both possible sources, or the gate distinguishes
  which side failed and names that one. Not a blocker for 4a — filed as residual.
- **QUEUE:** behind 4b.

### [finding] Substrate bug fixed in 30 minutes — the machine working (2026-10-14, Infra Gen 41)
- **EVENT:** friend's `git_read` "dubious ownership" failure diagnosed, root
  cause identified (Docker Desktop VirtioFS on macOS returning inconsistent
  file-ownership metadata), cured (gRPC-FUSE), and closed in one session.
- **WHY IT MATTERS:** substrate bug, no code change, no `safe.directory`
  masking, no workaround. Fast, honest, and the operator's friend is
  unblocked. This is the shape we want: find the real cause, name it, cure it,
  move on.
- **CONTRAST:** the Mac start-script failure was a different class — a code
  assumption (Linux-only tools) that shipped because no CI lane exercises the
  Darwin boot path. Both landed the same week. Naming both is useful: substrate
  bugs are environment cures; code-assumption bugs are fixable in CI.

### bug/workspace-bootstrap-test-lags-shadow (2026-10-14, Infra Gen 41)
- **FINDING:** `web_ui/backend/tests/test_workspace_auto_register.py::TestMultipleWorkspaces::test_both_have_full_bootstrap` expects 6 bootstrap files, sees 8. The two new ones are `.git-shadow-mask` (Wave 3b) and `requirements.txt` (vault-requirements work). The bootstrap grew; the test didn't follow.
- **SEVERITY:** advisory. The check `Platform Matrix/web-ui-backend-suite (advisory)` is not required, so it does not gate merge. But it's the only live signal for that directory — the audit already filed `ci/web-ui-backend-tests-outside-testpaths` for the larger coverage gap.
- **NOT A REGRESSION FROM 4a.** The failure existed before 4a landed. Confirmed by the file set: `.git-shadow-mask` was added in Wave 3b, `requirements.txt` earlier. 4a touches neither.
- **FIX SHAPE:** update the expected set to include the two new files, or make the test assert an inclusive superset rather than an exact set. The exact-set form is brittle to intended growth.
- **QUEUE:** behind 4b.

### [principle] When the machine is honest about itself, substrate bugs go fast (2026-10-14, Main ruled)
- **EVIDENCE:** the friend's `git_read` "dubious ownership" bug — diagnosed,
  root-caused (Docker Desktop VirtioFS on macOS), cured (gRPC-FUSE), closed in
  one session. No code change, no masking, no workaround.
- **WHY:** the machine could name what it was doing. Honest instrumentation →
  honest diagnosis → honest fix. The 30-minute close is the shape we want.
- **CONTRAST:** the Mac start-script bug is the other class — a code assumption
  that no CI lane exercised. Both fixed the same week; only the substrate one
  was fast, because only the substrate bug was inspectable in the field.

### bug/cross-session-container-command-leak (2026-10-14, Infra Gen 41; Main ruled)
- **PREDECESSOR:** `hygiene/cross-session-container-reach` (2026-10-12) filed the
  same surface at hygiene severity. Main ruled 2026-10-14: bump to bug.
  Isolation, security-adjacent. The friend-class of bug — small but real.
- **FINDING:** (1) ephemeral containers are reachable across sessions via
  `ContainerStop`/`ContainerExec`/`ContainerStatus` accepting any workspace
  container_id. (2) `ContainerStatusTool recent_commands` exposes other sessions'
  command history via the shared host-bind `/home/agent/.local/usage.log`
  (9.7 MB append-only).
- **VECTOR SPECIFIC:** the operator's container model says ephemeral is
  session-private. Two sessions in the same workspace should not see each
  other's ephemeral containers, nor read each other's commands.
- **SHAPE — separate strand from 4b.** 4b is read-path envelope tagging.
  This is isolation enforcement. Different correctness argument, different tests.
- **QUEUE:** behind 4b, above 5.

### design/resource-container-visibility (2026-10-14, Infra Gen 41; Main ruled)
- **QUESTION:** Should the agent's *tool surface* ever show resource containers
  (git sandbox etc.)? The UI Live View shows them (correct — operators own the
  machine). The tool surface hides them (`_agent_access_denial` denies RESOURCE
  in `list_containers`).
- **MAIN'S REASONING:** resource containers are infrastructure, not
  general-purpose containers. The agent reaches git via the git tool; the git
  tool routes to the resource container internally. The container is an
  implementation detail of a tool, not a container the agent should manage.
  "Visibility over force" applies to containers the session *could* use but
  can't for envelope reasons — resource is not in that category.
- **DISTINCT FROM:** UI panel visibility (Live View shows resource — different
  audience, coherent as-is).
- **QUEUE:** behind 5.

### bug/get-logs-session-check-absent (2026-10-14, Infra Gen 41; filed from 4b)
- **FINDING:** `ContainerManager.get_logs(container_id)` takes any container id
  and fetches logs with no session check. A session can read another session's
  ephemeral container logs by id. Same class as
  `bug/cross-session-container-command-leak`, different vector (logs vs commands).
- **NOT FIXED IN 4b:** 4b is read-path scoping on `list_containers`. `get_logs`
  is a separate surface with its own correctness argument.
- **QUEUE:** behind `bug/cross-session-container-command-leak`, which is itself
  behind 4b (now merged at 4b's PR).

### bug/class-of-degradation-defeats-session-filter (2026-10-14, Infra Gen 41; filed from 4b)
- **FINDING:** `ContainerManager.class_of` falls back to `LIFECYCLE_PERSISTENT`
  when the container's record is missing or unresolvable (documented in its own
  docstring). An ephemeral whose record is unreadable therefore escapes 4b's
  session-name filter and gets the persistent-envelope treatment instead.
  Fail-closed-ish (envelope tag applies) but the row is visible when it shouldn't be.
- **NOT FIXED IN 4b:** the record lookup's vault-resolution divergence is the
  root cause, named in the docstring; fixing it touches the writer too. Separate
  strand.
- **QUEUE:** behind 5.

## 2026-10-14 — [pattern] Anti-pattern family: the report names the wrong mechanism (Gen 41, recorded Gen 42)

Three named members, one shape: **the report names the mechanism it should
have used instead of the one it did.** Each is an honest report that
describes a different process than the one actually run.

### `marker-filtered-as-full`
A test run with a marker filter reported as the full suite. "Suite is green"
is a claim about the collected paths, not the whole. Remedy: name the
`testpaths` or the marker, or the claim is about a subset.

### `diff-without-base-SHA`
A diff reported as meaningful without naming the base it was taken against.
The same patch means different things against different bases. Remedy: the
diff report names its base SHA.

### `brief-built-around-an-assumed-trigger-without-a-named-caller`
Wave 5's original brief assumed `bridge.close_session()` fires on tab-close.
It does not. A session-end reaper built on that assumption would have fired
at shutdown, where the sweep already runs — value ≈ 0. Remedy: when a brief's
mechanism depends on a trigger firing, the brief names the callers of that
trigger and reads them before writing the change.

The family is read-first in negative: each member is a report that skipped
the read that would have caught it.

## 2026-10-14 — [candidate] Core sprint: pruning-cycle penultimate turn (Gen 42, queued)

**Proposed for the upcoming core sprint, not for this wave.**

Shape: a "penultimate turn" state entered when the pruning threshold is
crossed. The agent gets one turn of unrestricted tools with an explicit
instruction to write to the KB, then the existing restricted state
(respond-or-summarize only) engages. Rationale: the current mechanism loses
verbatim precisely when the agent is most likely to have just learned
something worth keeping. A one-turn advance warning converts a loss into a
write.

**Before this is a proposal, not a half-baked idea — read-first:**
- The turn-lifecycle state in the core loop.
- How the token-limit warning is currently emitted (the "warning on upcoming
  token limit" path).
- Whether a "penultimate" state can exist without forking the state machine.
- Whether keep-last-n-turns carry-over already covers the same ground.

Read-first is step 1. Core sprint scope.

## 2026-10-14 — [correction] f2e8bbb8 IS on dev — read beat the audit (Gen 42)

Corrects the `[VERIFIED]` claim in the `ci/fresh-install-smoke-per-os` entry above (filed by Gen 41, same day).

**Stale claim:** "the cited merge commit for PR #101, `f2e8bbb8`, is not an ancestor of `dev`."

**Refuted by clean re-read on `origin/dev` @ `2017041e`:**
- `git merge-base --is-ancestor f2e8bbb8 origin/dev` → exit 0
- `git branch -a --contains f2e8bbb8` → lists `dev`, `origin/dev`
- `git log origin/dev --oneline -- scripts/doctor_checks.py` → `f2e8bbb8` latest on the file
- `git log origin/dev --oneline -- start_thoughtmachine.sh` → `f2e8bbb8` latest on the file
- `status.md` line 17 correctly labels `#101 = f2e8bbb8`

**Cause:** the earlier reading was against a stale or unfetched local clone (local `dev` at `420e0630` or older, before `git fetch origin`). The audit's own rule applies: read at the right SHA.

**Also corrected:** the entry's UNVERIFIED note said the Darwin-skip location was not found in `start_thoughtmachine.sh`. Main's ruling: the skip lives in **both** `scripts/doctor_checks.py` (the `ss`→`lsof` fallback) and `start_thoughtmachine.sh` (the Darwin tool-check skip). Both pieces are in `f2e8bbb8`.

**Named for the handoff:** `status.md` recorded a SHA correctly; the audit read it against a stale tree. Same class as `diff-without-base-SHA` — a claim whose base is not the base it is about.

**Wave 7 (`ci/fresh-install-smoke-per-os`) proceeds.** Premise confirmed.

## 2026-10-14 — [intent] Six items named by the operator, no home yet (Gen 42)

Filed per operator request: "so I don't rediscover it again." Persist first,
sequence later. None has a ticket.

1. **Sleep tool + async container runs.** One strand. The agent needs a
   sleep primitive and a way to run containers asynchronously without the
   main agent polling. Related: the async-worker pattern is forbidden
   (2026-10-05 ruling); a sleep tool is the primitive that pattern lacked.
   Target: core sprint or its own strand.

2. **Container size/CPU/mem user-facing config.** Phase 3. The workspace
   page should let the user set per-container resource limits. Named, no
   ticket. Related: `design/phase3-resource-configurability`.

3. **Agent-reachable stop/restart on containers.** Read-first needed to
   confirm current state — does the agent's tool surface today have
   stop/restart on the containers it can see? If yes, file as gap; if no,
   file as feature. Not the same as `bug/cross-session-container-reach`.

4. **Red-team the trust boundary against a live machine.** Named by the
   operator, no ticket. Distinct from the security layer's own
   red-teaming (which is sealed); this is a live-machine exercise: give an
   adversarial session a workspace and see what it can actually reach.

5. **Workspace threat-separation model.** Design. A bot workspace vs. a
   jtag workspace vs. a personal-data workspace — the machine should let
   the user declare "this workspace holds X, treat it accordingly." Part
   of the broader threat model, alongside `docs/readme-threat-model`.

6. **Core audit.** Read the core and name what has outgrown its original
   shape. No ticket. Prepares the core sprint.

## 2026-10-14 — [correction] worker_notes: git binary vs git tool (Gen 42)

Corrects an imprecise Infra briefing carried into earlier dispatches.

**Stale claim in briefs:** "git is absent in the worker container" (implying
a worker citing `git show <sha>` is confabulating).

**Refuted:** `git` the *binary* is absent from the worker shell (rc 127),
but the `git_*` *tools* work in the worker's surface. A worker citing
`git show <sha>` is plausible, not a confabulation tell. The original
correction lives in `personal/worker_notes.md`; this is the cross-reference
so a reader of the ticket queue sees it too.

Same class as the WA-1 corollary (mechanism as tool vs. as binary).

## 2026-10-14 — [correction] status.md path in the f2e8bbb8 correction (Gen 42)

The correction above cites "status.md line 17." The file is
`.thoughtmachine/knowledge/project/status.md`, not repo root — there is no
`status.md` at repo root (`git cat_file origin/dev:status.md` → fatal).
Substance is correct; path is loose. Fix-in-place at the next KB pass.

