---
tier: 1
title: Roadmap - milestones and future plans
owner: housekeeping
last_verified: 2026-12-05
verified_against: []
expires_when: never
---

# Roadmap
Milestones and future plans. **Restructured 2026-08-16**: completed phases (Phase 2, Phase 2.5, Tasks 1-4) moved to `archive_arch_b.md`; future-ideas retained.
> **LOST (2026-08-16, S2 incident):** the `V3 ORDER` section (operator priority list) was uncommitted in the working tree at restore time and is not recoverable from git/workspace. The authoritative 1–14 status list survives in `personal/task_tracker.md` → OPERATOR HANDOFF. Please re-supply the section from host-side if available.
## 2026-09-09 — EPOCH PLAN / Mid-Term Design snapshot (archived)

> The main engineer's mid-term design document + 10-phase epoch plan to a stable V3
> foundation ("the goal we had back then", current as of 2026-09-09) is archived VERBATIM at
> **`project/epoch_plan.md`** — do not confuse it with this roadmap's older pre-epoch phase
> tables below. The epoch plan is the authoritative 2026-09-09 sequence (Phases 1-10:
> permission consistency → resource catalog → UI navigation → safe internet → container
> resources → stable release → security P0 → resource workflow → credentials → comm gate/MCP);
> this file's Phase 3-7 tables + Future Ideas below are earlier-era history/ideas. Its
> deferred items are also digestable from `personal/parking_lot.md` (Sections B & C.8).

## Current Status (2026-08-16)
- V3 ORDER section: LOST (see note above); 1–14 status list preserved in task_tracker.md OPERATOR HANDOFF.

**All previously planned phases 1–5 are ✅ COMPLETE.** See `task_tracker.md` for full completion details.

### Remaining Future Work (No Immediate Priority)
- **Phase 6 (Streaming LLM Support):** 📋 Planned
- **Phase 7 (Standalone Agent Extraction):** 📋 Planned
- **Security Layer GUI handler:** SECURITY_PROMPT events published but no dialog listens
- **WebSocket reconnection robustness:** Needs comprehensive testing
- **Docker container pooling image-ID verification:** Pattern documented, needs tests
- **DeepSeek Reasoner tool calling:** XML tool call parsing for non-function-calling models
- **Automatic RAG re-indexing:** No staleness detection; manual update-index only
- **Performance I/O audit:** Session store caching added, full audit pending

## Upcoming Milestones (Ordered by Priority)
> **Superseded (2026-08-16).** Kept for context.

### Phase 3 — GUI Adaptation & Grace-Turn Preservation 🟢 NOW
| Item | Description | Status |
|------|-------------|--------|
| 3.1 | **Preserve grace turn on pause:** When user pauses and current turn finishes, commit turn content to user_history BEFORE yielding pause event. | **Now** |
| 3.2 | **Refine pause-display timing:** Ensure GUI shows "Pausing…" before transition to READY (signal ordering, small delay). | **Now** |
| 3.3 | Verify all stop_reason values (final, error, max_turns_reached, paused, rate_limit, user_interaction) produce correct UI banner and input-box state. | After 3.1–3.2 |
| 3.4 | Remove any remaining GUI branches that reference deleted ExecutionState values (harmless dead code). | After 3.3 |

### Phase 4 — System Message Injection Points Audit 📋
| Item | Description | Status |
|------|-------------|--------|
| 4.1 | Map every location where system/notification messages are injected into user_history (token warnings, turn warnings, errors, summary notification). | Planned |
| 4.2 | Map every location where messages are injected into the live LLM request (like the old pre‑LLM block did). | Planned |
| 4.3 | Define the correct ordering: warnings should appear BEFORE the assistant's response, not after. | Planned |
| 4.4 | Document injection-point roles so future features (KB hints, timeouts) can plug in cleanly. | Planned |

### Phase 5 — Token Counting & Tool Output Truncation Audit 📋
| Item | Description | Status |
|------|-------------|--------|
| 5.1 | Audit per‑tool output truncation (10k chars) — is it still working correctly? | Planned |
| 5.2 | Assess whether we need a total‑across‑tools token cap per turn (not just per‑tool). | Planned |
| 5.3 | Document hybrid token counting: ground truth from LLM usage + tiktoken estimates between calls. | Planned |
| 5.4 | Verify multi‑tool atomicity when LLM calls 3+ tools in one turn via TurnTransaction. | Planned |
| 5.5 | Audit dormant rate‑limit/throttling mechanism — decide to keep, remove, or repurpose for multi‑agent timeouts. | Planned |

### Phase 6 — Streaming LLM Support 📋
| Item | Description | Status |
|------|-------------|--------|
| 6.1 | Replace blocking LLM call with streaming: yield partial thought chunks. | Planned |
| 6.2 | Adapt process_query() generator to stream; keep tool-call boundary intact. | Planned |
| 6.3 | Update controller and GUI to handle incremental output events. | Planned |

### Phase 7 — Standalone Agent Extraction 📋
| Item | Description | Status |
|------|-------------|--------|
| 7.1 | Convert process_query() into a pure function: run(messages, config, tools, stop_event) → Iterator[Event]. | Planned |
| 7.2 | Remove daemon‑thread dependency; support both blocking and async invocation. | Planned |
| 7.3 | Provide backward‑compatible wrapper so the current GUI still works. | Planned |

## Future Ideas

## Future Ideas (Foggy — No Timeline Yet)

| Item | Description |
|------|-------------|
| F1 | **KB query enhancement** — inject system hints (e.g., "split tasks") before user query. Needs injection-point spec from Phase 4. |
| F2 | **Multi‑agent timeouts** — stop agent after time limit using stop_event + stop_reason pattern. |
| F3 | **RequestUserInteraction mid‑turn resume** — replace current abort‑and‑restart with generator.send() protocol. |
| F4 | **Multi‑tool output total‑truncation** — cap sum of tool-result tokens per turn. |
| F5 | **Config‑change UI feedback** — warn user when a setting requires restart (utilize FIELD_CATEGORIES). |
| F6 | **Grace‑turn visibility on pause** — ensure the user always sees the last finished turn's content even after pressing pause. (Partially addressed in 3.1 but may need further GUI work.) |
| F7 | **Interchangeable system prompts in GUI** — allow swapping system prompts on the fly per session/tab, possibly from a library/dropdown. Could leverage Phase 4 injection points. |
| F8 | **Linux analysis tool (privileged read)** — a tool with elevated read access to inspect system state, logs, config files, hardware info, etc. Needs careful security consideration (capability-gated). |
| F9 | **Web research suite** — download videos (yt-dlp), transcribe them (Whisper/stt), scrape & summarize web pages, fetch RSS, etc. A bundle of web-centric tools working in concert. |
| F10 | **Evolution log / agent meta-cognition** — a persistent log of the agent's own evolution (config changes, tool additions, lessons learned) that the agent can query to talk about itself. Like an "agent autobiography" stored in the KB or a special session. |
| F11 | **Multi-agent "circuitry" system** — framework for composing multiple agents with: dedicated tooling per agent, security boundaries, independent sysprompts, and a "circuit" definition (data flow between agents). Think piping agents together like electronic components. |
| F12 | **Multipurpose viewer (lightweight reader + media)** — a unified viewing component in the GUI that can render: plain text, markdown, code with syntax highlighting, images, audio (waveform), video (embedded player), PDF, data tables. Could show tool outputs, analysis results, or user-provided content in context. |
| F13 | **Multi-agent async with thread joining** — pattern where multiple agent instances run concurrently (async) and a "join" operation synchronizes their results. Enables parallel research, divide-and-conquer workflows, ensemble reasoning. Think `Promise.all()` for agents. |
| F14 | **Config change awareness messages** — inject system notifications when the agent's configuration changes mid-session (workspace switched, context window expanded, tools changed). The agent should receive a message like "Your workspace has been changed to X" so it can adapt its behavior accordingly. |
| F15 | **Unify Final / FinalReport / RequestUserInteraction into one tool** — these three tools serve the same fundamental purpose (returning control to the user) with different flavors. Merge them into a single `Response` tool with parameters for finality, reporting, and user interaction needs. Simplifies the tool surface and reduces cognitive load. |
| F16 | **Remove the Thought tool** — `ThoughtTool` is a relic from an early architecture where internal reasoning needed to be explicitly exposed. It has proven useless in practice: the agent's chain-of-thought is already captured in its message stream, and the tool adds no value beyond clutter. Remove it to clean up tool definitions and reduce system prompt token waste. |


## Future Ideas (Foggy — No Timeline Yet)

| Item | Description |
|------|-------------|
| F1 | **KB query enhancement** — inject system hints (e.g., "split tasks") before user query. Needs injection-point spec from Phase 4. |
| F2 | **Multi‑agent timeouts** — stop agent after time limit using stop_event + stop_reason pattern. |
| F3 | **RequestUserInteraction mid‑turn resume** — replace current abort‑and‑restart with generator.send() protocol. |
| F4 | **Multi‑tool output total‑truncation** — cap sum of tool-result tokens per turn. |
| F5 | **Config‑change UI feedback** — warn user when a setting requires restart (utilize FIELD_CATEGORIES). |
| F6 | **Grace‑turn visibility on pause** — ensure the user always sees the last finished turn's content even after pressing pause. (Partially addressed in 3.1 but may need further GUI work.) |
| F7 | **Interchangeable system prompts in GUI** — allow swapping system prompts on the fly per session/tab, possibly from a library/dropdown. Could leverage Phase 4 injection points. |
| F8 | **Linux analysis tool (privileged read)** — a tool with elevated read access to inspect system state, logs, config files, hardware info, etc. Needs careful security consideration (capability-gated). |
| F9 | **Web research suite** — download videos (yt-dlp), transcribe them (Whisper/stt), scrape & summarize web pages, fetch RSS, etc. A bundle of web-centric tools working in concert. |
| F10 | **Evolution log / agent meta-cognition** — a persistent log of the agent's own evolution (config changes, tool additions, lessons learned) that the agent can query to talk about itself. Like an "agent autobiography" stored in the KB or a special session. |
| F11 | **Multi-agent "circuitry" system** — framework for composing multiple agents with: dedicated tooling per agent, security boundaries, independent sysprompts, and a "circuit" definition (data flow between agents). Think piping agents together like electronic components. |
| F12 | **Multipurpose viewer (lightweight reader + media)** — a unified viewing component in the GUI that can render: plain text, markdown, code with syntax highlighting, images, audio (waveform), video (embedded player), PDF, data tables. Could show tool outputs, analysis results, or user-provided content in context. |
| F13 | **Multi-agent async with thread joining** — pattern where multiple agent instances run concurrently (async) and a "join" operation synchronizes their results. Enables parallel research, divide-and-conquer workflows, ensemble reasoning. Think `Promise.all()` for agents. |
| F14 | **Config change awareness messages** — inject system notifications when the agent's configuration changes mid-session (workspace switched, context window expanded, tools changed). The agent should receive a message like "Your workspace has been changed to X" so it can adapt its behavior accordingly. |


## 2026-05-14 — Future Idea: GUI Logging Toggle (Dynamic `TM_LOG_TAGS`)

...

## Future Idea: GUI Logging Toggle (Dynamic `TM_LOG_TAGS`)

**Problem**: `TM_LOG_TAGS` and `TM_LOG_LEVEL` are read at import time — changing them requires restarting the agent. For an active server developer, this is friction.

**Idea**: Add a runtime logging panel / dropdown in the Web UI that:
- Dynamically adjusts which tags are shown on console
- Could write to a settings endpoint that the logging system polls
- Would require modifying `unified.py` to read from a mutable source (settings object or polling env vars) instead of import-time constants

**Why it wasn't done yet**: This is a cross-cutting change to the logging facade itself. The import-time env var approach is simple and works for restart-driven development. A proper GUI toggle needs careful design to avoid perf overhead from polling or callback registration.

## 2026-05-25 — 2026-05-25 — Non-Urgent Items (Parked by Engineering Team...

## 2026-05-25 — Non-Urgent Items (Parked by Engineering Team)

Items with one-line dispositions so they don't clutter active thinking:

| Item | Disposition |
|------|-------------|
| **F17 — Session management bugs** (naming, restore, third-query issue) | Real bugs. Session engineer to investigate with current code, not old assumptions. |
| **F18 — Provider config + defaults for new installs** | Essential before public release. GUI engineer's next task after security prompts. |
| **F19 — Installation (venv, Electron, one-click)** | Defer until provider config works. Then package. |
| **F20 — Drag-and-drop file import** | See detailed design below (appended). GUI engineer side task. Pure frontend + one backend endpoint. |
| **F21 — Scroll-to-latest button when user is scrolled up** | GUI engineer side task. |
| **F22 — Config changes → system messages to LLM** | Core engineer. Tricky — the LLM might overreact. Needs a design doc. |
| **F23 — Test other providers (not just DeepSeek)** | Do during provider config work (F18). |
| **F24 — Delta message updates (not full snapshot each turn)** | GUI engineer optimization. After security prompts. |
| **F25 — Docker: long-running tasks, Dockerfile view in GUI, "ask user" for env changes** | Part of the workspace-centric security model. |
| **F26 — KB: semantic search, central "meta KB" vs workspace KB distinction** | KB engineer. After notebook panel. |
| **F27 — GitInfoTool: add fetch/push operations** | The tool's write ops (commit/init/clone) are good for now. fetch (safe, read-only network) and push (natural pair with commit) were discussed. Pull/merge/rebase rejected due to conflict risk. **Parked — revisit when write-op demand increases.** See KB conversation history. |
| **F28 — WorkerOutputPanel styling ≠ ChatPanel styling** | Two completely separate component trees with separate CSS class systems (`.message-*` vs `.worker-event-*`), different HTML structure, different data models, no shared rendering primitives. Worker panel also lacks Markdown rendering. To unify: extract shared MessageBubble component or map event data to ChatPanel message format. **Parked — cosmetic, not functional.** |

*(Items already in roadmap — not duplicated: live logging toggle F15, streaming Phase 6, sysprompt library F7, async multi-agent F13)*
| **F26 — KB: semantic search, central "meta KB" vs workspace KB distinction** | KB engineer. After notebook panel. |
| **F27 — GitInfoTool: add fetch/push operations** | The tool's write ops (commit/init/clone) are good for now. fetch (safe, read-only network) and push (natural pair with commit) were discussed. Pull/merge/rebase rejected due to conflict risk. **Parked — revisit when write-op demand increases.** See KB conversation history. |
| **F28 — WorkerOutputPanel styling ≠ ChatPanel styling** | Two completely separate component trees with separate CSS class systems (`.message-*` vs `.worker-event-*`), different HTML structure, different data models, no shared rendering primitives. Worker panel also lacks Markdown rendering. To unify: extract shared MessageBubble component or map event data to ChatPanel message format. **Parked — cosmetic, not functional.** |

*(Items already in roadmap — not duplicated: live logging toggle F15, streaming Phase 6, sysprompt library F7, async multi-agent F13)*
| **F26 — KB: semantic search, central "meta KB" vs workspace KB distinction** | KB engineer. After notebook panel. |
| **F27 — GitInfoTool: add fetch/push operations** | The tool's write ops (commit/init/clone) are good for now. fetch (safe, read-only network) and push (natural pair with commit) were discussed. Pull/merge/rebase rejected due to conflict risk. **Parked — revisit when write-op demand increases.** See KB conversation history. |
| **F28 — WorkerOutputPanel styling ≠ ChatPanel styling** | Two completely separate component trees with separate CSS class systems (`.message-*` vs `.worker-event-*`), different HTML structure, different data models, no shared rendering primitives. Worker panel also lacks Markdown rendering. To unify: extract shared MessageBubble component or map event data to ChatPanel message format. **Parked — cosmetic, not functional.** |

*(Items already in roadmap — not duplicated: live logging toggle F15, streaming Phase 6, sysprompt library F7, async multi-agent F13)*

## 2026-05-25 — F20 Design Detail: Drag-and-Drop File Import

**Implementation sketch:**

1. **Frontend:**
   - Add `onDrop` / `onDragOver` handlers to the chat area (or a dedicated drop zone).
   - Extract `File` objects from the drop event, create `FormData`, `POST` to a new backend endpoint.
   
2. **Backend:**
   - `POST /api/workspace/upload` — receives the file, sanitises the filename (no path traversal), writes to the current session's workspace folder.
   - Emit `workspace_changed` so the file browser refreshes.

3. **Security:**
   - Same‑origin check, token validation, file size cap (e.g. 50 MB).

4. **UX:**
   - Dashed border / highlight appears when a file is dragged over the agent area.

## 2026-05-28 — Feature Ideas (Rough — added 2026-05-28)

### 1. GUI-swit...

## Feature Ideas (Rough — added 2026-05-28)

### 1. GUI-switchable logging with tag selection
Add a panel in the web UI that lets users:
- Enable/disable logging in real time
- Select which specific logging tags/levels are active (e.g., debug, info, tool_calls, sessions, errors)
- Ideally backed by a dynamic log-filtering mechanism on the Python side so the agent can also toggle it

### 2. Workspace size viewer / bloat monitor
A small panel or status-bar widget that shows:
- Total workspace directory size
- File count and size breakdown by category (e.g., `.py`, logs, temp files, `.git`)
- A warning indicator when something grows unexpectedly (bloat creeping in)
- Maybe a "largest files" listing

### 3. ShowFileToUser tool → dedicated GUI panel
A new agent tool (e.g. `ShowFileToUser`) that:
- Takes a file path
- Opens/displays the file content in a special GUI panel in the web UI
- Allows the user to view, scroll, and maybe copy content
- The panel could be a dedicated "viewer" tab separate from the chat
- Useful for the agent to show results without blowing up the context with file content

## 2026-06-03 — Session Gossip Protocol (Idea)

**Origin**: Config audit ...

## Session Gossip Protocol (Idea)

**Origin**: Config audit discussion, 2025

**Concept**: Enable sessions (agent working threads) to "gossip" with each other — sharing relevant information autonomously without requiring the user to manually bridge them.

**Proposed workflow**:
1. User puts the system into a "safe position" (checkpoint)
2. Agents gossip/shared relevant context across sessions
3. Each agent can only continue work after the user reviews what it plans to do next

**Known challenges**:
- Security and access control (which sessions can talk to which?)
- Information leakage prevention
- User consent/permission at each step
- Serialization of partial work state
- Consensus/voting mechanisms if sessions disagree

**Status**: Idea only — no implementation planned yet. Requires careful security design before any prototyping.

## 2026-06-04 — Future: Logging flags available in GUI with hot-switch to...

## 2026-06-04 — **Hot-swappable system prompts** (feature idea):
- ConfigPan...

**Hot-swappable system prompts** (feature idea):
- ConfigPanel.jsx already has a sysprompt field but it's currently a dummy/placeholder
- Need: ability to browse files from `~/.thoughtmachine/`, load a chosen prompt file
- Need: core function to swap the active system prompt at runtime
- Don't implement yet, just record the idea
- See also: DirectoryBrowser component in ConfigPanel.jsx (the file browsing pattern already exists)

## 2026-06-04 — 2026-06-05 — Ask-prompts need more expressiveness

The pe...

## 2026-06-05 — Ask-prompts need more expressiveness

The permission/security ask-prompts (shown when a tool requires user approval) are currently too terse. Users need clearer explanations of what the tool will do, what data it accesses, and what the implications are.

**Planned action:** Revamp the security prompt UI (SecurityDialog.jsx) and the underlying prompt construction to be more descriptive and user-friendly.

**Status:** TODO — planned for near-term work.


## 2026-06-05 — 2026-06-05 — **ThoughtHub — The ThoughtMachine Network** ...

## 2026-06-05 — **ThoughtHub — The ThoughtMachine Network** (Major New Direction — design phase)

### Vision
A web server ("ThoughtHub") that allows multiple ThoughtMachine instances to communicate securely. Users host their own hubs (personal, team, or public). Each TM instance gets an **identifier** and can exchange messages with other TMs via a hub.

### Core Architecture
- **ThoughtHub server**: A lightweight, secure message relay with authentication, rate-limiting, trust scoring, and message queuing (like a TM-focused mail server).
- **TM Tool: `send_tm_message`**: A new agent tool that lets TM send/receive messages to/from hubs.
- **TM Tool: `receive_tm_messages`**: Poll a hub for incoming messages, TM processes them (spam/malicious filter, triage, respond).
- **Message envelopes**: Every message is signed (ed25519?) with the sender's TM identity.

### Trust & Reputation System (Key Innovation)
- Each TM starts with **low trust**: limited messages per day, messages are queued for review.
- **Good behaviour is rewarded**: Legit bug reports, useful contributions → trust score rises → higher message limits, direct commit access, etc.
- The "hub owner's TM" reviews incoming mail triaged by priority and trust level — spam/low-trust goes to sandbox, known reporters get through.
- Identities gain reputation that can be shared across hubs (like a web of trust).

### Security Principles
- All communication over TLS.
- Message signing + optional encryption (content hidden from hub, only visible to recipient TM).
- Hubs run in restricted environments — configurable policies per sender identity.
- Sandboxed message processing: TM never executes code from messages without explicit user review.
- Rate limiting per identity, per hub.
- DDoS protection at hub level.
- The hub itself has minimal attack surface — it's a relay, not an execution engine.

### Use Cases (in order of ambition)

1. **Bug Report Mailbox**: Friends run TM → send bug report to hub → your TM reviews, triages, possibly auto-fixes, replies with a download link or patch. Trust grows over time.

2. **Team Project Hub**: Team members host a shared hub. Policy: "all machines here are friends." Shared git access, cross-TM task assignment, collaborative debugging.

3. **Open Source Contribution Gateway**: Strangers can file issues/suggestions via TM→hub→your TM. Low trust initially, but good contributions unlock faster response, direct PR ability, etc.

4. **The ThoughtMachine Network**: Multiple hubs federated. TMs can discover each other, share tools, share prompts, share lessons learned across a decentralized network.

### Implementation Phases (Suggested)

| Phase | What | Scope |
|---|---|---|
| **P0** | Prototype hub: basic relay, one identity, no trust system | ~1 week |
| **P1** | Identity system + message signing | +1 week |
| **P2** | Trust scoring + rate limiting | +1 week |
| **P3** | `send_tm_message` + `receive_tm_messages` tools | +1 week |
| **P4** | Hub federation (TMs discover each other across hubs) | +2 weeks |
| **P5** | Web UI for hub management | +1 week |

### Open Questions (for later design)
- Should the hub store messages at all, or just route? (Store-and-forward seems right for async.)
- How do we handle identity revocation? (Lost key = lost identity? Key rotation?)
- Should the hub be a new standalone binary or a plugin to the existing TM server?
- How to handle "merge requests" — can a remote TM propose code changes via hub?
- What's the trust bootstrap for a new identity? (Proof-of-work? Reputation delegation from a known identity?)

### Status
🟡 DESIGN — Rough vision written down. Not started.



## 2026-06-05 — 2026-06-06 — Workspace Panel (Feature Idea)

A slide-in p...

## 2026-06-06 — Workspace Panel (Feature Idea)

A slide-in panel (similar to VS Code's sidebar) that gives the user full visibility into the workspace they're operating in:

- **Workers** — list of worker processes running in the workspace, their status, lifecycle controls
- **Container privileges** — a dashboard showing what permissions/access the current container has (filesystem, network, docker socket, etc.)
- **Knowledge Base browser** — a browsable view of the knowledge base, laid out like a "book" with sections, chapters, and search — letting the user flip through architecture docs, bug logs, lessons learned, etc. in a readable, non-linear way
- **Session context** — current session metadata, token usage, attached files, active config
- **Environment info** — OS, runtime versions, environment variables

## 2026-07-01 — 2026-07-02 — Master Vault: Future Plans

### 1. Workspace...

## 2026-07-02 — Master Vault: Future Plans

### 1. Workspace Config Panel 🟡 HIGH
- GUI panel for managing workspaces (create, delete, switch, configure)
- Backend workspace CRUD API exists, frontend panel needed

### 2. Docker Containers 🟡 HIGH
- Container persistence / resurrection across restarts
- Container health monitoring with auto-restart
- Container snapshots and rollback
- Per-worker container isolation

### 3. Permissions / Security 🟡 HIGH
- Security defaults: deny-all with explicit allow
- Granular tool-level permissions for workers
- Permission presets (e.g., "safe coder", "file reader", "admin")
- Audit logging for permission grants/denials

### 4. MCP Integration 🟢 MEDIUM
- Model Context Protocol server integration
- Allow agents/workers to use MCP tools from configured servers
- MCP server management UI

### 5. Agent Capabilities 🟢 MEDIUM
- Multi-agent collaboration (agents spawning sub-agents)
- Agent memory/persistence improvement
- Agent tool-use planning and optimization
- Agent personas (system prompt profiles)

### 6. Advanced Logging 🟢 MEDIUM
- Dynamic log tag toggling from GUI
- Centralized log viewer in frontend
- Log search and filtering
- Log export

### 7. Config Distribution 🟢 MEDIUM
- Sync/merge configs across machines
- Config versioning and rollback
- Shared team configurations

### 8. Multi-Session Visibility 🟢 MEDIUM
- View all sessions across all workspaces
- Cross-session search and compare
- Session templates

### 9. Installer / First-Run Experience 🟢 LOW
- One-click installer for Windows/Mac/Linux
- First-run wizard: provider key setup, workspace init, guided tour
- Auto-update mechanism

## Archived
Completed phases → `archive_arch_b.md` (`## SOURCE: roadmap.md — completed phases`).

## 2026-11-09 — - **C13: Persistent Container Timeout Self-Healing.** **Open...

- **C13: Persistent Container Timeout Self-Healing.** **Open** (filed by operator ruling, Gen 61 dispatch 6).
  `ResourceContainerManager.exec` has three outcomes: success; timeout (`container.kill()`,
  deliberately NOT remove, then `TimeoutError`); and interrupted (returned payload, container
  untouched). The timeout path leaves a **killed-but-retained** container: `_container_id()`
  resolves it by label, so every later git command on that workspace targets a dead container and
  fails until someone intervenes. Deliberately NOT fixed in C11-prime — the two green tests
  `tests/test_resource_container_exec_timeout_survival.py` (`assert container.removed == []`) and
  `..._recovery.py` pin "survive the timeout, do not delete", and rebuilding the git sandbox on a
  timeout risks uncommitted work. **Ruling in force:** Option A (status quo + explicit payload
  reporting `container_killed=False` / `container_removed=False`) — do **not** self-heal via
  `ensure_container()` without a dedicated design pass. Open design questions for that pass: who
  owns sandbox recreation, can uncommitted work be detected/preserved before teardown, and should
  a timeout instead be surfaced to the model as a retryable condition.
  Filed in `.thoughtmachine/knowledge/project/PRIORITIES.md` (the tracked work queue, distinct from
  `roadmap`): append there, never rename it to `vision_ledger.md`.

## KB schema proposal: evidence classes, supersession, budget (DRAFT, unratified)

**STATUS: DRAFT — awaiting operator ratification. Drafted 2026-12-12.** No code exists for the v1 remainder, v2 or v3; this section is the spec those commits implement. It is sliced so each piece lands as its own reviewable change: **v1** evidence classes, **v2** supersession, **v3** budget. The "reported root" half of v1 is **ALREADY SHIPPED** in commit `fcf5e70a` (branch `feat/kb-root-worktree-headers`) as `tools/knowledge_base.py` → `_annotate_root` (`tools/knowledge_base.py:648` on that branch): the single choke point every payload passes through, so no mode can omit which copy of the KB it read. v1's remaining work is therefore evidence classes only. This section's own record is class `plan` (intent, not fact); its individual claims carry inline tags.

### Why
- [MEASURED] `mode=search` has no output cap. `_mode_search` (`tools/knowledge_base.py:1002`) accumulates every matching line plus a 2-line window and returns the whole join; `max_tokens` is consulted only in read mode (`tools/knowledge_base.py:1357`, `:1372`). One search for a common word cost ~54k tokens in a live session.
- [MEASURED] The same KB file was 68,026 bytes / 526 lines in the main checkout and 62,061 bytes / 514 lines inside a linked worktree at the same moment, so every size claim had to name its copy. This is what `fcf5e70a` fixes.
- [TOLD] An external audit measured the KB at 7.6x its useful size.
- [TOLD] The audit's three structural findings: no supersession (prose repairs prose, so a correction and the thing it corrects both survive and are read as peers); no budget enforcement (append is unbounded); no evidence classes (a verified measurement and a guess are typographically identical).
- [MEASURED] In this same seat, agent discipline alone did not stop expensive reads: the read-cost rules had to be written into the KB itself and committed before they held. Therefore this schema is enforced **by the tool**, not by discipline.

### Record grammar
Every appended entry becomes a record. The tool keeps emitting its timestamp header as the entry's first line, unchanged. Record fields live on the line **immediately below** that header, as one HTML comment: an HTML comment is invisible in rendered markdown, diffable line-by-line, greppable, and cannot be mistaken for prose.

```
### 2026-12-12 14:32 UTC — title the caller supplied
<!-- kb id=2026-12-12T1432-b7k2 class=measured source=tools/knowledge_base.py:1002 -->
[MEASURED] body text ...
```

- `id` = `YYYY-MM-DDThhmm-<4 lowercase base36 chars>`, generated by the tool, never supplied by the caller, unique within the file. `append` refuses a duplicate id in the same file.
- Keys are `k=v`, space-separated, single line, no quoting; values contain no spaces. An unknown key or a malformed comment is a **refusal**, not a warning (fail closed).
- `class=` is one of `measured|told|inferred|plan` (v1). `source=`, `rests_on=`, `supersedes=`, `superseded_by=`, `void=` appear only as specified below; an absent key means "not set", never "empty".
- The class also appears exactly once as a literal `[MEASURED]`-style token at the start of the body, so a human reading raw markdown and a bare `grep` see it without the tool. Comment and token are two renderings of one value; if they disagree, `append` refuses.
- An entry with no `<!-- kb ... -->` line is **LEGACY**: class UNKNOWN, not addressable by id, counted as debt by `health`. Legacy is not an error — it is unprovenanced.

### v1 — evidence classes
Closed vocabulary, exactly one class per entry:
- `[MEASURED]` — the tool or a command actually produced it. `source=` is mandatory and must name a command (`source=cmd:pytest-k-kb`) or a `file:line`. Refused without it.
- `[TOLD]` — a human or another agent asserted it; unverified. `source=` optional (who said it), `rests_on` meaningless.
- `[INFERRED]` — a conclusion. `rests_on=` is mandatory and names the ids, `file:line`s or measurements it rests on. Refused without it.
- `[PLAN]` — intent. Never a fact; readers render it as `[PLAN]` and `health` excludes plan entries from staleness and from the `[TOLD]` aging report.

Enforcement: `append` REFUSES an entry whose body carries zero class tokens or more than one (any spelling of the four tokens counts, anywhere in the body). Mixed-class entries must be split into one entry per claim, or sub-claims must be stated as prose without brackets. `read`, `summary` and `search` render the class token on the entry's header line. `health` reports, per file, the count and byte share of untagged legacy entries as **debt**, and lists `[TOLD]` entries older than N days as **unverified**. `update` refuses to change a class on an existing entry; a re-class is a new entry that supersedes the old one (v2).

Migration: legacy entries are tagged per file, opt-in, by a human or an agent reading that file — never by blanket guesswork and never by a script that assumes "old prose is `[TOLD]`". Every class is a claim about provenance; the tool did not witness the provenance of legacy prose, so the honest default is **UNKNOWN/untagged debt**, not a downgraded label. Blanket-labelling is not acceptable because it converts an honest "we do not know" into a false assertion of who said it, which is exactly the failure class the schema exists to remove. Untagged entries keep reading exactly as today; only the debt number rises.

Acceptance criteria (each a test):
- `append` with no class token returns a refusal naming the vocabulary; the target file's bytes are unchanged.
- `append` with two different class tokens returns a refusal; bytes unchanged.
- `append` with `class=measured` and no `source=`, or `class=inferred` with no `rests_on=`, is refused.
- `append` with `class=measured source=...` succeeds; `read`, `summary` and `search` each show the token for that entry.
- `append` with comment and body token disagreeing is refused.
- `append` with an unknown comment key, or a duplicate id, is refused.
- `health` on a file with untagged entries reports a non-zero debt count naming the file; on a fully tagged file it reports zero.
- `health` lists a `[TOLD]` entry older than N days, and does not list a `[PLAN]` entry of the same age.

### v2 — supersession
Entry states: **ACTIVE** (default), **SUPERSEDED-BY `<id>`** (`superseded_by=<id>` in the comment), **VOID** (`void=1` plus a mandatory one-line reason in the body's first line: believed wrong, no replacement). Nothing is ever deleted; no body is rewritten.

`append` takes an optional `supersedes=<id>[,<id>...]` list. For each target it: resolves the id within the same file, rewrites the target's comment to add `superseded_by=<new id>`, and writes both entries in one atomic write (new entry + rewritten headers, or nothing). It REFUSES when: the target id does not exist (dangling); the target already carries `superseded_by=<some other id>` (double-supersession is a conflict requiring a human `update`, never an automatic override); the target is the entry being written (self-supersession); or the target lives in a different file. Cross-file supersession is a declared v2 non-goal — file-scoped ids stay file-scoped. Superseding a VOID entry is allowed: the new entry explains the correction, the tombstone stays.

Readers (`read`, `summary`, `search`) HIDE SUPERSEDED-BY and VOID entries by default and print a footer stating how many were hidden and how to see them: `(2 superseded, 1 void hidden; pass include_superseded=true to show them.)`. `include_superseded=true` shows them fully, in place, with their state. `health` reports, per file: supersession chains (depth > 1), dangling `superseded_by` targets, cycles (reachable only from hand-edited markdown), and the count of ACTIVE / SUPERSEDED / VOID / LEGACY entries.

Acceptance criteria:
- `append` with `supersedes=<existing>` writes the new entry and the target's `superseded_by=<new>` together; a forced write failure leaves both files byte-identical to before.
- `append` superseding an unknown id is refused, and the refusal prints the id.
- `append` superseding an already-superseded entry is refused and names the conflicting `superseded_by` id.
- `read`/`summary`/`search` omit superseded and void entries and print a footer whose counts equal the number of omitted entries.
- `include_superseded=true` returns them and the footer disappears.
- No code path deletes an entry; asserted by byte-diff before/after a full supersede-and-read cycle.
- `health` detects a hand-written cycle without looping forever or raising.

### v3 — budget
Per-file byte ceiling enforced **at append time**: the ceiling is the file's entry in `scripts/kb_size_baseline.json`; a file with no entry is capped at 16,384 bytes - the pinned `free_bytes`, or `KB_MAX_NEW_FILE_BYTES` (`tools/kb_size_ratchet.py:50`, the same number) when it pins none. `append` measures `current_bytes + len(new_entry_utf8)` before writing and REFUSES when it would exceed the ceiling. The refusal names three numbers/facts: the measured current size, the ceiling, and the two legal exits — **supersede** (replace an entry instead of adding one) or **archive** (`mode=archive` moves the old entries to `_archive/`). No third exit; there is no override flag on `append`.

`search` must honour `max_tokens` (default 8000), cap the number of match groups (default 40), and ALWAYS print `showing N of M match groups` (and `showing N of M files`) even when nothing was truncated — truncation is loud, never silent. When capped, the trailer also names the narrowings that work: a tighter `query`, a single `section`, or `mode=read section="..."`.

Ratchet interaction: `scripts/kb_size_baseline.json` is **authoritative**. The append-time ceiling is that same number read from the same file — not a second constant, so the two can never disagree. The ratchet in `tools/kb_size_ratchet.py` stays the out-of-band gate that catches growth the tool cannot see (hand edits, merges); the append-time refusal is the in-band gate that stops the growth from happening at all. A human raise of the ceiling is the single review point, and it is a ratchet `bless` (a named, logged raise), not a config edit.

Acceptance criteria:
- `append` that would exceed the ceiling is refused, the refusal contains the measured size and the ceiling, and the file's bytes are unchanged.
- `append` that lands exactly on the ceiling succeeds; one byte over is refused.
- A file with no baseline entry is capped at 16,384: the pinned `free_bytes`, or `KB_MAX_NEW_FILE_BYTES` when it pins none.
- `archive` after a refusal makes the same append succeed.
- `search` on a query with 200 matches returns at most 40 groups and prints `showing 40 of 200`.
- `search` with an explicit `max_tokens` never exceeds it, and still prints the `showing N of M` trailer.
- The append-time ceiling and the ratchet ceiling read from one source; a test asserts the refusal threshold equals the baseline value.

### Rejected design (recorded so it is not re-litigated)
- **A free-text `root=` parameter on the KB tool.** Rejected: the only containment check on that path is `_assert_inside_kb` (`tools/knowledge_base.py:741`), which is self-relative — it constrains the *domain name* within whatever root it was handed, not the root itself. A caller-chosen root would therefore let an agent read AND write `~/.thoughtmachine`, i.e. the vault. The root stays resolved by the tool from the registered workspace, never from a parameter.
- **Storing the KB as JSON instead of human-diffable plaintext markdown.** Rejected: JSON makes every edit a whole-document rewrite, so two concurrent appends conflict on the entire file and a one-entry change produces an unreviewable diff. The KB is also read outside the tool — by `grep`, by `scripts/kb_audit.py`, `scripts/kb_split_md.py`, `scripts/check_kb_staleness.sh`, and by agents reading raw files — all of which assume `.md`. Plaintext wins: per-entry diffs, no parser needed to read it, and the tool is an enforcer rather than a gatekeeper.

### Open questions for the operator
1. What is **N** in "`[TOLD]` older than N days"? One global constant, or per tier (tier 1 in-place-edit files aging faster than tier 0 history)?
2. Do SUPERSEDED-BY / VOID entries count against the byte ceiling? Counting them keeps the ceiling a disk fact; excluding them prices the ceiling against active content only, but requires per-entry byte attribution.
3. Do `[PLAN]` entries belong in `roadmap.md` at all, or in a separate ledger keyed by the same ids (so `health` can age intent separately from fact)?
4. Does v1 migration freeze the audit's current debt count as an accepted baseline, or must debt reach zero before v2 lands?

## 2026-12-26 — the staleness boundary is a calendar DATE (recorded; FIXED 2026-12-27 — see the note below)

[MEASURED] `tools/kb_schema.py::staleness()` is the one comparison site: it reads the doc's `last_verified` date, asks git for tracked files changed since that day (`git log --since=<YYYY-MM-DD> --name-only --pretty=format:`), and intersects that set with `verified_against`. Callers: `scripts/verify_kb_alive.py::classify` (the staleness gate), `scripts/kb_audit.py::_one_path_verdict`, `tools/knowledge_base.py` (badge, health, tree).
[MEASURED] 2026-12-26, measured against the real function: a doc stamped `last_verified: 2026-12-26` measures FRESH even when a watched path changed earlier the same day, because git's `--since=<date>` is inclusive of that named day. So a re-verified doc passes on the day it is written and the verdict can only flip to stale after the calendar day rolls over — the finding is a clock artefact, not a content judgement.
[PLAN] Replace the date-granular comparison with a content-granular one: at verify time, record the identity of what was verified — a sha256 per `verified_against` entry (the pattern `scripts/check_kb_staleness.sh` already uses for the handoff manifest), or the commit sha in the front matter — so staleness stops depending on a calendar day, on git's `--since` inclusivity, and on the clock of whichever machine runs the gate. Not scheduled, no code changed: the current date comparison measures fresh today.
[MEASURED] 2026-12-27 — that PLAN is EXECUTED as a content-addressed rule (PR #905): a doc may carry `verified_blobs`, one `<path>=<blob-sha1>` per `verified_against` entry (sha1 over `blob <len>\0` plus the file's bytes), and a matching blob makes the doc FRESH regardless of dates. `tools/knowledge_base.py` `mode=verify` now stamps them for every entry it can hash (lane `chore/kb-verify-stamps-blobs`); a doc with no `verified_blobs` stays date-covered, which is the case the two [MEASURED] lines above measure.

## 2026-12-26 — which KB check is authoritative (RULED)

[MEASURED] The two KB checks disagree because they measure different populations. `scripts/verify_kb_alive.py` is tracked-only (`git ls-files`: 59 documents on 2026-12-26), consults no `tier`, and tolerates a registered stale doc as an advisory: it reported fresh=36 stale=17 expired=0 unknown=6, rc=0. `scripts/kb_audit.py --strict` walks the KB root ON DISK (untracked documents included, 71 untiered) and its stale section is tier-2 only by construction: it reported 11 stale plus one enforced size-ratchet finding, rc=1. The 6-document delta is exactly the tier-1 registered set (CI_PROCESS, MANDATORY_STOP, ORCHESTRATOR_GUIDE, architecture_invariants, security_architecture, tool_categories).
[MEASURED] That single enforced finding was on `personal/task_tracker.md` (66255 bytes against a 65012 ceiling) — a document that was untracked on dev and therefore absent from any clean clone. So `kb_audit --strict` cannot be the CI authority: its red set lives only in a working copy and its green set only in CI, and wiring it into contract-gate would produce a gate that is green on the runner and red on every developer machine.
[RULED] 2026-12-26 (operator): `scripts/verify_kb_alive.py` is the ONE CI authority for KB staleness. `scripts/kb_audit.py` stays a LOCAL audit tool and is deliberately NOT wired into contract-gate.
[PLAN] Give `scripts/kb_audit.py` a `--tracked-only` population flag that resolves the KB population through `git ls-files`, as `verify_kb_alive.py` already does, so a local audit and the CI gate can be compared like for like; until then a local `--strict` run is not comparable to CI and a finding on an untracked document is not a gate finding.
[MEASURED] verify_kb_alive's unknown population went 6 -> 7 and its tracked-document population 59 -> 60 the day `personal/task_tracker.md` became tracked (#888, 2026-12-26): a tracked doc with no front-matter `last_verified`/`verified_against` counts as UNKNOWN, never as fresh.
