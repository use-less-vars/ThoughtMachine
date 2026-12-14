---
tier: 1
title: Development guides - coding conventions and workflows
owner: housekeeping
last_verified: 2026-12-05
verified_against:
  - tools/file_editor.py
expires_when: never
---

# Development Guides
Coding conventions and workflows. **Restructured 2026-08-16**: stale/superseded guides moved to `archive_arch_b.md`; active guides kept here.
> **LOST (2026-08-16, S2 incident):** the `DURABLE MEMORY REQUIREMENT` section (operator mandate) was uncommitted in the working tree at restore time and is not recoverable from git/workspace. Essence survives in `personal/task_tracker.md` → OPERATOR HANDOFF (durable files DECISIONS.md / BACKLOG.md / ROADMAP.md in repo root, every item statused: done / in progress / decided / deferred / superseded / needs verification; KB kept in sync). Please re-supply the section from host-side if available.
## Current Status (2026-08-16)
- DURABLE MEMORY REQUIREMENT section: LOST (see note above); essence preserved in task_tracker.md OPERATOR HANDOFF.
- Active guides kept: Logging API, DockerCodeRunner (status note added), FileEditor usage, permission toggles, test infrastructure, worker tool rules, event checklist, cross-session worker panel, 10 Sacred Rules, second-instance port, install & run scripts, serve-frontend flag.
## Archived
Stale guides → `archive_arch_b.md` (`## SOURCE: development_guides.md — archived (stale/superseded)`).
## Logging API Reference

*(Migrated from docs/logging_manual.md — Last validated: 2026-05-22)*

### Adding a Log Statement
```python
from agent.logging import log

log(level: str | LogLevel, tag: str, message: str, data: dict = None)
```

| Parameter | Description | Example |
|-----------|-------------|---------|
| `level` | `"DEBUG"`, `"INFO"`, `"WARNING"`, `"ERROR"` | `"DEBUG"` |
| `tag` | Hierarchical component name (area.component) | `"tools.file_editor"` |
| `message` | Human-readable description | `"Writing file"` |
| `data` | Optional dict (auto‑truncated) | `{"path": p, "size": n}` |

Example:
```python
log("DEBUG", "core.pruning", "Pruning context", {"kept": 5, "removed": 2})
```

### Console Output Format
Every console line includes an `[HH:MM:SS]` timestamp:
```
[14:23:01] DEBUG    [core.pruning] Pruning context | {"kept": 5, "removed": 2}
[14:23:02] INFO     [server.config] Config loaded
[14:23:05] WARNING  [llm.stepfun] Rate limit approaching
```

### Tag Naming Convention
Use `area.component`. Components are organized as:

| Area | Components |
|------|------------|
| `core` | session, pruning, config, controller, context_builder, turn_transaction, token_counter |
| `tools` | file_editor, docker_code_runner, docker_executor (container, policy, build), search |
| `llm` | anthropic, openai, stepfun |
| `server` | config, bridge |
| `ui` | presenter, output_panel, events |
| `session` | history_provider, context_builder |

### Console Output Control
| Variable | Effect | Default |
|----------|--------|---------|
| `TM_LOG_LEVEL` | Minimum console level | `INFO` |
| `TM_LOG_TAGS` | Comma‑separated tags to show (empty = only WARNING+) | _(empty)_ |
| `DEBUG_<COMP>` | Legacy flag for a single component | – |
| `THOUGHTMACHINE_DEBUG=1` | Firehose (all debug) – use sparingly | – |

**Filtering logic:**
1. If `TM_LOG_TAGS` is empty → only WARNING, ERROR, CRITICAL shown
2. If `TM_LOG_TAGS` is set → matching tags shown at `>= TM_LOG_LEVEL`
3. Wildcard: `server.*` matches `server.config`, `server.bridge`, etc.
4. Per‑component `DEBUG_*` env vars override everything
5. Runtime `set_log_tags()` / `set_log_level()` override env vars at runtime

**Workflow examples:**
```bash
# See everything in the server layer (INFO + DEBUG)
export TM_LOG_TAGS=server.*

# Focus: only server config + bridge + controller lifecycle
export TM_LOG_TAGS=server.*,core.controller

# Firehose: everything at DEBUG (warning: very verbose!)
export THOUGHTMACHINE_DEBUG=1

# Quick single-component debug (legacy)
export DEBUG_EVENTBUS=1

# Back to quiet
unset TM_LOG_LEVEL TM_LOG_TAGS THOUGHTMACHINE_DEBUG
```

### Runtime API
These functions change filtering at runtime without restarting:

```python
from agent.logging import set_log_level, set_log_tags, show_log_config

set_log_level("DEBUG")                              # string form
set_log_level("INFO")                                # back to normal

set_log_tags("core.*,tools.file_editor")             # string (comma-separated)
set_log_tags(["core.session", "llm.stepfun"])         # list
set_log_tags("*")                                     # firehose (all tags)
set_log_tags("")                                      # back to default (WARNING+ only)

config = show_log_config()   # returns dict: log_level, log_tags, truncation, env_vars
```

### File Logging (JSONL)
| Variable | Effect | Default |
|----------|--------|---------|
| `TM_LOG_FILE_LEVEL` | Minimum level written to JSONL file | `DEBUG` |
| `TM_LOG_DIR_MAX_MB` | Hard limit on total log directory size (0 = unlimited) | `50` |

All logs written to `logs/agent_<session_id>.jsonl`. Rotation: 10 MB, 5 backups.
Total directory size capped at `TM_LOG_DIR_MAX_MB` — oldest files deleted when exceeded.

### Truncation (Prevents Bloat)
| Variable | Default | Applies To |
|----------|---------|------------|
| `TM_DEBUG_TRUNCATE_LENGTH` | 100 | Generic debug messages, dump_messages preview |
| `TM_TOOL_ARGUMENTS_TRUNCATE` | 100 | Tool call arguments |
| `TM_TOOL_RESULT_TRUNCATE` | 100 | Tool call results |
| `TM_RAW_RESPONSE_TRUNCATE` | 100 | Raw LLM responses |
| `TM_CONSOLE_DATA_TRUNCATE` | 200 | Structured data printed to console |
| `TM_CONVERSATION_CONTENT_TRUNCATE` | 10000 | Conversation messages in JSONL |
| `TM_DOCKER_OUTPUT_TRUNCATE` | 10000 | Docker sandbox output |

> **Note:** JSONL files receive data truncated once by type‑specific limits; console applies an additional truncation pass for readability.

### Best Practices
- Use **DEBUG** for temporary instrumentation – it won't spam unless explicitly enabled.
- Use **INFO** for normal noteworthy events.
- Choose a **specific tag** (e.g., `"tools.my_new_tool"`).
- Provide a **data dict** even for minimal context.
- Use `set_log_tags()` and `set_log_level()` during development to toggle filters.
- Use `show_log_config()` in diagnostic output or `/debug` endpoints.

## DockerCodeRunner Usage
> **STATUS NOTE (2026-08-16)**: DockerCodeRunner is LIVE in current code — tools/docker_code_runner.py; agent/core/tool_executor.py:267; infra/container_manager.py:97. Older guide kept for reference.

*(Migrated from docs/docker_usage.md — Last validated: 2026-05-05)*

### Overview
`DockerCodeRunner` executes shell commands inside a secure, isolated Docker container. Designed for speed and agent-friendliness — especially for runtime `pip install` without rebuilding the image.

### Key Capabilities
- Run any shell command (bash, python, pip, etc.)
- Runtime `pip install --user` — install packages on the fly (seconds, not minutes)
- Persistent container — reused across sequential calls (up to idle timeout, default 600s)
- Network on demand — controlled by JSON policy file (default: no network)
- Writable home directory — `/home/agent` is a tmpfs mount (when `writable_home: true`)
- Read-only root filesystem — system directories cannot be modified

### Security Model
| Feature | Default | Policy-controlled |
|---------|---------|-------------------|
| Network | none | bridge if `docker_network_allowed: true` |
| Home directory | read-only | writable tmpfs if `writable_home: true` |
| Root access | none (user agent) | root not available |
| Capabilities | all dropped (`cap_drop=["ALL"]`) | – |
| Workspace mount | `/workspace` (read-write) | always mounted |

### Security Policy File
Read from `~/.thoughtmachine/security_policy.json` (NOT inside workspace — user-controlled):
```json
{
  "/home/jojo/PycharmProjects/*": {
    "docker_network_allowed": true,
    "writable_home": true
  },
  "default": {
    "docker_network_allowed": false,
    "writable_home": false
  }
}
```
Path patterns support `*` globs. First matching pattern applies; fallback to "default".

### Container Lifecycle
- Deterministic name: `agent-exec-{sha256(workspace_path)[:12]}`
- Reused across calls within same workspace
- Idle timeout (default 600s, configurable)
- State persistence (pip packages) survives only within idle timeout
- Image rebuilt only when `build=True`

### Installing Packages at Runtime
Inside a container with `writable_home: true`:
```python
# First call — install
DockerCodeRunner(command="pip install --user colorama")

# Second call — use
DockerCodeRunner(command="python3 -c 'import colorama; print(colorama.__version__)'")
```
Package goes to `/home/agent/.local`. Available on subsequent calls within idle timeout.

### Configuration (Tool Parameters)
| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| command | str | – | Shell command to execute |
| timeout | int | 30 | Max execution seconds |
| working_dir | str | /workspace | Working directory inside container |
| environment | dict | None | Environment variables |
| build | bool | False | Force rebuild Docker image |
| image | str | "agent-executor" | Docker image name |
| mem_limit | str | "512m" | Memory limit |
| cpu_quota | int | 50000 | CPU quota (µs per 100ms period) |
| idle_timeout | int | 600 | Seconds of inactivity before teardown |
| script | str | None | Multi-line script (alternative to command) |
| interpreter | str | "bash" | Interpreter for script |

### Return Value
JSON-formatted string with: `success`, `exit_code`, `stdout`, `stderr`, `command`, `duration`, `timed_out`, `error` (on failure).

### Limitations
- No apt-get or system package installation at runtime (requires `build=True` and root)
- No GUI — container has no display/X11
- No persistent home — pip packages ephemeral (lost on container recreation)
- No multi-container orchestration — one container per workspace at a time
- No Docker socket inside container

### Troubleshooting
| Symptom | Likely Cause |
|---------|--------------|
| `pip install --user` fails with permission error | `writable_home` not true in policy |
| pip cannot reach PyPI | `docker_network_allowed` not true |
| Package disappears between calls | Idle timeout exceeded, or policy mismatch |
| Container name changes between calls | Workspace path not normalized (absolute, no trailing slash) |

## FileEditor `line_number` vs `line_numbers` — subtle distinction

**Problem**: Agents get confused and use `line_numbers` (plural) expecting context lines around the result.

**The rules**:
- `line_number` (singular, int) + `context_lines` (int) → shows the line WITH surrounding context. Best for reading a specific area.
- `line_numbers` (plural, int) → shows ONLY that single line (no context). Use for targeted reads.
- `line_numbers` (plural, string like `"420-451"`) → shows a range of lines. Use `context_lines` for surrounding context.

**Recommended pattern for reading code with context**:
```json
FileEditor(operation="read", filename="path/to/file.py", 
           line_number=440, context_lines=10)
```

**Avoid** `line_numbers: 440` (plural with int) — it gives no context.
**Avoid** `line_numbers: [440]` (plural with list) — same issue.

**For reading a full block/range**, use `line_numbers: "420-451"` (range string) to get all lines.

## Feature: `--serve-frontend` CLI flag (2026-06-02)

Added `--serve-frontend` flag to `web_ui/backend/server.py` main() so the backend can build and serve the React frontend directly, eliminating the need for a separate Vite dev server.

**How it works:**
1. `python -m web_ui.backend.server --serve-frontend` auto-builds the frontend via `npm run build` (if `dist/` doesn't exist)
2. Mounts `web_ui/frontend/dist/` as `StaticFiles(html=True)` at `/`
3. Root `/` serves `index.html` instead of the JSON info response
4. SPA catch-all route `/{path:path}` serves `index.html` for client-side routing paths
5. API routes (`/health`, `/api/browse`, `/ws`) still work unaffected
6. Supports `--host`, `--port`, `--reload` flags and env var overrides (`HOST`, `PORT`, `RELOAD`)

**Edge cases handled:**
- Missing Node.js/npm → graceful error message
- Build failure → warns but still starts (shows build-error page)
- Missing `dist/` → triggers auto-build
- API paths under catch-all → returns 404 (not SPA fallback)

## Install & Run Scripts (created 2026-05-30)

Two scripts were added to the project root:

- **`install_thoughtmachine.sh`** — Full install: checks Python >=3.11 & Node.js, creates `.venv`, pip installs requirements, npm installs & builds frontend.
- **`start_thoughtmachine.sh`** — Activates `.venv` and starts server with `--serve-frontend` on `127.0.0.1:8000` (override via `HOST`/`PORT` env vars).

Usage: `./install_thoughtmachine.sh && ./start_thoughtmachine.sh`

## How to add a new permission toggle

Every new trust domain — email, private space, database access, whatever — is just a new resource category. The architecture makes adding one straightforward. Here's the recipe.

**Key principle:** The gate doesn't care what the resource is. It only cares about the level. Adding a new toggle is adding a new key to a dictionary, with the same values as everything else. No archaeology, no hidden files, no new decision points.

### Four places to touch

#### 1. Define the category in the permission model

In `thoughtmachine/security.py`, add the new field to `SessionPermissions`. Give it the same type as the others — `Literal["banned", "ask", "read", "write", "full"]` if it has read/write distinction, or `bool` if it's on/off. Safe default is always the most restrictive.

```python
email: Literal["banned", "ask", "read", "write"] = "banned"
```

#### 2. Add it to the gate's level ordering

In `security/security_gate.py`, the `_value_satisfies` function (or equivalent) has an ordered mapping of levels. Add the new category to that same hierarchy: `banned < ask < read < write < full`. No other gate changes needed — `get_effective_permissions()` and `check_required_categories()` handle new categories automatically.

#### 3. Tools declare they need it

Any tool that reads the resource adds `"<category>:read"` to its `get_required_categories()`. Any tool that writes adds `"<category>:write"`. The gate enforces it. MCP tools declare it in their manifest. No tool executor changes needed.

#### 4. Add the dropdown in the GUI

In `ConfigPanel.jsx`, add a new row in the Permissions tab — a dropdown with the same options as filesystem/git. It binds to the new field. The existing `apply_config` flow sends it to the backend. The backend already validates against the `SessionPermissions` model, so the new field is automatically accepted and enforced.

### If the new resource needs workspace-level control too

If workspaces should have a ceiling on access (e.g., "this workspace can only read email, never send"), add the field to `WorkspaceCapabilities` in `thoughtmachine/workspace_capabilities.py`. The gate's `min(session, workspace)` merge automatically applies it. The Workspace Panel (Spec 3) will expose it for editing.

### If containers need to enforce it

Some resources — like network — are enforced at the container level. For email, you might not need container enforcement (email access is gated at the tool level). But if you did, the Docker executor would read `eff["<category>"]` from the gate and configure something accordingly. That's a per-resource design decision.

### Testing

Add a row to the merge table in the existing gate contract tests (`tests/docker/test_gate_contract.py`). The parametrized tests cover all combinations automatically.


## Second instance port configuration (2025-07-16)

### How to start a second instance
```bash
# Terminal 1 — first instance (default ports)
python -m web_ui.backend.server
# In another terminal:
cd web_ui/frontend && npm run dev

# Terminal 2 — second instance (custom ports)
TM_PORT=8001 python -m web_ui.backend.server
# In another terminal:
cd web_ui/frontend && VITE_PORT=5174 VITE_BACKEND_PORT=8001 npm run dev
```

### Environment variables
| Variable | Default | Scope | Description |
|----------|---------|-------|-------------|
| `PORT` / `TM_PORT` | 8000 | Backend | Backend server port (already supported) |
| `VITE_PORT` | 5173 | Vite dev | Frontend dev server port |
| `VITE_BACKEND_PORT` | 8000 | Frontend | Backend port for WS/API connections |

### Files changed
- `web_ui/frontend/vite.config.js` — env var for port + proxy target
- `web_ui/frontend/src/App.jsx` — env var for WS_URL
- `web_ui/frontend/src/components/SessionTab.jsx` — env var for WS_URL
- `web_ui/frontend/src/components/ConfigPanel.jsx` — env var for API base URL

Backend (`server.py`) already supported `--port` and `PORT` env var from earlier work.

## 2026-07-02 — Master Vault: Design Principles (10 Sacred Rules)

These are the core design principles that guide all architecture decisions. They should not be violated without explicit deliberation.

### Rule 1: Workers are Agents with Restricted Tools
Workers reuse the agent's reasoning loop. They are not scripts or plugins — they are full agents that happen to have fewer tools and a narrower context. This ensures consistency, debugability, and future extensibility.

### Rule 2: Separation of Agent and Host
The agent should never need direct access to the host filesystem, Docker daemon, or network beyond what tools expose. The Host is the boundary. The agent operates inside tool-mediated constraints.

### Rule 3: Events are the Universal Language
All state changes should flow through events. No direct method calls between subsystems. The EventBus is the nervous system. This decouples components and enables real-time UI updates.

### Rule 4: Persistence is Transparent
Sessions, configs, and state should serialize and deserialize without custom migration scripts. If you need a migration, the persistence model is wrong.

### Rule 5: The UI is a Client, Not the System
The Web UI is one client among many (CLI, API, future clients). All logic lives in the backend. The frontend is a rendering layer, not a decision-maker.

### Rule 6: Security Defaults to Deny
Permissions should default to the most restrictive safe state. Users explicitly grant access. This prevents accidental exposure and follows least-privilege principles.

### Rule 7: Config is Code
Configuration files should be treated as code: version-controlled, validated, and structured. No magic strings, no undocumented keys. Config schemas should be explicit and typed.

### Rule 8: One Source of Truth for State
No duplicated state between frontend and backend. The backend owns state; the frontend reflects it. Avoid local state that mirrors server state.

### Rule 9: Fail Closed, Not Open
When in doubt about permissions, connectivity, or state validity, refuse the operation and report the issue. Silent failures are bugs. Defensive checks are welcome.

### Rule 10: Test the Boundaries
Unit test the internals, integration test the boundaries (tool interface, event bus, persistence, WebSocket bridge). E2E tests cover the happy path. Edge cases live in integration tests.

### Deriving Sprints from Principles
- Panel Unification (Sprint 1-3): Upholds Rule 8 (one source of truth) and Rule 5 (UI is client)
- Worker Config Panel: Upholds Rule 1 (workers are agents) and Rule 6 (security defaults)
- Container Persistence: Upholds Rule 4 (persistence is transparent)
- Security Defaults: Upholds Rule 6 (default to deny) and Rule 9 (fail closed)

## Cross-Session Worker Panel Access — Changes Implemented

**Date:** 2026-07-09

**Objective:** Make workers visible across all session tabs in the same workspace for VIEWING (list, panel, events) while keeping CONTROL (query, stop) session-scoped.

### Files Changed:

1. **`web_ui/frontend/src/components/WorkspacePanel.jsx` (line 199)**
   - **Before:** `data.filter(w => !sessionId || w.session_id === sessionId)`
   - **After:** `data` (no filter)
   - **Effect:** WorkerAutoOpenWatcher now auto-opens for ANY worker in the workspace, not just the current session's workers.

2. **`web_ui/frontend/src/components/WorkerOutputPanel.jsx` (line 141)**
   - **Before:** `data.find((w) => w.name === workerName && (!sessionId || w.session_id === sessionId))`
   - **After:** `data.find((w) => w.name === workerName)`
   - **Effect:** fetchWorkerInfo() finds any worker by name regardless of session.

3. **`web_ui/frontend/src/components/WorkerOutputPanel.jsx` (line 288-296)**
   - Added session-scoped guard in `handleStop`:
   - If `workerInfo.session_id !== sessionId`, shows error "Cannot stop worker from another session" and returns early.
   - **Effect:** Control operations are blocked for cross-session workers; viewing still works.

4. **`web_ui/frontend/src/components/WorkerOutputPanel.jsx` (lines 182-206)**
   - Added worker-name filtering on incoming WS events merge:
   - Filters `incomingEvents` by `e.worker_name` or `e.response?.worker_name` matching the current `workerName`.
   - **Effect:** When all sessions' events are passed, only events for the displayed worker are merged in.

5. **`web_ui/frontend/src/App.jsx` (line 671)**
   - **Before:** `incomingEvents={workerEvents[activeSessionId] || []}`
   - **After:** `incomingEvents={Object.values(workerEvents).flat()}`
   - **Effect:** ALL session worker events are passed to the WorkerOutputPanel, which then filters by worker name internally.


## Adding a New Event Type — Checklist

Every new event type must be added to every layer of the pipeline. Missing any step causes silent failures.

### 1. Backend — Event Definition
- [ ] Add enum value to `EventType` in `agent/events.py`
- [ ] Create typed Pydantic event class (with validator if payload required)
- [ ] Add to `event_class_map` in `create_event()` factory
- [ ] Add to `_map_legacy_event_type()` mapping (for backward compatibility)

### 2. Backend — Event Emission
- [ ] Add `_publish_event()` call at the appropriate lifecycle point
- [ ] Ensure data dict includes `worker_name` and `session_id`

### 3. Backend — WebSocket Forwarding
- [ ] Subscribe to the new event type in `bridge.py` `_subscribe_to_worker_events()`
- [ ] Add WebSocket message format to `server.py` docstring (Server→Client types)
- [ ] Add unsubscribe handler in `_unsubscribe_worker_events()`

### 4. Frontend — Event Reception
- [ ] Add case to WS message handler in `SessionTab.jsx` (connectSessionWs switch)

### 5. Frontend — Event Rendering
- [ ] Add case to `adaptWorkerEvent.js` switch statement
- [ ] Add handling in `WorkerOutputPanel.jsx` merge/incoming events logic (if needed)

### 6. Schema & Tests
- [ ] Add event type to `web_ui/shared/worker_event_schema.json`
- [ ] Add test case to `adaptWorkerEvent.test.js`

## Test Infrastructure Summary
- **44 test files** total (43 Python + 1 JavaScript)
- **~486 tests** total (~414 Python + ~72 JavaScript)
- **Runner:** pytest (no config section in pyproject.toml) + vitest (frontend)
- **conftest.py:** 3 files (docker_integration, security, web_ui/backend)
- **Test commands:** `python -m pytest` | `cd web_ui/frontend && npm test`
- **Top files by test count:** test_history_pruner.py (45), test_worker_agent_transplant.py (30), test_worker_loop_spike.py (29), test_permissions_roundtrip.py (25), test_security_coercion.py (20)
- **Full report:** TEST_INFRASTRUCTURE_REPORT.md

## Worker Tool Usage Rules (Critical)

**NEVER use `spawn` with `context={"query": "..."}` for follow-up tasks.** Doing so **deletes the worker's `context.json`** and creates a **fresh agent with an empty conversation**, losing all prior context.

### Correct pattern:
1. **`spawn`**: Use ONCE to start the worker with `context={"query": "initial task"}`. This creates the worker thread + agent + conversation.
2. **`query`**: Use for ALL follow-up tasks by passing `worker_query="follow-up message"`. This preserves the existing Agent, WorkerContext, and all conversation history.
3. **`force=True`**: Only use when the worker is genuinely stuck/hanging (stale from another session). **Never use `force=True` for routine continuation** — it kills the existing worker and starts fresh.

### Why:
- `spawn` with context deletes old `context.json` → fresh `WorkerContext` → empty conversation
- `query` reuses the existing Agent → conversation history preserved
- The worker thread stays alive after completing a task, waiting on `_input_queue` for the next query

### How to check worker state before acting:
- `check` returns `current_context_tokens` and `status`
- If `status="ready"` and `alive=True`, the worker is ready for a follow-up `query`
- If `status="stopped"` or `alive=False`, need to `spawn` fresh

## cmd.exe .bat block-paren scanner (caret/quote/echo(-aware)

## 2026-09-08 — Reusable scanner methodology for finding cmd.exe crash hazar...

Reusable scanner methodology for finding cmd.exe crash hazards in .bat files (perfected during the install_thoughtmachine.bat Windows saga). Write a python script that walks lines tracking paren depth with these rules:
- '(' and ')' ONLY count when OUTSIDE double quotes.
- '^(' and '^)' are caret-escaped = LITERAL parens, never block tokens.
- A line matching ^\s*echo\s*\( is the echo( idiom — does NOT open a block.
- Parens inside REM comments / quoted strings are ONLY risky when current depth > 0 (inside a real open multi-line block). On top-level lines they are safe (they can only OPEN a block at the next ( that ends a line, and REM/quoted ones don't).
- A line ending with an unclosed '(' at depth>0 opens a multi-line block that continues until matching ')'.
Desired end state: unclosed depth == 0 at EOF and zero lines where (content with parens) sits inside an open block. Then grep-flag candidates for manual eyeball (REM w/ parens + python -c "...(...)" one-liners + call :label "text (parens)"): verify whether each flagged line is inside an open block; if yes, apply the flat single-line if/goto fix pattern (see bugs_and_fixes 'Windows .bat cmd.exe parsing saga'). All 5 repo .bat files pass depth=0 at EOF; install_thoughtmachine.bat is the only confirmed hazard instance fixed (a9ee26e).

## Wave 9a step 2/3 — PREMISE FALSIFIED by read-only recon (2026-10-15, at HEAD e58529e3)

Do NOT re-run this recon; these facts are verified with file:line.

1. `ContainerLifecycle` and `reconcile` **DO NOT EXIST in production** (0 matches across agent/, infra/, web_ui/, session/, tools/, thoughtmachine/, security/, llm_providers/, scripts/, mcp_examples/, resources/, presets/). Only match: `tests/docker/test_container_lifecycle.py:113 class TestContainerLifecycle` (test-only). So step 2 is NOT "re-point S1–S13 to an existing funnel" — it is "author the funnel class, then migrate". Lifetime classification today lives in `security/security_gate.py:1159` (frozen dataclass `ContainerConfig`, field `lifecycle_class` at :1169) + `thoughtmachine/container_record/lifecycle_policy.py`.

2. `resolve_container_config` is defined at **`security/security_gate.py:1185`**; returns `ContainerConfig` (:1159) or the fail-closed `ContainerConfigError` value (:1172). **13 production call sites = S1–S13**, none in tests:
   - direct (8): `security/admission_gate.py:459` (NEW — missed by the earlier pass), `infra/container_registry.py:1055`, `infra/container_manager.py:4224`, `infra/resource_container_manager.py:1667` and `:2202`, `tools/git_info_tool.py:1189`, `thoughtmachine/container_record/drift.py:440`, `docker_executor.py:280` (inside the adapter body).
   - via adapter `_resolve_container_config_via_gate` (def `docker_executor.py:245`), 5 sites: `docker_executor.py:424` (verify_container_integrity), `:614` (DockerExecutor._compute_container_config), `:1232`, `:1361`, `infra/container_manager.py:3741`.

3. `NETWORK_DECISION` is emitted from **TWO** sites, not one: `docker_executor.py:437-438` and `docker_executor.py:619-620` (both `audit_event(...)`).

4. Step 3 item 1 is WRONG: `agent/presenter/session_lifecycle.py` is **NOT factory-dead**. It defines `SessionLifecycle` (:23) and is instantiated by `agent/presenter/agent_presenter.py:24` (import) / `:40` (instantiate), re-exported at `agent/presenter/__init__.py:12`, consumed by `agent/presenter/event_processor.py:18/24/28`, and referenced by `tests/test_session_grants_canonical_pins.py:656`. The narrower true statement is that the presenter chain has no importer outside `agent/presenter/` (importers of `agent_presenter`/`RefactoredAgentPresenter`: 0). Workers use a different class: `tools/workspace/worker_thread.py:1728 WorkerSessionLifecycle`.

5. Step 3 item 2 is WRONG: `GET /api/container/integrity` is LIVE — `web_ui/backend/server.py:3294` `@app.get("/api/container/integrity")`, handler `:3295 def container_integrity(workspace: str = "", permissions: str = "")`, called by `web_ui/frontend/src/components/ContainerPanel.jsx:52`. Deleting it breaks the UI panel.

⇒ Recommendation carried to the engineer report: step 2 is a build-and-migrate project (not a re-point) and step 3 must NOT be executed as written.

## W5 (finding E) — the fix, and the reusable pattern

`_ensure_running` (`infra/container_manager.py:3975-3989`) used to return nothing and swallow start failure; the three reuse sites (record :1585 / workspace-label :1694-1698 / label :1793-1797) therefore reported `status="reused"` for containers that were not running, and two of them warmed the read-through cache with the dead id (:1533, :1780).

Fix pattern worth reusing: **make the best-effort helper return a VERIFIED bool, change the response additively-only, and never silently warm a cache with unverified state.** Additive-only means the new key (`"running": False`) appears ONLY on the unverified path, so every verified-path payload stays byte-identical and no existing consumer or test can change — that is what keeps a 4459-test suite green while fixing the lie. Evidence style that convinced the reviewer: parametrize all three sites, then add a DIFFERENTIAL test that monkeypatches the verification to the old constant-True behaviour and asserts the previously-passing assertions flip.

## CORRECTION (2026-10-15, post-review) — two verdicts in the entry ABOVE were WRONG

The engineer challenged the earlier conclusions; an independent decisive re-read (not grep counts) overturned both. Corrected facts:

**CORRECTION 1 — `agent/presenter/session_lifecycle.py` IS dead in production (the engineer was right, my earlier "live" verdict was wrong).**
`SessionLifecycle(...)` is instantiated in production exactly ONCE: `agent/presenter/agent_presenter.py:40`, inside `RefactoredAgentPresenter.__init__` (class def `:27`). And `RefactoredAgentPresenter` is **constructed nowhere** — 0 hits across agent/, infra/, tools/, thoughtmachine/, security/, web_ui/ (149 files), tests/, and root scripts; no `getattr`/`importlib`/`setattr` string construction. Production actually uses **`WebAgentBridge`** (`web_ui/backend/bridge.py:274`, built in `web_ui/backend/server.py` at :1165/:1401/:2116/:2507/:2685 and factory `create_bridge()` :2666) plus **`Agent`** (`agent/core/agent.py:96`, built at `bridge.py:1225`). Test-only users: `tests/test_session_grants_canonical_pins.py:656`, `:682` (`lc = SessionLifecycle(_FakeBridge(), None)`, class `TestPresenterMetadataStripsGrant`, test `test_build_session_drops_grant_keeps_config`).
**LESSON (the actual mistake): "referenced/instantiated in production code" is NOT "reachable". Always ask whether the class that instantiates it is itself ever constructed.** I had the raw fact (the "no importer outside agent/presenter" caveat) but wrote the headline as "live" and recommended against deletion. Deleting `session_lifecycle.py` is blocked not by liveness but by the **chain**: it needs `agent_presenter.py` + `event_processor.py` decided together, plus a rewrite of the test at `test_session_grants_canonical_pins.py:656`.

**CORRECTION 2 — `GET /api/container/integrity` is DESTRUCTIVE on a plain call (the engineer was right; my "it's live, so don't delete it" was a strawman against the actual plan, which was to DE-DESTRUCT it).**
`web_ui/backend/server.py:3294` decorator, `:3295 def container_integrity(workspace="", permissions="")`, body `:3296-3339`. **No repair/heal/force/dry_run parameter exists** — so no caller opt-in gates the mutation. Chain: `:3321 from docker_executor import get_integrity_status` → `:3332 result = get_integrity_status(workspace, sp)` → `docker_executor.py:1437` → `:1463 verify_container_integrity(workspace_path, session_permissions)` (`:386`) → on network/workspace-mode mismatch, **`docker_executor.py:530-532 container.stop(timeout=5)` / `container.remove()`**, returning `action_taken="removed"` (`:1465-1471`). Response keys: `status/container_name/desired/actual/mismatch_reason` (`:1470-1476`; `server.py:3308-3314`).
**Worse:** the only frontend consumer polls it **every 5 seconds** (`web_ui/frontend/src/components/ContainerPanel.jsx:66-69`) and reads `data.integrity` / `data.details` (`:52-56`) — keys this endpoint **never returns**, so the panel always falls back to "unknown". ⇒ A GET that can stop+remove a container is being polled at 5s by a panel that cannot even parse the response. De-destruct is therefore more urgent than originally scoped.

**CORRECTION 3 — what the branch changes about victims (answer to "does it fix the turn-boundary kill?"): NO.**
Admission **refuses, it does not evict**: `infra/container_manager.py:1709-1719` (`limit = self._get_max_containers()`; `active_containers = self._active_containers(containers)`; `if len(active_containers) >= limit: return {"error": ... "ContainerRemoveTool to free a slot"}`), helpers `_active_containers :810` / `_counts_toward_limit :779-808`; sibling implementation `infra/container_registry.py:544-553`. Victim selection exists **only** in the TTL sweeps: `sweep_exited_workspace_containers :4568` with predicate `:4668 if _gc_should_skip(container)` / `:4683 if status != "exited": continue` / `:4696-4700 ttl = max_age_s_by_class.get(cls, max_age_s)` / removal `:4714 container.remove(force=True)`, plus `sweep_orphan_container_records :4738` (records only). **`mem_limit` is NOT consulted anywhere in victim selection** (all occurrences are create/report/intent paths); the only "victim" wording is the OOM comment `:1858 oom_score_adj=1000  # user containers are the first OOM-kill victims`.
⇒ W2′ + W3/W3-2/W3-4/W3-5/W4/W5 change capacity ACCOUNTING and OBSERVABILITY. **Naming a predicate is not changing it.** A running/busy container being killed mid-turn is NOT explained by this branch; the two live candidates are (a) the destructive integrity GET above, and (b) kernel OOM at `oom_score_adj=1000`. Hypothesis to verify, not a claim: the 5s UI poll of `/api/container/integrity` against a mismatch predicate derived from session permissions could stop+remove a container mid-turn — and `748def2a` (wave 9a-0b, #112) changed container-config resolution, which is a plausible changepoint for a mismatch-predicate regression.

**Two disciplines the operator has now made standing rules (gen-47).**

1) **Sandbox verdict ≠ CI verdict — name the tests, run them by name.** A split/sharded run reporting "4522 + 299 passed" still missed the seeding invariant that CI caught. For every PR: `grep -rlnE '<the symbols you touched>|<the functions you touched>' --include='*.py' tests/ web_ui/backend/tests/`, then run those files EXPLICITLY (batches of ~5 per worker turn), and treat any `FAILED`/`ERROR` in a `.pytest-*.log` as CI's answer arriving early. Do not present shard counts as a suite verdict. Verify numbers from the log files (`grep -cE '^(FAILED|ERROR)'`, `tail -n 3`), never from a worker's summary table; and always re-run a "N skipped" batch with `-rs` — two "green" e2e files in PR 2 were pure `pytest.importorskip("playwright.sync_api")` no-ops with zero coverage.

2) **Immutability-admits-one-exception is one-design + one-audited-call-site, enforced at review.** `Session.workspace_id` is immutable via `__setattr__` except through `Session.rebind_workspace()` (PR 2, commit `5b13ff9a`). The moment a second caller appears, the exception becomes the pattern and deny-by-default is gone. Its caller list is therefore a REVIEW invariant, not a comment: grep `rebind_workspace` on every PR that touches `session/` or `web_ui/backend/`, and refuse any new call site that is not the owning apply_config switch. Same test applies to any future "single escape hatch" API.

## 2026-11-09 — Gen 61 TOOLING PROBLEMS (live, agent-observed — please fix o...

Gen 61 TOOLING PROBLEMS (live, agent-observed — please fix or document):

1. **Worker sandbox has NO Docker.** `docker` CLI absent (`shutil.which('docker') -> None`), `/var/run/docker.sock` absent, `docker` SDK 7.2.0 imports fine but `from_env().ping()` raises `DockerException ... FileNotFoundError(2)`. Consequence: any task requiring live container observation ("is the PID still there", "is the container still running") is IMPOSSIBLE from worker context and must be reported as inconclusive. For a project whose whole subject matter is container orchestration, that is a significant blind spot: workers can only test against fakes, never against the real daemon they are simulating.

2. **Two interpreters, and the obvious one is broken for repo code.** `/workspace/.venv/bin/python` resolves to `/usr/bin/python3` (3.13.5) WITHOUT the project deps; repo code only runs under `/usr/local/bin/python3` (3.12.15) with `PYTHONPATH=/workspace/.venv/lib/python3.12/site-packages`. Symptom is `ModuleNotFoundError: pydantic` from a venv that appears to exist and be active. This burned a worker probe and will burn every new seat; either fix the venv shim or put the working invocation in `INFRA_ONBOARDING.md`.

3. **DockerCodeRunner gives a FRESH EPHEMERAL CONTAINER per call.** `/tmp` writes and any filesystem state do NOT survive between tool calls. Any multi-step probe must be a single self-contained heredoc; a backup saved in one call is gone in the next. This silently breaks the standard mutate-test-restore workflow — the restore step must happen in the same call as the mutation, or identity must be proven by a recorded hash. Worth stating in the tool description rather than being discovered mid-mutation on a production file.

4. **`ReadFile` truncates at 10000 tokens** on big files (`infra/container_manager.py`); workers must fall back to `sed -n` via DockerCodeRunner. Fine, but combined with the no-range-support in `show_file` it makes 3000-line files awkward.

5. **`tail -40` of a `-v` pytest run is swallowed** by ~25 Pydantic/UserWarning blocks, so the per-test PASSED lines are invisible in exactly the window a brief tells the worker to paste. A `-p no:warnings` pass is needed to see test names — the brief should ask for that instead of `tail -40`.

6. **`git_write` has no branch-delete.** An agent told to do branch hygiene can create and checkout a branch but cannot remove an abandoned one; it had to hand that back to the human. Minor, but it breaks "atomic cleanup" instructions.

## 2026-11-09 — ## TESTING `tools/cancellation` — the STICKY FALLBACK trap (...

## TESTING `tools/cancellation` — the STICKY FALLBACK trap (found live, Gen 61)

`cancellation.is_interrupted()` can read `True` for reasons your test did not cause:

- `bind_turn_cancel(event)` sets a **per-thread** binding (`tools/cancellation.py` is `threading.local`).
- `interrupt(reason)` raises **whatever event is active**. If NOTHING is bound, that is a per-thread **FALLBACK event** — and it is **sticky**: `unbind()` does **not** clear it. Every later cancellation read on that same thread then returns `True` for the rest of the process.

**Symptom it caused:** a new cancellation test poisoned a sibling. `tests/test_container_exec_interrupt.py::test_timeout_path_still_kills_and_drops` started failing with "DID NOT RAISE TimeoutError" *only when the new file ran first*, because the main thread entered the test already "cancelled".

**Mandatory fixture for any test that raises a cancel token:**
```python
@pytest.fixture(autouse=True)
def _clean_cancel_token():
    cancellation.unbind()
    cancellation.reset()      # clears the sticky fallback too — unbind() alone is NOT enough
    yield
    cancellation.unbind()
    cancellation.reset()
```
And prefer raising the token you bound (`token.set()`) over `cancellation.interrupt()`; if you do call `interrupt()`, bind a real token FIRST so the fallback is never armed.

**Existing files:** `tests/test_worker_thread_turn_cancel_binding.py` (C10) only ever calls `token.set()`, never `cancellation.interrupt()`, so it does not arm the fallback — but its fixture lacks `cancellation.reset()`, so it is *vulnerable* to an earlier test that does. Worth one line of hardening.
`tests/test_docker_code_runner_cancel_cleanup.py` (C11) documents the trap in its fixture docstring and calls reset() on both sides.

## 2026-11-09 — ## Worker sandbox — corrected tool facts (Gen 61, dispatch 3...

## Worker sandbox — corrected tool facts (Gen 61, dispatch 3)

Corrections to earlier notes, now tested live:

- **`git_read` DOES work in the worker sandbox** (status/diff/ls_tree/cat_file, `execution_mode: containerized`). Only git *writes* are unavailable. Earlier guidance "workers have no git" was too strong — workers can be asked for `git status`/`git diff` as scope proof.
- **Path roots differ per tool.** `FileEditor` resolves relative paths against the repo root `/home/jojo/PycharmProjects/ThoughtMachine-dev` and **rejects** absolute `/workspace/...`; `DockerCodeRunner` sees the same repo as `/workspace`. Do not hardcode either.
- **`FilePreviewTool` `line_numbers` must be an ARRAY** — `[1540, 1600]`, not the string `"1540-1600"`.
- **`DirectoryTreeTool` with `include_dirs=true` still lists only files.**
- **`web_ui/frontend` has no `node_modules`** and there is no network, so vitest/vite cannot run. Frontend changes therefore ship **unverified by execution** — the only defence is checking every helper/import you use line-by-line against the existing test file. Say "NOT EXECUTED" explicitly rather than implying green.
- **No Docker at all** in the worker sandbox (unchanged): no CLI, no socket, SDK ping `FileNotFoundError`. Any test needing a live container is unrunnable; report it as blocked, not as skipped.
- Interpreter: `/workspace/.venv/bin/python` is broken (3.13.5, no deps). Use `PYTHONPATH=/workspace/.venv/lib/python3.12/site-packages /usr/local/bin/python3`, and always add `-p no:warnings`.

## 2026-11-09 — ## Live tooling problems found by the agent while shipping C...

## Live tooling problems found by the agent while shipping C11-prime (Gen 61, dispatch 5) — reproducible, each cost real time

1. **`git_write` `branch_create` silently ignores any requested start point.** I passed `branch=fix/..., commit=8188a558` (the exact SHA I wanted) and the tool created the branch **at HEAD** (`a068dbe1`), answering: `Created branch 'fix/gen61-c11-prime-resource-cancel' at a068dbe1 (base: HEAD); working tree HEAD not moved`. No error, no hint that `commit`/`base` were dropped. Combined with item 2 there is then **no way to correct it** — the branch is permanently in the wrong place.
   *Workaround used:* content transplant — read the accepted commit's diff with `git_read diff <base> <sha>`, hand the verbatim text to a worker, commit on the correct branch, then prove equivalence with `git_read diff <old-sha> <new-sha>` (only the unrelated docs delta showed up).

2. **`git_write` has no branch-delete, no branch-move/rename, no cherry-pick, no rebase, no merge.** Operations are only: commit, init, clone, push, branch_create, checkout, stage, unstage, worktree_add/remove, stash_push/pop. Consequences: an agent cannot fix a mis-placed branch, cannot port a commit onto a new base (must re-apply the diff by hand, which is *worse* than cherry-pick for reviewability — the same change lands under a new SHA), and cannot tidy up the branch it abandoned. All of it goes back to the human.

3. **`git_read diff` ignores untracked files.** `git_read diff commit1=<sha> file_path=<new file>` reports the file as *deleted* (`+++ /dev/null`, whole body with `-` prefixes) because a never-staged path is not in that tree. Reads like "the worker's new file is missing/destroyed" — a false alarm every time. Byte-equality for a NEW file can only be proven *after* committing it (`git_read diff <old> <new>` then shows nothing). A *modified* tracked file compares correctly, so a mixed new+modified change set gives a misleading asymmetry.

4. **`Worker` `spawn` requires `worker_name` explicitly.** The tool description says "no `worker_name` needed; it defaults to the default worker", but omitting it fails with `{"error": "worker_name is required for action 'spawn'"}`. Pass `worker_name="default"`. Same for `action="query"`. Also: the success envelope still reports `"spawned": false` even though the worker ran to completion and returned a full result — the flag is meaningless, do not branch on it.

5. **`tool_call_count` is useless as a flail signal.** Two well-behaved tasks this session reported 342 and 386 tool calls for ~100s and ~345s of work, both clean, no repeated work. Treat anything below ~400 as normal.

6. **`/tmp` does not survive between worker tool calls** (fresh ephemeral container per call) — but a *single* self-contained shell call CAN write a backup to `/tmp`, mutate, test and restore within that one call. That is how the C11-prime mutation proof was done safely; conversely `cp backup.py /tmp/` in one call and `cp /tmp/backup.py back` in the next silently yields "No such file".

7. **`KnowledgeBaseTool` append needs the payload in `entry` (and `mode` is mandatory)** — passing `content` returns `Error: entry parameter is required for append mode`; omitting `mode` returns a pydantic validation error listing the valid fields. The field names differ from every other tool's payload shape.

## 2026-11-13 — ## Onboarding pipeline: the generator and the bundle builder...

## Onboarding pipeline: the generator and the bundle builder are two different things

Established by inspection while fixing the C61 prose (commit `14a4d605`, branch `docs/c61-defect-split`):

- **`scripts/gen_handoff.py` writes the router** (`.thoughtmachine/knowledge/project/HANDOFF.md`). It shells out to `git` (via a local `sh()` → `subprocess.check_output`, line 86) for four inputs: repo root, `dev` sha, `dev` subject, and the five-commit `--oneline` block.
- **`scripts/build_onboarding.sh` does NOT invoke the generator.** It is a pure *consumer*: `HANDOFF_FILE` (default `.thoughtmachine/knowledge/project/HANDOFF.md`) is parsed with `kb_entries` and concatenated into one bundle (`ONBOARDING_BUNDLE`, default `/tmp/onboarding_bundle.md`). So the correct order is **gen_handoff.py → build_onboarding.sh**. Any instruction of the form "rebuild the bundle to refresh HANDOFF.md" is wrong, and was wrong in a brief I received — two worker calls were lost to it.
- **Git-less containers can still run the generator**, because every git-derived input has a documented CLI override: `--root`, `--dev-sha`, `--dev-subject`, `--recent-file`, plus `--stdout` for a dry run. Without them it dies at `root = pathlib.Path(sh("git", "rev-parse", "--show-toplevel"))` with `FileNotFoundError: [Errno 2] No such file or directory: 'git'` (line 258 → line 86).
- **The right values to pass** are the ones already recorded in the committed `HANDOFF.md` (its header carries the dev sha/subject and the five-commit block). That keeps a prose edit a *one-hunk* diff instead of also moving the dev pointer.
- **`tests/test_onboarding_bundle_contract.py::test_checked_in_handoff_matches_fresh_generation`** enforces that the checked-in router equals a fresh generation. On a host with `git` it regenerates by itself; in a git-less container it must be regenerated with the flags above or the test fails.
- `--recent-file` must live under `/workspace/temp/`, **not `/tmp`** — `/tmp` does not survive between separate `DockerCodeRunner` calls, and the failure is a `FileNotFoundError` on a file you just wrote.
- `DockerCodeRunner` wraps commands in `/bin/sh`, so bashisms (`${PIPESTATUS[0]}`, `[[ ]]`) produce `/bin/sh: 1: Bad substitution`. Capture `$?` directly instead.

Sizes after the C61 split: HANDOFF.md 112 → 120 lines, 7,788 → 8,541 bytes (sha `f31954aa…`); onboarding bundle 203,175 → 203,928 bytes (+753).

## 2026-11-13 — ## 2026-11-13 — C61 Defect 1: corrected map (supersedes seve...

## 2026-11-13 — C61 Defect 1: corrected map (supersedes several earlier assumptions)

Recon at `PRIORITIES.md:316-361` (not `:347-350`). **The fix is new capability, not wiring.** Five corrections to what I previously believed:

1. **No absolute deadline object exists anywhere.** `thoughtmachine/timebudget.py` contains zero `time.monotonic()`/`time.time()` calls — `TimeBudget` (`:134-190`) is a *duration* (`requested/effective/cap/clamped/clamped_by/source`). There is nothing in the tree carrying "the instant this turn must be over", so "pass the deadline through" is not an available move.
2. **The duration never reaches the kill.** `TimeBudget` stops at `worker_timeout.py:167` (`store_budget_on_thread` → `thread._time_budget`). `tools/docker_code_runner.py` and `infra/container_manager.py` are grep-clean for `budget`/`_time_budget` (the two `budget` hits in `container_manager.py:1075,2698` are *memory* prose). `agent/core/tool_executor.py` has no timeout logic at all. Duration lives in the worker thread; the only kill lives in the container manager; nothing joins them.
3. **What actually governs a tool call today is the TOOL's own `timeout` field** — `docker_code_runner.py:141-144`, default 30, model-settable, passed straight through at `:457-462` to `manager.exec(..., timeout=self.timeout)`. So the measured 205.63 s run must have passed `timeout≈600` explicitly; a bare call would have died at 30 s. **The budget never enters the arithmetic.** Admission (`worker_thread.py:5588-5600` → `TimeBudget.resolve(..., strict=True)`) only decides whether to *start* the call.
4. **The only timeout kill drops the container** — `container_manager.py:2633` (`_deadline = _wait_started + timeout`), `:2660` break, `:2662-2667` `container.kill()` **+ `self._drop_container(container_id)`** + `raise TimeoutError`. C61 criterion (3) "the container is still usable after the cancellation (a following `echo` succeeds)" is therefore contradicted by the sole kill path. The cancel path (`:2637-2647`) returns an `_interrupted_payload` (`:2619-2633`) instead of killing, but hardcodes `"stdout": ""`.
5. **`cancelled_in_flight` does not exist in the codebase** — zero hits in `tools/ infra/ agent/ thoughtmachine/ web_ui/`. It exists only as a requirement in PRIORITIES. Same for `timeout_enforced`. And `timed_out = exit_code == -2` (`docker_code_runner.py:496`, `container_control.py:403`) is **unreachable dead code**: the manager raises `TimeoutError` and never returns `-2`.

Also: `exec_run` returns **no handle** (`container_manager.py:2595-2597` documents this), so C61's "SIGTERM/SIGKILL the in-flight pid" needs a new channel (`exec_inspect` id capture, or a side `docker exec kill <pid>`).

**Design options, ranked:** (A) clamp at the tool boundary — `min(self.timeout, remaining)` in `DockerCodeRunner.execute()` before `:457` + refuse at `remaining <= 0` reusing `TimeBudget.as_envelope_fields()`: one file, but the container still gets dropped. (B) add `deadline: float | None` to `container_manager.exec` (`:2506`) and `_deadline = min(_wait_started + timeout, deadline)` at `:2633`, splitting the kill branch so a *deadline* expiry kills the pid without dropping the container: reuses the existing 0.5 s slice (`:2590`) and the existing payload builder, unit-testable with a plain float. (C) extend `tools/cancellation.py` with `deadline_monotonic` next to its `threading.Event` (`:25-113`) and read it at `:2637`: covers turn-cancel and turn-deadline with one object, but `tools/cancellation.py` is imported by `tool_executor`/`container_manager`/worker paths — must not repeat the C12 sticky-fallback trap, `reset()`/`unbind()` must clear the deadline too.

**Cheap red test (no 200 s sleep):** stub `client.containers.get` to a fake whose `exec_run` blocks 30 s and records `kill`/`_drop_container`; call `exec(..., timeout=30, deadline=time.monotonic()+0.3)`; assert it returns in ~1 s, `kill` called and `_drop_container` **not** called, elapsed `< 5`, and a second call with the same deadline is a no-op. For the envelope, patch `DockerCodeRunner.timeout = 1` and run `sleep 5`: ~7 s wall, and the "following `echo` still succeeds" assertion is a genuine red today because of `_drop_container` (`:2666`).

**Note:** `+ QUERY_WAIT_GRACE_SECONDS` (`worker_timeout.py:99`) is *designed*, not accidental (module docstring `:5-6`: the caller must out-wait the worker's own envelope). PRIORITIES:340-341's "clamp the dispatch window" would delete that grace — do not do it before an in-flight kill exists.


## 2026-11-27 — **2026-11-27 — Two operator-preference rules for delivery, b...

**2026-11-27 — Two operator-preference rules for delivery, both learned by breaking them.**

1. **Never hand the operator `docker rm -f`.** Persistent containers are operator-grain by design (`lifecycle_class=persistent` ⇒ `ContainerRemoveTool` refuses agents and workers alike: *"Persistent containers can only be removed by the operator."*). The official path is the container panel's **Remove** button in the UI, which is what the operator asked for: *"in the future I'd rather use the official remove button."* So housekeeping briefs say "ask the operator to press Remove for these three", and never a docker command — a command bypasses the very fence that made the agent refuse, and it leaves no UI-visible record.

2. **A shell block must contain shell, never my tool names.** I wrote `show_file path=docs/ONBOARDING.md source=committed ref=origin/dev` under a heading that said "in your shell"; the operator ran it, got `show_file: command not found`, and then tried `sudo apt install show_file`. A verification step handed to the operator must be a command their shell can run — `git cat-file -e origin/dev:docs/ONBOARDING.md && echo present`, `git merge-base --is-ancestor <sha> origin/dev`, `git log -1 --format='%H %s' origin/dev` — or it must be labelled explicitly as *my* measurement, done by me, reported as a result.

Both are the same class as D1–D5: the expensive mistakes are the ones that spend the operator's time. The test before writing any block: *could this line be pasted into their shell and work?*

## 2026-11-27 — Standing rules learned the hard way (grep targets, stale copies, push contracts)

**Never grep a stale copy.** `tools/workspace/worker_thread.py.bak.1793932636` sat in the tree (355,830 bytes,
Nov 6) with entirely different line numbers from the live file (512,304 bytes, 10,386 lines) and would have
poisoned every citation. Deleted 2026-11-27. Rule: before citing `file:line` in a large module, confirm the file
you opened is the one at HEAD (`git show HEAD:<path>` exists) — a `.bak`/`.orig`/`~` sibling is a trap, and a
"verified" line number from the wrong copy is worse than no line number.

**`fix/envelope-status` is not a vocabulary fix.** It is a 169-file branch spanning containers, CI and providers —
an old generation's work. Check `git diff --name-only dev <branch>` before assuming a branch name means what it
says.

**A one-producer, zero-consumer string is a latent trap, not a safe edit.** `"Worker stopped before tool
execution"` (`agent/core/tool_executor.py:328`) has 1 producer and 0 consumers — but ~21 sites branch on
`"stopped"` as a status value. Measure the consumer set before changing a status vocabulary; the missing part is
usually the *test* that should pin the new text.

**`should_stop()` returning the truthy string `'PAUSED'` is load-bearing.** `agent/controller/__init__.py:826-838`
is the pause park gate and the ONLY site in the repo that distinguishes pause from stop. Changing that return to
False-on-pause makes the controller fall through to `query_queue.get` and dispatch a query while paused. Fix the
*misreaders* (`tool_executor.py:325` truthiness; `agent.py:1712` upgrading a pause into a terminal `'stopped'`
event consumed by `bridge.py:166` and `adaptWorkerEvent.js:389`), not the supplier.

**Documentation has two gates, not one.** `.github/workflows/contract-gate.yml` runs pytest over a hand-enumerated
file list AND `scripts/verify_doc_citations.py --doc docs/CONTRACTS.md`, which resolves `file.py::symbol` against
the AST and fails on a miss. Prefer `::symbol` over line numbers in `docs/CONTRACTS.md`; the parity test
(`tests/test_contracts_ledger_parity.py`) is only a backticked-`tests/**.py` regex plus a substring check against
the workflow text. Adding a contract therefore costs three things: the row, the gate line, and the ledger's own
counts ("twenty-two files ... cites twelve of them").

## 2026-12-01 · Running long test commands through ContainerExecTool without killing the container

Three mechanics, all paid for in one night:

1. **A command that outlives the exec wait KILLS the container** (`ContainerExecTool` returns
   exit -2 and the container is gone; the next call says "is not running"). A 25-file suite
   takes ~180 s, which is right at the worker turn cap, so it must be detached:
   `( nohup env VAR=1 python3 -m pytest ... > /tmp/x.log 2>&1; echo "RC=$?" >> /tmp/x.log ) < /dev/null > /dev/null 2>&1 &`
   then poll `/tmp/x.log` in a later turn. Recovery if it was killed: `ContainerStartTool`
   reuses the same container (`reused`, same short id).
2. **`A; B &` backgrounds only `B`.** The first attempt wrote
   `... > log 2>&1; echo "RC=$?" >> log &` — the `&` bound to the `echo`, so pytest ran in the
   foreground and the timeout killed the container. The whole pipeline must be inside one
   subshell with a single trailing `&` (see the line above). This is the same quoting class as
   the dash/awk/pgrep failures already in the delivery addendum.
3. **`pgrep -af "pytest tests/test_worker_operation"` matches its own wrapper**, so the pid list
   includes the launching `/bin/sh -c ...` and the grep shell. Report all of them and name which
   is the real `python3 -m pytest` pid.

Also measured: **there is no lint gate in this repo** — no ruff/flake8/pylint/mypy/black section
in `pyproject.toml` (62 lines), no `setup.cfg`/`.flake8`/`ruff.toml`/`.pre-commit-config.yaml`,
and none of the six GitHub workflows mentions a linter. `ruff check` therefore only ever runs
on its default rule set (354 pre-existing errors in `worker_thread.py` alone), so a diff that
"adds a ruff error" adds nothing CI can see. Do not spend a turn chasing it.

- **A new module under `tools/` must not `import subprocess` or spawn processes directly** — host execution has one door,
  `thoughtmachine.host_port.host_run()` (local import; `grain="git"` for git); `tests/test_host_port_kill_switch.py` and `tests/test_tool_import_declaration_match.py` pin it, and the fix is the chokepoint, never a new allowlist entry.

### Regenerating HANDOFF.md

`HANDOFF.md` is generated by `scripts/gen_handoff.py` from a manifest of member docs and records a `sha256` of each stable one, so `tests/test_onboarding_bundle_contract.py` can pin the whole file byte for byte.
The consequence is unforgiving: editing ANY member doc invalidates the router, and the repair is regeneration -- a hand edit is precisely the drift the digests exist to catch.
The trap is that `python3 scripts/gen_handoff.py` on its own dies outside a git work tree, because it resolves the repo root with `git rev-parse --show-toplevel`, which is the normal state of an agent container.
What works there is the contract test's own helper: load `tests/test_onboarding_bundle_contract.py` by path (`importlib.util.spec_from_file_location` + `module_from_spec` + `exec_module`) and call its `_regenerate(tmp_path)` against a throwaway directory.
That helper pins the git facts (`PINNED_DEV_SHA`, `PINNED_DEV_SUBJECT`, `PINNED_RECENT`, the last written to a temp `recent.txt`) and passes `--root REPO_ROOT --stdout`, so the generator never shells out; on a zero `returncode`, write its captured `stdout` to the module's `HANDOFF` constant.
Then re-run `pytest tests/test_onboarding_bundle_contract.py`: only green bytes prove the checked-in file still matches its members.

```python
spec = importlib.util.spec_from_file_location("contract", REPO / "tests/test_onboarding_bundle_contract.py")
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
proc = mod._regenerate(Path(tempfile.mkdtemp())); assert proc.returncode == 0, proc.stderr
mod.HANDOFF.write_text(proc.stdout, encoding="utf-8")
```


## 2026-12-08 — FRONTEND TEST RECIPE in the worker sandbox (measured 2026-12...

FRONTEND TEST RECIPE in the worker sandbox (measured 2026-12-08, gen82/83). A JSX change is not verifiable until this runs — CI caught 5 stale URL assertions on a branch I handed over without it.

Runnable: node v20.19.2 / npm 9.2.0 / npx 9.2.0 exist in DockerCodeRunner. Each call gets a FRESH container, so the worktree has no node_modules — symlink it first:
`ln -sfn /workspace/web_ui/frontend/node_modules /workspace/.thoughtmachine/tmp/<wt>/web_ui/frontend/node_modules`
vitest also needs a writable TMPDIR or all 79 files error on `ENOENT mkdir /var/tmp/.../ssr`:
`TMPDIR=/workspace/.thoughtmachine/tmp/vtmp ./node_modules/.bin/vitest run`

HARD LIMIT: the worker tool cap is 420 s regardless of the requested timeout (measured: requested 480 → effective 420, `cut_by: agent_turn_restriction`; two calls died on it). The full suite (79 files / 928 tests) does NOT fit cold. Never run it. Filter by component name instead — positional args are filename filters:
`./node_modules/.bin/vitest run WorkerManagementPanel WorkerOutputPanel` → seconds, not minutes.
Always write the log to a FILE first (`> …/vtmp/sub.log 2>&1`) and grep it in the same or a later call: a kill then costs nothing, because the evidence survives.

Cheapest finding tool of all: a 13-second `grep -rn "instance_id=" src --include=*.jsx` located the exact stale assertions after two 7-minute runs had produced nothing. Grep before you run.

Ask-him-first alternative: the operator can run `npm test` in `web_ui/frontend` in ~80 s with warm caches — if the agent has already burned one capped call, that is the faster instrument.

LESSON: any change to a fetch URL needs its test assertions checked in the SAME pass, by grep for the URL fragment, before the branch is handed to the operator.

## Pre-push gate for doc commits (2026-12-12, from PR #668's 8 red checks)

Before pushing ANY commit that touches a doc or KB file, run in the changed tree:

    python -m pytest tests/test_onboarding_bundle_contract.py \
        tests/test_contracts_ledger_parity.py -q -p no:cacheprovider

Two facts that make this non-optional:
1. `HANDOFF.md` records a sha256 of every `MANIFEST` member's bytes. A doc edit without a
   re-recorded digest reds `test_every_recorded_hash_matches_the_file_on_disk` — and because that
   suite is replicated across 4 Python versions x 2 platforms + the Contract Gate, **one stale
   digest = 8 red required checks**. It looks like an infrastructure outage; it is one line.
2. Regenerating is not a safe blanket fix: `scripts/gen_handoff.py` and
   `test_queue_block_names_only_items_that_are_still_open` disagree about where the live queue
   ends (`## Archived`), so a full regeneration trades the digest failure for a queue failure.
   Patch the digest; do not regenerate-and-commit blindly.

`scripts/gen_handoff.py` runs WITHOUT a git binary via `--root/--dev-sha/--dev-subject/
--recent-file` (C34), which is what makes it usable inside a worker container. The dev facts it
must be given are the ones the test pins (`PINNED_DEV_SHA`/`PINNED_DEV_SUBJECT`), not the sha of
whatever `dev` currently is — the header line is pinned, so passing the real current dev sha
breaks `test_router_header_carries_the_pinned_git_facts`.

Worked example of the whole loop without branch switching: `git_write worktree_add` the branch to
`.worktrees/<name>`, have a worker edit + run the suite there (workers have no git binary, so they
cannot diff against HEAD — verify the diff with `git_read diff working_dir=<worktree>` yourself),
then `git_write commit` with `working_dir` set to the worktree. I keep HEAD and never disturb
another lane's checkout.

## 2026-12-13 — WORKER TOOLING, measured Gen 71 (2026-12-12). Four facts tha...

WORKER TOOLING, measured Gen 71 (2026-12-12). Four facts that cost wall-clock and one near-miss; all observed, not inferred.

1. WORKER TURNS ARE CAPPED NEAR 300 s, whatever you request. Dispatches with `timeout_seconds` 480 and 600 were both cut at ~300 s with `cut_by: "agent_turn_restriction"`, `timeout_triggered: true`, and the worker reporting "honest partial state". Asking for more than ~300 buys nothing; it does not raise the ceiling, it only makes the cut look unexpected. Budget the WORK, not the timeout: if a brief needs more than ~300 s of execution, split it.

2. A WORKER INSTANCE'S TOKEN BUDGET IS CUMULATIVE ACROSS `action="query"` CALLS. The same instance that answered at ~54k tokens answered the next query at ~94k and had only Respond/SummarizeTool/WorkingDocument left — `restriction_reason: "token"`, zero tool calls possible, 18 s "work" that produced nothing but a state document. Fix: `force=True` when the next task needs tools, even for a re-run of the same measurement. Parking state in a WorkingDocument is the correct fallback when budgets are exhausted mid-task.

3. BRIEF WIDTH IS THE COST DRIVER. Same worker, same repo: a narrow single-question brief cost 7 tool calls / 20.6k tokens / 142 s and returned exactly the six count lines plus status. A broad "investigate everything about X" brief cost 72-90 tool calls / 54-90k tokens and got cut. Write briefs as ONE decision or ONE measurement, with the sub-questions named so the worker cannot wander.

4. CHECK FOR AN EXISTING INSTRUMENT BEFORE COMMISSIONING ONE. I dispatched "add a test that pins host-execution spawn sites" without first searching for one; the worker found the census already existed (`tests/test_host_port_kill_switch.py` — sanctioned modules, explicit path→reason offenders with an anti-rot rule, per-file pinned counts, synthetic fixtures) plus a per-file verdict layer (`tests/test_tool_host_execution_gate.py`), both green. The near-miss was a 470-line duplicate that would have rotted against the original. Ask "does this control already exist?" as phase 1 of any invariant-test ticket, and require the worker to STOP and report if it does.

5. THE SHARED CHECKOUT'S HEAD MOVES UNDER YOU, INCLUDING BACKWARDS. Twice in one session a commit or a working tree was aimed at the wrong ref: once the commit landed on `dev`, once a stale instruction re-ran `git checkout -B <branch> <old-sha>` and rolled the whole working tree back to a pre-merge commit — silently removing every change merged after it. Symptoms: `git_read rev_parse HEAD` returns an unexpected sha; a test suite passes that should have been affected by newer work. Discipline: `git_read status` + `rev_parse HEAD` immediately before staging, and after any operator paste.

6. `git_read diff` takes a SINGLE path string in `file_path`. A LIST of paths silently returns "identical: true" — a false negative that looks like a clean tree. Single path also gives you the hunk headers you need to prove "docstring only" claims.

7. THE CLEVEREST RECEIPT AVAILABLE IS A CONTROL THAT BITES. A new pinning test that has only ever passed proves nothing. Requiring the worker to add a stub that the test MUST catch, record the failure text, then delete the stub and re-run green, is cheap (~1 min) and is the difference between "21 passed" and "21 passed and I know the pin works".

## Worker/substrate facts MEASURED 2026-12-13 (Gen 71, door-inventory branch)

- **Worker containers have NO `git` binary.** Both `git status` and `git check-ignore` exit 127 in the DockerCodeRunner sandbox. A worker asked to verify a working tree MUST use the `git_read`/`git_write` TOOLS; a brief that says "run git status" produces a struggle report, not a receipt.
- **`host_bash` is `banned` for workers** in this workspace (`Permission denied, requires host_bash:allow`). Every worker turn ends with that in `tool_issues`. Workers run pytest via the DockerCodeRunner `/workspace` mount instead — same tree, so counts are still valid, but say so when the receipt matters.
- **Turn cut is ~300 s regardless of requested timeout** (`cut_by: agent_turn_restriction`; a 300 s request was cut at 319.5 s wall). Fit the work to one turn.
- **Brief width predicts cost far better than task size.** Measured the same session: two-file exact-substitution brief = 14 calls/21k tokens/156 s; three-files-of-markdown = 11 calls/22k/19 s; five-site prose sweep = 62 calls/34k/264 s; a doc section rewrite = 44 calls/46k/319 s (cut). Narrow beats broad by ~5x.
- **`WorkerRuntimeLost` (`worker_runtime_process.py:1103`, process mode) recurs, and the file writes usually SURVIVE it.** Hit at `spawn_dispatch` after 62 s; the two docstring edits the worker had been asked for were already on disk and correct. Always `git_read status` + `diff` before re-dispatching a failed spawn — retrying blind can double-apply an edit.
- **A cut/timeout worker still returns its full report.** `status: "timeout"` came with complete content and a populated `meta.needs_direction`; read `meta` before assuming the work was lost.
- `git_read diff` takes a SINGLE path string; a LIST silently yields `identical: true`. `git_read log` rejects `format`. `git_read diff_cached` rejects `name_only`. `git_write` has no amend/reset/rebase — a wrong commit needs a follow-up commit, so VERIFY before committing, not after.

## Evidence Class gate — the append tool refuses untagged entries

[OPERATOR-RULED Gen 72] The KB migrates by ratchet-and-enforce, never big-bang. This is the enforcement half; the ratchet half is the existing size ratchet. No bulk pass, no re-tagging script.

### The rule
Every entry appended to the KB carries exactly one Evidence Class tag on its **first line**, in square brackets, drawn from this closed set:

- `[MEASURED]` — the author observed it directly this session: a command's output, a file's bytes, a test summary line. Another seat on the same tree could reproduce it.
- `[INFERRED]` — derived by reasoning from facts that were measured. The conclusion itself was not observed. When the claim is load-bearing, name the measured facts it rests on.
- `[OPERATOR-RULED]` — a human decision. A fact about intent, never evidence about machine behaviour; do not cite it as if it were.
- `[UNVERIFIED]` — recorded to be checked later. Carries an implicit expiry; treat as a hypothesis.

The append tool refuses anything else, and the refusal names the four classes and the remedy: re-tag it, or re-measure it first.

### Why the set is closed, and why the tag goes first
This repo's defect history is dominated by confident prose that was never measured, and by readers who could not tell which claims had been. A tag on the first line survives every truncated read, grep hit and summary line — precisely the places where a later seat decides whether to trust a claim or re-derive it. A tag at the end of an entry is a tag nobody reaches.

### What the tag is not
Not a confidence score: `[MEASURED]` about the wrong thing is still wrong, and a measured detail does not validate the conclusion drawn from it. Not a tier: tier governs who may read a document and how long it lives (tier 0–3); evidence class governs how the claim came to be known. A tier-1 document can hold `[UNVERIFIED]` claims and should say so.

### Migration stance
Untagged prose is left to rot. If a claim matters, a later seat re-measures it and appends a tagged entry; if it never mattered, it dies of neglect, which is the correct outcome and far cheaper than auditing it. Enforcement acts on *writes*, not on the archive, so the untagged mass shrinks only by supersession and never by conversion. Expect this to take generations. That is the design, not a shortfall.

### Known hazard — an ambiguous domain name
`lessons_learned` exists at both `personal/lessons_learned.md` and `project/lessons_learned.md`: same tier, same owner, one name. [MEASURED Gen 72] `append(domain='lessons_learned')` resolved to `personal/` silently and reported the path only afterwards. Until the resolver refuses ambiguity, read the echoed path on every append — a write to the wrong twin is a fork with no declared precedence. The hazard generalises to any domain name that collides across `personal/` and `project/`.

### The falsifier question
For any entry someone will *obey* — a rule, a ceiling, a prohibition — name how it could be shown wrong. An entry with no falsifier is not knowledge, it is a mood.

## 2026-12-14 — **[MEASURED 2026-xx] Frontend test env: two traps that waste...

**[MEASURED 2026-xx] Frontend test env: two traps that waste a worker turn.**

1. **TMPDIR must be overridden.** The container exports `TMPDIR=/var/tmp`, whose per-run vitest temp subdir is gone between invocations. Symptom: **88 collect errors, 0 tests collected**, first line `Error: ENOENT: no such file or directory, mkdir '/var/tmp/<random>/ssr'`. Fix: `mkdir -p /tmp/vtest && TMPDIR=/tmp/vtest npx vitest run`. Without this the run does not even start — do not misread it as a broken suite.
2. **Worktrees have no node_modules.** Before any `npx vitest` in `/workspace/wt/<name>`: `cd /workspace/wt/<name>/web_ui/frontend && ln -s /workspace/web_ui/frontend/node_modules node_modules` (symlink, never copy, never install).
3. Full-suite wall time ≈ **209s** (87 files, 1038 tests). Budget ≥240s worker timeout, or run targeted specs.
4. Git-free proof that a worktree change touched one file only: `diff -r /workspace/web_ui/frontend/src /workspace/wt/<name>/web_ui/frontend/src` — prints exactly the hunks you made.
5. Frontend test runner: `"test": "vitest run"` in `web_ui/frontend/package.json`. No lint/typecheck script exists.
