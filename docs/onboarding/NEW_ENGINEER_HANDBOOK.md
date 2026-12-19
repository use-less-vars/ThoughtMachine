# NEW ENGINEER HANDBOOK — ThoughtMachine

**Audience:** a competent Python/pytest engineer who has *never* seen this repository.
**Status of this document:** written from on-disk evidence only. Last source sweep: 2026-11-16, against the
working tree at `/workspace` (see §3 for why "the tree" is ambiguous here — the repository has no working
`git` binary in the worker containers, and a `.git` file of 0 bytes sits at the repo root).

---

## How to use this document

1. Read §1 (this page), §2 (what the system is) and §3 (repo map) before touching anything.
2. Read §4 (environment and dev loop) **before you run anything**. Section 4 contains the tooling traps that
   will otherwise cost you a day: exec-reaper SIGTERM (rc=143), the spurious `SystemExit` it injects into
   pytest, the absent `git`, and the memory ceiling.
3. Read §5 (auth boundary and trust harness) before you run **any** test under `tests/` or
   `web_ui/backend/tests/`. It is the most intricate machinery in the project and every test run touches it.
4. §6 is the test-suite map with real counts. §7 is the open-work queue. §8 is the trap list. §9 is how work
   is actually conducted here. §10 is the knowledge base. §11 is a glossary. §12 is your first week.

**Rule zero of this document:** where a fact could not be verified from a file, it says so. If you find a
statement marked `UNVERIFIED`, do not build on it silently — ask, or verify it yourself and correct this
file.

---

## Confidence legend

Every non-obvious claim in this document carries one of these tags. They are used consistently.

| Tag | Meaning | How you can check it |
|---|---|---|
| **VERIFIED** | Read directly out of a file on disk (or produced by a command the author ran), quoted or summarised faithfully. | The file path given next to the claim. |
| **REPORTED** | Stated in a project document (PRIORITIES.md, a KB note, a design doc) but not independently re-derived. The document is named. | Re-derive it; project documents go stale. |
| **UNVERIFIED** | Could not be confirmed from any file, or the sources disagree. Treat as a hypothesis. | Ask the maintainer. |

When a number exists in two places and they disagree, this document quotes both and says they disagree. It
never silently picks the more convenient one.

---

## The one-paragraph orientation

ThoughtMachine is a **local, self-hosted coding-agent harness**: an LLM agent loop (`agent/`) that calls
tools (`tools/`), runs code inside Docker containers (`infra/container_manager.py`,
`infra/resource_container_manager.py`), persists sessions to disk (`session/`), and is driven from a
browser UI through a FastAPI backend (`web_ui/backend/`) that sits behind an explicit security boundary
(`web_ui/backend/auth_boundary.py`, `security/`). Its knowledge base lives in `.thoughtmachine/knowledge/`
and is read/written by the agent itself. **Everything above is VERIFIED by the existence and content of
those paths; the detail follows in §2.**

---

## Table of contents

| § | Title | What it answers |
|---|---|---|
| 1 | Front matter (this file) | What this is, how to read it, confidence legend |
| 2 | What the system is | Product, components, module relationships |
| 3 | Repo map | Directory-by-directory walkthrough, resolved paths |
| 4 | Environment and dev loop | How to run things; the tooling traps and exact commands |
| 5 | The auth boundary and the trust harness | `TRUST_TEST_HARNESS`, the root `conftest.py`, the C76 opt-in flip |
| 6 | The test suite | Layout, counts, how to run subsets, how to read summaries |
| 7 | The open backlog | C-items from `PRIORITIES.md`, with status and "done" criteria |
| 8 | Known bugs, traps, live tooling problems | Product bugs vs environment problems |
| 9 | Working agreements | Probe-before-acting, mutation-verify-restore, census gates, briefs |
| 10 | The knowledge base | Domains, authority, staleness, mandatory reads |
| 11 | Glossary | Project-specific terms |
| 12 | First week checklist | Ordered actions and questions |

---

## A note on the repository's kinematic state

The tree you inherit is not a clean checkout. Three facts matter and are **VERIFIED**:

* `/workspace/.git` is a **0-byte regular file**, not a directory. `git` is not installed in the worker
  containers, so no history, no `git log`, no `git diff --cached` is available from inside them.
  (VERIFIED: `ls -la /workspace/.git` → `-rw-rw-r-- 1 agent agent 0 Oct 13 20:11 .git`.)
* There is a second copy of the code under `/workspace/.worktrees/` (for example
  `/workspace/.worktrees/c76-trust-harness/`). **Repo-wide greps include those copies and inflate
  counts.** `PRIORITIES.md` records a real case where including `.worktrees/` inflated a symbol count
  ~3x (57 vs 19) — see §7, C10. Always `--exclude-dir=.worktrees`.
* The repo root carries a large amount of scratch: hidden `.pytest-*.log`, `.c3*_pytest.log`,
  `.full3.log` (1.1 MB) and friends. They are **not** documentation. Do not read them first; they are
  historical run captures with names that only their authors understood. (VERIFIED: `ls -la /workspace`.)

Because there is no git, **every document that quotes a SHA is quoting a SHA it saw at some past time.**
SHA-stamped claims are dated snapshots, not live addresses. This document follows the project's own rule
from `PRIORITIES.md`: "Name symbols, not line numbers. When a line number is load-bearing … it is a dated
snapshot with a `verified at dev@<SHA>` stamp." (REPORTED: `.thoughtmachine/knowledge/project/PRIORITIES.md`,
"Rules" block at the top.)

---

# §2 — What the system is

## 2.1 The product in one paragraph

ThoughtMachine is a **single-user, self-hosted, container-backed coding agent**. You point it at a
workspace (a directory on the host), give it an LLM provider profile, and it runs a tool-calling agent loop
against that workspace. Tools are not just local Python: the heavy ones (run code, run a shell, run git, take
a screenshot) execute **inside Docker containers** that the system creates, labels, tracks, restarts, resizes
and eventually reaps. A FastAPI backend (`web_ui/backend/`) exposes the session to a browser UI
(`web_ui/frontend/`) over HTTP + WebSocket, and every one of those routes sits behind an explicit **auth
boundary** whose job is to refuse anything that did not come from a legitimate local client. The agent has a
**knowledge base** on disk it both reads and writes, and its conversation state is persisted per session so a
restarted process can resume. (VERIFIED by the paths named in §2.2–§2.8; the "single-user" framing is
**REPORTED** — the local gate and client-claim model in `web_ui/backend/local_gate.py` and
`web_ui/backend/auth_boundary.py` are built around one local operator.)

## 2.2 The agent loop

Resolved paths, all VERIFIED to exist:

* `/workspace/agent/core/agent.py` — the `Agent` class. Constructs the `ToolExecutor`, owns `AgentState`,
  runs the turn loop, handles reading/pause modes, restart and provider hot-swap.
* `/workspace/agent/core/tool_executor.py` — dispatch gate. `ToolExecutor` validates a tool name against
  `AgentState.is_tool_allowed(...)` before calling it. (REPORTED in `PRIORITIES.md` C22, which quotes
  `if not self.state.is_tool_allowed(tool_name)`.)
* `/workspace/agent/core/state.py` — `AgentState`. The permission/allow-list object. One instance is meant to
  be shared by the loop, the executor and the dispatch gate; C23 in `PRIORITIES.md` records the proof that on
  the direct and worker paths they do hold the *same* object, and lists the four paths that are unprobed.
* `/workspace/agent/core/llm_client.py`, `message.py`, `message_utils.py`, `stream_events.py`,
  `conversation_manager.py`, `token_counter.py`, `turn_transaction.py`, `worker_context.py`, `ir.py`,
  `debug_context.py` — provider client, message shapes, streaming events, history management, token
  accounting, per-turn transactional state, worker-thread context, intermediate representation, debug hooks.
* `/workspace/agent/events.py` — the event surface the agent emits (the UI and the event forwarder consume
  it: `/workspace/web_ui/backend/event_forwarder.py`).
* `/workspace/agent/controller/` — contains only `__init__.py` and `__pycache__`. **The controller class is
  not in this directory** despite the name. `PRIORITIES.md` refers to `Controller.resume()` (C27) and
  `_agent_enter_reading_mode(...)`. Where the `Controller` class actually lives: **UNVERIFIED — check with
  the maintainer** (do not assume it is `agent/controller/`; a grep for `class Controller` over
  `/workspace/agent` excluding `.worktrees` is the way to settle it).
* `/workspace/agent/cli/main.py` — CLI entry point. Also `agent/cli/logs.py`, `agent/cli/rag_commands.py`.
* `/workspace/agent/startup_health_check.py` — preflight health check (see C78 in §7: it performs two port
  probes and gives advisory output FAIL weight — REPORTED).
* `/workspace/agent/config/` — configuration system: `loader.py`, `service.py`, `config_manager.py`,
  `defaults.py`, `deep_merge.py`, `models.py`, `schema_manifest.json`, `session_config.py`,
  `provider_profile.py`, `risk_model.py`, `secret.py`, `vault_drift.py`, `workspace_purpose.py`,
  `presets.py`, `preset.py`, `audit.py`, plus `resource_catalog.json` / `resource_catalog.py`.
* `/workspace/agent/knowledge/` — `codebase_indexer.py`, `codebase_kb.py`, `global_kb.py`, `base.py`,
  `dependencies.py`. This is the read/write knowledge layer described in §10.
* `/workspace/agent/credentials/`, `/workspace/agent/models/`, `/workspace/agent/presenter/`,
  `/workspace/agent/logging/`, `/workspace/agent/logging_helpers.py`, `/workspace/agent/_log_root.py` —
  credential handling, data models, output presentation, log plumbing.

## 2.3 The tool layer

`/workspace/tools/` — one module per tool, all flat (VERIFIED: `ls tools/*.py`). The set as it exists today:

| Group | Modules |
|---|---|
| File / edit | `file_editor.py`, `apply_edits.py`, `refactor_tool.py`, `code_modifier.py`, `code_modifier_utils.py`, `file_mover.py`, `directory_creator.py`, `read_file_tool.py`, `read_file_confined_tool.py`, `file_preview_tool.py`, `file_summary_tool.py`, `field_viewer.py` |
| Search / inspect | `file_search_tool.py`, `glob_tool.py`, `directory_tree_tool.py`, `search_codebase.py`, `test_audit.py`, `ci_read_tool.py` |
| Execution | `docker_code_runner.py`, `host_bash_tool.py`, `sleep_tool.py`, `container_control.py` |
| VCS | `git_info_tool.py` (read-only surface), `git_write_tool.py` (write surface, permission-gated) |
| Agent control | `respond.py`, `thought.py`, `progress_report.py`, `summarize_tool.py`, `cancellation.py`, `capability_registry.py`, `base.py` |
| Knowledge / misc | `knowledge_base.py`, `datetime_tool.py`, `visual_tool.py`, `host_resource_policy.py`, `utils.py` |
| MCP | `mcp_client.py`, `mcp_manager.py`, `mcp_server_connect.py` |

Two structural facts a newcomer must internalise:

* **`tools/cancellation.py`** holds a `threading.local` cancellation token. `PRIORITIES.md` C10 is explicit:
  the token is bound once per turn *outside* every tool, so **no tool class exposes a cancellation API**;
  never write an assertion that assumes one does. (REPORTED, quoting `tools/cancellation.py:17` and
  `tools/workspace/worker_thread.py`.)
* **`tools/git_info_tool.py` is the read surface and `tools/git_write_tool.py` the write surface.** The
  write surface is gated on the session's effective `git` permission grain. Note C32 (§7): `git_read`
  selectors are silently ignored in some paths — REPORTED bug, still open.

## 2.4 Container execution

* `/workspace/infra/container_manager.py` — `ContainerManager`. Runs `exec_run` on a daemon thread and polls
  `is_interrupted()` every `_WAIT_SLICE_SECONDS = 0.5`, returning an *interrupted* payload
  (`exit_code -3`, `reason "turn_cancelled"`) when a cancel lands. Measured 0.501 s, 4/4 trials (REPORTED:
  `PRIORITIES.md` C10, quoting `infra/container_manager.py:2498` and `:2582` — dated snapshot).
  Its interrupted branch deliberately does **not** kill the process inside the container; the design comment
  says so (REPORTED: C11, quoting `:2611-2628` and the design note at `:2574-2581`).
* `/workspace/infra/resource_container_manager.py` — `ResourceContainerManager`. Three exec outcomes: success;
  timeout (kills the container but deliberately does not remove it, then raises `TimeoutError`); interrupted
  (returns a payload, container untouched). (REPORTED: C13.)
* Supporting modules: `infra/container_create.py`, `infra/container_destroy_audit.py`, `infra/container_env.py`,
  `infra/container_lifecycle.py`, `infra/container_registry.py`, `infra/containers/executor.py`,
  `infra/workspace_lifecycle_manager.py`.
* Container identity is recorded and reconciled separately: `/workspace/thoughtmachine/container_record/`
  (`api.py`, `drift.py`) — the "record vs live container" seam. Design docs:
  `/workspace/docs/container_record_design.md`, `/workspace/docs/container_registry_design.md`,
  `/workspace/docs/container_aggregate_envelope.md`, `/workspace/docs/container_p0_bug4_git_fallback.md`,
  `/workspace/docs/container_subsystem_audit.md`,
  `/workspace/docs/container_subsystem_target_architecture.md`.

## 2.5 The web UI backend

`/workspace/web_ui/backend/` (VERIFIED listing):

* `server.py` — FastAPI app assembly. `bridge.py` — the WebSocket/agent bridge. `event_forwarder.py` — agent
  events to the browser.
* Routes: `session_routes.py`, `workspace_routes.py`, `container_record_routes.py`, `config_routes.py`,
  `provider_routes.py`, `prompt_routes.py`, `addendum_routes.py`, `logging_routes.py`, `health_routes.py`,
  `global_routes.py`, `vault_repair_routes.py`, `onboarding_routes.py`.
* Boundary and security: `auth_boundary.py` (the subject of §5), `auth_token.py`, `local_gate.py`,
  `origin_policy.py`.
* State: `session_manager.py`, `config_manager.py`.
* `/workspace/web_ui/frontend/` — the browser client (Node toolchain; `node_modules/` and `node-bin/` exist
  at the repo root). `/workspace/web_ui/shared/` — shared types/schemas between the two.
* Frontend build gate: `/workspace/scripts/frontend_build_gate.py`.

## 2.6 The security boundary (product-level)

`/workspace/security/`:

* `security_gate.py` — the permission gate used at tool-dispatch time. `PRIORITIES.md` C2 explicitly makes
  reading this file the *first* step of that item ("does the child's `SecurityGate` input include workspace
  identity? If not, the test is vacuous"), so it is load-bearing.
* `admission_gate.py` — admission control. `gate_helpers.py`, `resource_catalog.py`,
  `sandboxed_execution.py`.
* Permission storage: `/workspace/thoughtmachine/permission_store.py`; capability declaration:
  `/workspace/thoughtmachine/workspace_capabilities.py`; host port chokepoint: `/workspace/thoughtmachine/host_port.py`.

## 2.7 Session persistence and the vault

* `/workspace/session/` — `store.py`, `models.py`, `session_registry.py`, `context_builder.py`,
  `history_provider.py`, `history_pruner.py`, `size_bounding.py`, `addendum.py`, `event_schema.py`,
  `lock.py`, `tool_presets.py`, `utils.py`.
* "The vault" = `/home/agent/.thoughtmachine/` (**UNVERIFIED for this machine — the standard location is
  `~/.thoughtmachine`; confirm with `CheckSystem` or `echo $HOME` before quoting a path**). Vault code:
  `/workspace/thoughtmachine/vault.py`, `vault_gc.py`, `vault_repair.py`. Design docs:
  `/workspace/docs/KB_POLICY.md`, `/workspace/docs/design-logging-audit.md`.
* Per-workspace container notes live at `<vault_root>/workspaces/<workspace_id>/container_notes.json`
  (REPORTED: docstring of the container tools; **UNVERIFIED from a file in this tree**).

## 2.8 LLM providers and presets

* `/workspace/llm_providers/` — `base.py`, `anthropic_provider.py`, `openai_compatible.py`, `factory.py`,
  `tool_converter.py`, `exceptions.py`.
* `/workspace/presets/default.yaml` — default preset. `/workspace/resources/` — the factory data that seeds a
  fresh install: `default_config.json`, `factory_defaults.json`, `default_providers.json`,
  `default_system_prompt.txt`, `engineer_system_prompt.txt`, `default_dockerfile.txt`,
  `git_resource_overlay_dockerfile.txt`, `worker_definition_schema.json`, `worker_templates/`,
  `global_kb/`, `githooks/`, `MANIFEST.json`, `checksystem_allowlist.json`.

## 2.9 How the pieces relate (the one diagram that matters)

```
 browser (web_ui/frontend)
      |  HTTP + WS
      v
 web_ui/backend/server.py  --- auth_boundary.py / local_gate.py / origin_policy.py  (REFUSE or pass)
      |                              ^
      v                              | every test that exercises a route goes through this
 web_ui/backend/bridge.py -> agent/core/agent.py (Agent)
                                 |  AgentState  (permission allow-list)
                                 v
                        agent/core/tool_executor.py  (dispatch gate)
                                 |
                 +---------------+-----------------+
                 v                                 v
        tools/ (pure-python tools)      infra/container_manager.py  -> Docker
                 |                                 |
                 v                                 v
        session/store.py (disk)          thoughtmachine/container_record/
                 |
                 v
        .thoughtmachine/knowledge/  (KB, read+write by the agent)
```

The tests do not spawn a browser. They drive the ASGI app **in-process** through a `TestClient`, which is why
the trust harness in §5 exists at all.

---

# §3 — Repo map

All paths are **resolved**. (VERIFIED by `ls -d /workspace/*/` plus directory listings, 2026-11-16.)

## 3.1 Top level, one directory at a time

| Path | What it is | Hand-written or generated |
|---|---|---|
| `/workspace/agent/` | The agent: loop, config, knowledge, presenter, CLI, credentials, models | hand-written |
| `/workspace/tools/` | One module per tool, flat (46 modules) | hand-written |
| `/workspace/infra/` | Container lifecycle, manager, registry, executors | hand-written |
| `/workspace/security/` | `security_gate.py`, `admission_gate.py`, sandboxing, resource catalog | hand-written |
| `/workspace/session/` | Session store, models, context building, history pruning, addendum | hand-written |
| `/workspace/thoughtmachine/` | Platform code: vault, permissions, container records, host ports, doctor, bootstrap | hand-written |
| `/workspace/web_ui/backend/` | FastAPI app, routes, auth boundary, bridge, event forwarder | hand-written |
| `/workspace/web_ui/frontend/` | Browser client (Node build) | source hand-written; build output generated |
| `/workspace/web_ui/shared/` | Types shared between backend and frontend | hand-written |
| `/workspace/llm_providers/` | Provider adapters + tool converter | hand-written |
| `/workspace/tests/` | Main test tree (536 `test_*.py`; see §6) | hand-written |
| `/workspace/docs/` | Design docs, contracts, audits, briefs | hand-written |
| `/workspace/resources/` | **Factory seed data** for a fresh install: default config, prompts, Dockerfiles, worker templates, global KB, githooks, `MANIFEST.json`, `checksystem_allowlist.json` | hand-written data, treated as product |
| `/workspace/presets/` | `default.yaml` only | hand-written |
| `/workspace/scripts/` | `full-check.sh`, `gen_handoff.py`, `doctor_checks.py`, `ci_assert_collected.py`, `ci_doctor_poller.py`, `frontend_build_gate.py`, `check_kb_staleness.sh`, `assert_check_only_not_vacuous.sh`, `build_onboarding.sh`, `generate_demo_gif.mjs` | hand-written |
| `/workspace/.thoughtmachine/` | The vault as seen from this repo: `knowledge/` (the KB), config/state | mixed — KB is rewritten at runtime |
| `/workspace/.worktrees/` | Extra checkouts, e.g. `c76-trust-harness/`. **Exclude from every grep.** | generated |
| `/workspace/.github/` | CI definitions | hand-written |
| `/workspace/node_modules/`, `/workspace/node-bin/` | Frontend toolchain | generated |
| `/workspace/chrome-libs/`, `/workspace/.ms-playwright/` | Browser deps for `tools/visual_tool.py` | generated |
| `/workspace/__pycache__/`, `/workspace/thoughtmachine.egg-info/` | Python artifacts | generated |
| `/workspace/logs/`, `/workspace/reports/`, `/workspace/scratch/`, `/workspace/temp/`, `/workspace/demo_output/` | Output and scratch. Not architecture. | generated |
| `/workspace/mcp_examples/` | Example MCP server definitions | hand-written |

## 3.2 What is ignored, and what that means

`/workspace/.gitignore` is **18,724 bytes** (VERIFIED) — long and curated; it accumulated over many
generations. It covers Python artifacts plus the generated trees above. **If you need to know whether a path
is ignored, read the file — do not assume.** Because `/workspace/.git` is a 0-byte file and the worker
containers have no `git` binary, you cannot ask git; the ignore file is the only authority.

## 3.3 Where the tests live

| Path | Role |
|---|---|
| `/workspace/conftest.py` | **The root conftest — the trust harness.** 7,204 bytes, sha256 `a8c194c0b2c72e0aff19333f7f8d9a2c07528928f126004b30dbb7f72e84a606` at this sweep (VERIFIED). Read §5 first. |
| `/workspace/tests/conftest.py` | The main tree's own fixtures. |
| `/workspace/tests/` (top level) | ~500 flat `test_*.py` modules, plus `assertions/`, `contract/`, `core/`, `docker/`, `docker_integration/`, `e2e/`, `integration/`, `mocks/`, `presenter/`, `providers/`, `puppet_llm/`, `security/`, `session/`, `tools/`, `trust/`, `web_ui/`, `workspace/` (VERIFIED). |
| `/workspace/tests/integration/` | 38 `*.py` (VERIFIED); collects 327 tests (§6). |
| `/workspace/web_ui/backend/tests/` | 19 `test_*.py` (VERIFIED); 300 passed + 5 xfailed (§6). |
| `/workspace/tests/docker/`, `/workspace/tests/docker_integration/`, `/workspace/tests/e2e/` | Need real Docker / browsers. **Expensive** — §6.4. |

## 3.4 Docs worth knowing by name

* `/workspace/docs/CONTRACTS.md` — 21,021 bytes; cross-module contracts (VERIFIED size).
* `/workspace/docs/MACHINE_INVARIANTS_AND_LORE.md` — 33,272 bytes; invariants and their rationale (VERIFIED).
* `/workspace/docs/ARCHITECTURE_MACHINE_MODEL.md`, `/workspace/docs/CONTROL_PLANE.md`,
  `/workspace/docs/CAPABILITIES.md`, `/workspace/docs/VISION_LEDGER.md`, `/workspace/docs/W11_NORTH_STAR.md`,
  `/workspace/docs/agent-core-spec.md`, `/workspace/docs/architecture-map.md` (+ `.html`),
  `/workspace/docs/KB_POLICY.md`, `/workspace/docs/LLM_quality insurance.md` (space in the filename).
* `/workspace/docs/design-auth-boundary.md` and `/workspace/docs/design-auth-layer.md` — the two design docs
  behind §5; they differ in emphasis.
* `/workspace/docs/audit-test-scaffolding-trust-boundary.md` — the audit that frames C76.
* `/workspace/audit-50k.md` — 51,583 bytes, repo-root audit, separate from `docs/` (VERIFIED).
* Subdirectories: `/workspace/docs/audit/`, `/workspace/docs/briefs/`, `/workspace/docs/ci/`,
  `/workspace/docs/decisions/`.

There is **no** `/workspace/PRIORITIES.md`. The queue is
`/workspace/.thoughtmachine/knowledge/project/PRIORITIES.md` (42,556 bytes; VERIFIED). A doc that says
"PRIORITIES.md at the root" is stale.

## 3.5 The two copies of the tree

`/workspace/.worktrees/` holds additional checkouts used for isolated work. They are **full copies**, so
recursive greps double/triple counts and can make you fix the wrong file. Concrete evidence from this repo:
`PRIORITIES.md` C10 records a repo-wide grep for `bind_turn_cancel` returning **57 hits including
`.worktrees/` vs 19 excluding it** (~3x inflation). Always pass `--exclude-dir=.worktrees`, and when you edit,
confirm you are editing `/workspace/...` and not `/workspace/.worktrees/...`.

---

# §4 — Environment and dev loop

This section exists because the *environment* will break your work long before the code will.

## 4.1 Interpreter and constraints

* `python3` is **3.12.15** (REPORTED: stated in the task briefs; confirm with `python3 -VV`).
* **No `.venv`.** Dependencies are importable from the system interpreter; do not create or use a virtualenv.
* **No `git` in worker containers.** `/workspace/.git` is a **0-byte file** (VERIFIED). Consequences:
  `scripts/gen_handoff.py` cannot run (C34, §7); no `git log`/`git diff`; any SHA you see in a document is a
  past observation and cannot be re-resolved.
* **No `rg` (ripgrep).** Use `grep -rn --include=*.py --exclude-dir=.worktrees` or `FileSearchTool`.
* Scratch output goes to `/workspace/logs/`. Never `/tmp`, never `/dev/shm`.

## 4.2 The container you are sitting in

1. `/workspace` is a **shared volume**: files survive exec calls *and* container restarts. Losing the
   container is annoying, not fatal.
2. The container has a **memory limit** (commonly 512 MB for agent containers). Exceeding it OOM-kills the
   whole container mid-command. The host doing this under real load is backlog item **C88** (§7).

Practical rule: **one pytest process at a time, ever.** "Run two suites in parallel to save time" is exactly
the pattern C88 records as having killed the backend.

## 4.3 TRAP #1 — the exec reaper SIGTERMs your process group (rc=143)

`ContainerExecTool` / `DockerCodeRunner` are wrapped by a **reaper** that sends `SIGTERM` to the process group
of whatever you launched, *even when memory is fine*. Symptom: a command dies with **`exit_code 143`**
(128+15) partway through, with no traceback of its own. Backlog item **C90** (REPORTED, `PRIORITIES.md`:
"Exec Reaper SIGTERM. `ContainerExecTool`/`DockerCodeRunner` reaper kills the process group (rc=143) even on
low memory. Workaround: run via `setsid` and ignore SIGTERM. See `logs/5b_sigterm_finding.md`.").

The second-order effect matters more than the first: **the product's own SIGTERM handler runs inside your
pytest process.** ThoughtMachine installs a SIGTERM handler for shutdown/drain; when the reaper signals the
group it executes *in-process*, and pytest converts the resulting teardown into a **spurious `SystemExit`
failure** that has nothing to do with your code. (REPORTED across generations in the worker notes; the exact
handler symbol is **UNVERIFIED — check with the maintainer** before naming it in an assertion.)

### The workaround, exactly

Detach from the reaper's process group with `setsid`, redirect to a log, read the log in a *separate* call:

```bash
cd /workspace && mkdir -p logs
printf '%s\n' 'myrun|tests/test_example.py -q' > logs/my_tasks.txt
( PYTHONPATH=$PWD/logs/protect setsid nohup python3 logs/5b_batch.py logs/my_tasks.txt 2 \
    > logs/my_run_stdout.txt 2>&1 < /dev/null & )
sleep 20
cat logs/my_run_stdout.txt
```

`logs/5b_batch.py` is the existing batch runner: it reads `name|args` lines, runs each as a pytest subprocess,
writes `logs/<name>.txt`, and prints one summary line per entry in the shape
`<name> attempt=<n> rc=<n> <secs>s summary=True | <pytest's last line>` (VERIFIED by use).

Three hard-won rules:

* **Never pipe pytest output through `tail`/`grep`/`head`.** Redirect to a file, then read the file. Piping can
  truncate on SIGPIPE and hide the failing test.
* **`PYTHONPATH=$PWD/logs/protect` is part of the incantation.** A `logs/protect/` directory shadows something
  the suite would otherwise import. (VERIFIED as required by the working recipe; *which* module is shadowed is
  **UNVERIFIED — inspect `/workspace/logs/protect/`.**)
* **Keep every exec call short.** `ContainerExecTool`'s default timeout is **30 s and on timeout it kills the
  container**, not just the command. Poll with `sleep 20`-`sleep 25` per call; never `sleep 60`. If you do kill
  it, `ContainerRestartTool` restores it with `/workspace` intact — but any detached run that had not yet
  flushed its log is lost. (VERIFIED the hard way, twice.)

Also: **keep each shell command under roughly 10-12 kB.** A very large heredoc can be truncated in transit, in
which case python waits forever for the heredoc terminator and your call dies on the timeout. Write big files
in several medium appends.

## 4.4 TRAP #2 — the memory ceiling

Measured numbers from this project (VERIFIED by runs whose logs are quoted in §6):

| Run | Wall time | Fits 512 MB? |
|---|---|---|
| `web_ui/backend/tests/` | ~14 s | yes |
| 26-file "swept set" (one process) | ~55 s | yes |
| `tests/integration/` (whole dir) | ~110 s | yes |
| all of `/workspace/tests/` (~6,000 test functions) | **not attempted** | **no — do not try** |

If the container dies with "container … is not running" and no traceback, suspect OOM; `ContainerStatusTool`
reports an `oom_killed` field. Recover with `ContainerRestartTool`.

## 4.5 TRAP #3 — there is no merge in the agent git tooling

`/workspace/tools/git_write_tool.py` exposes exactly: `commit, init, clone, push, branch_create, checkout,
stage, unstage, worktree_add, worktree_remove, stash_push, stash_pop, stash_drop` (VERIFIED from its
operation enum). There is **no `merge`, `fetch`, `pull`, `rebase`, or `reset`**. So:

* An agent cannot merge a branch here. Work either lands directly on the main line or waits for a human with a
  real git client.
* In worker containers there is no git binary at all, so even `commit` may be unavailable. Do not plan around
  history.

## 4.6 Commands that do work here

```bash
pwd; ls -la /workspace | head -40         # orientation
python3 -VV                               # interpreter

# structure of a module without importing it
python3 - <<'EOF'
import ast
p='/workspace/conftest.py'; src=open(p).read(); tree=ast.parse(src)
print(len(src.splitlines()),'lines')
for n in tree.body:
    if isinstance(n,(ast.FunctionDef,ast.ClassDef)): print(n.lineno,type(n).__name__,n.name)
EOF

# counts without running anything
grep -rc "def test_" /workspace/tests --include=test_*.py | awk -F: '{s+=$2} END {print s}'

# single test / file / directory
python3 -m pytest /workspace/tests/test_foo.py::test_bar -q
python3 -m pytest /workspace/tests/test_foo.py -q
python3 -m pytest /workspace/tests/integration -q
```

Prefer the detached manifest route (§4.3) for anything that takes more than a few seconds, so a reaper
SIGTERM cannot be mistaken for a product failure.

## 4.7 What "green" looks like

Evidence is pytest's **own summary line** and `rc=0`:

```
326 passed, 1 skipped, 30 warnings in 112.04s (0:01:52)
```

Read the summary, not the dots: `x` = xfail (expected failure, fine), `X` = xpass (unexpected pass — a failure
under `xfail_strict`), `s` = skip, `F` = fail, `E` = error. Do not accept an agent's (or your own) claim that
"it passed" without the summary line and the rc.

---

# §5 — The auth boundary and the trust harness

This is the longest section in the handbook, and the one most likely to decide whether your first week is
pleasant. Read it before you touch a test that talks to the HTTP API.

## 5.1 Why a boundary exists at all

ThoughtMachine runs a **local web server** (`web_ui/backend/`) that a browser talks to, and the same process
tree also lets **agents** run tools — bash, file edits, docker, browser automation. Those two facts together
are a security problem: anything that can reach the loopback port can, in principle, ask the machine to run
things. So the backend refuses to serve requests that are not demonstrably from a legitimate client.

Three properties have to hold at once:

1. **A real user in a real browser must just work** — no "log in to localhost" ritual.
2. **A hostile local process must not be able to drive the machine** — a random script on the same box must not
   be able to POST `/api/execute` merely because it is on the same host.
3. **The test suite must still be able to test the API** — several hundred tests need to issue authenticated
   requests, and the suite must not need a browser, a login dance, or a network listener per test.

Property 3 is where the *trust harness* comes in, and where the current open bug list is concentrated.

## 5.2 The four modules of the boundary

All four live in **`web_ui/backend/`** (VERIFIED as files; treat the descriptions below as orientation and
confirm specifics against the module docstrings, which are the authority):

| Module | Responsibility (orientation) |
|---|---|
| `auth_boundary.py` | The decision point. Owns the module-level switch `TRUST_TEST_HARNESS` and the service that arms it (`enable_test_harness_trust`, named in the worktree `conftest.py`'s `hasattr` filter). |
| `auth_token.py` | Token minting/validation — the thing a legitimately-launched frontend receives and presents. |
| `local_gate.py` | Loopback/local-client gating: what evidence proves "this really is the operator's own client". |
| `origin_policy.py` | `Origin` / `Referer` / host policy — the browser-side half of the same question (a hostile *page* in a real browser is a different attacker from a hostile *process*). |

The design intent is documented at:

* `/workspace/docs/design-auth-boundary.md`
* `/workspace/docs/design-auth-layer.md`
* `/workspace/docs/audit-test-scaffolding-trust-boundary.md`  ← the audit that names the test-scaffolding
  weakness; read this one if you are touching the harness.

**Corollary you must internalise:** the boundary is *deliberately* a chokepoint. If you add a code path that
serves requests without passing through it, you have created a security bug, not a feature. (The same shape of
mistake, one layer down, is backlog item **C74**: `tools/mcp_client.py` shells out around the host-port
chokepoint, §7.)

## 5.3 `TRUST_TEST_HARNESS`, and why it is dangerous

`auth_boundary.TRUST_TEST_HARNESS` is a **module-global boolean**. When it is `True`, the boundary accepts
requests that would otherwise be rejected — because a test process cannot present browser-grade evidence.

Read that sentence again, because it is the whole of §5:

> Turning `TRUST_TEST_HARNESS` on **disables the product's security control for the entire process**, for as
> long as it is on.

That is acceptable only if the window in which it is on is exactly the window in which tests are running, and
nothing else in the process is doing real work. Which means the correctness question is never "does the suite
pass?" — the suite will pass much more easily with the harness on. The correctness question is:

> *Is the harness on only during tests, and is it off for every code path that is not a test?*

Backlog item **C76** — "TRUST_TEST_HARNESS ON for entire suite" — is precisely that question, and §5.5 is its
current state. C76 is also listed separately as "Verify Worker Trust Boundary", i.e. the same question asked
about **worker** processes rather than the main server.

## 5.4 The two places the switch gets armed

The harness is armed from `conftest.py`, and there are **two** conftest copies that matter:

1. **`/workspace/conftest.py`** — the root, collected by anything run from the repo root.
2. **`<worktree>/conftest.py`** — every worktree has its own copy, and it is a *different file*, not a symlink.
   The one under discussion is `/workspace/.worktrees/c76-trust-harness/conftest.py`.

If you are ever debugging "why is trust on/off when I run X?", the answer is *which conftest got collected*.
Check with `python3 -m pytest --collect-only -q <target> | head` from the directory you actually care about, or
print `conftest.__file__` from a test.

## 5.5 The flip: C76 in detail

Historically the suite armed the harness **for the entire session** — one fixture, one `True`, one `False` at
teardown. That is the cheapest thing that works and it is exactly what C76 says is wrong: for the whole
session, every test that does *not* need the harness is also running with the security control disabled, so a
test that is supposed to prove "unauthenticated request is rejected" is instead proving nothing.

The fix ("the flip") is: **default the harness OFF, and arm it only for tests that explicitly ask for it** via
a pytest marker. Two states of the root conftest now exist in the tree, and you must know which one you are
looking at.

### State A — root `/workspace/conftest.py` (PRE-flip)

VERIFIED: 7,204 bytes, sha256
`a8c194c0b2c72e0aff19333f7f8d9a2c07528928f126004b30dbb7f72e84a606`.

The relevant machinery, by line (line numbers are VERIFIED against that exact byte image and are for
orientation only — name symbols, not lines, when you write anything durable):

| Line | Symbol / statement | What it does |
|---|---|---|
| 59 | `_suite_trust = {"value": False}` | the module-level state, a dict so it can be mutated |
| 64 | `suite_trust_value()` | getter |
| 67 | `set_suite_trust_value(...)` | setter |
| 89 | `_apply_suite_trust(module)` | pushes the current value into one `auth_boundary` module object |
| 113 | `_apply_suite_trust(...)` | called from inside the **import hook**, so any later-imported copy is consistent |
| 147 | `_apply_suite_trust(auth_boundary)` | applies to the copy conftest itself imported |
| 153 | session fixture docstring | still says: "Enable `auth_boundary.TRUST_TEST_HARNESS` for the whole session … **no test should have to remember to ask for it**" |
| 163 | `set_suite_trust_value(True)` | **arms the harness for the whole session** |
| 169 | (finally) restore | puts it back at teardown |

Note what is **absent** from this file: there is **no** `_harness_trust_for_marked_tests` fixture and **no**
`get_closest_marker` call anywhere in it. So this copy cannot express "per-test opt-in" at all. It is the
pre-flip image, and the docstring at 153 is the doctrine the flip is replacing.

### State B — `/workspace/.worktrees/c76-trust-harness/conftest.py` (POST-flip)

VERIFIED: 12,875 bytes, sha256
`16ceb2c32ad2f636162eaaea17eea85cdd6690067552c822570698f79029a7c9`, mtime `2026-11-16 23:58:50`.

**Honest discrepancy, recorded deliberately:** an earlier verification run of this same session measured this
file as sha `5384a31791f84282270538907b3154b010f034b2f0f8b8fd6b9467dee6ec7128` at mtime `2026-11-16 23:21:12`.
The file changed again between the two observations. Both shas are reported rather than picking a winner; if
you are auditing the flip, re-hash the file yourself and treat **both** of these as historical snapshots. This
is the normal state of a worktree under active edit, and it is why PRIORITIES.md requires dated snapshots
(`verified at dev@<SHA>`) rather than bare claims.

What the post-flip copy contains (VERIFIED by line):

| Line | Symbol | What it does |
|---|---|---|
| 177 | `set_suite_trust_value(False)` | **the flip itself** — the session default is now OFF |
| 237 | `_boundary_modules()` | returns **every live copy** of the boundary module in the process |
| 276 | `if request.node.get_closest_marker("trust_harness") is None:` then `yield; return` | the per-test gate: unmarked tests run with the harness **off** |
| 280 | `modules = _boundary_modules()` | snapshot the copies |
| 281 | `previous = [(module, module.TRUST_TEST_HARNESS) for module in modules]` | remember each copy's value |
| 282 | `previous_suite = suite_trust_value()` | remember the suite-level value too |
| 284 | `set_suite_trust_value(True)` | arm for *this test only* |
| 285–286 | arm loop | push `True` into every module copy |
| 289–290 | (finally) restore per-module flags | put each copy back to `previous` |
| 291 | `set_suite_trust_value(previous_suite)` | restore the suite value |

Three design points worth understanding, because they are the whole content of the fix:

1. **`False` is the default, `True` is opt-in.** A new test is unprivileged unless it says otherwise. Failure
   mode is therefore *loud* (a 401 in a test that forgot the marker) rather than *silent* (a security control
   off and nobody noticing).
2. **Restoration is per-module, from a snapshot.** Not "set False at the end" — the fixture restores *exactly
   what was there*, so nesting or ordering cannot corrupt the global.
3. **It touches every live copy, not one** (see 5.6).

## 5.6 Why `_boundary_modules()` exists — the module-identity trap

A naive fix would be `import auth_boundary; auth_boundary.TRUST_TEST_HARNESS = True`. That is wrong here, and
the reason is worth an entire paragraph because the same trap appears elsewhere in this codebase.

`TRUST_TEST_HARNESS` is a **module global**, and a module global lives in *one module object*. Python does not
guarantee there is exactly one module object for a given source file:

* the test suite loads the backend through **two** import namespaces (`web_ui.backend.auth_boundary` and
  `auth_boundary`, depending on `sys.path`), which yields **two distinct module objects** with the same file;
* an **import hook** in `conftest.py` (line 113, pre-flip image) exists precisely because late imports produce
  fresh copies;
* reloads / `importlib.reload` and the server's own startup path can produce more;
* **C77** records a sibling bug where a test file *poisons `sys.modules` at collection time*
  (`web_ui/backend/tests/test_bridge_dedup.py`), i.e. module-object identity is not a theoretical worry here.

If you arm the copy **you** imported and the request handler consults a **different** copy, the harness appears
to be on and does nothing — and you get a 401 from a test that "obviously" set the flag. Conversely, restoring
only your copy leaves another copy armed for the rest of the session. That is precisely C76 again, one layer
down.

So `_boundary_modules()` (line 237) enumerates *every* live copy:

* start from the boundary you know (`_live_boundary()`), add the module conftest imported, then sweep
  `gc.get_objects()` for the rest;
* filter to actual `types.ModuleType` instances whose `__name__` equals the conftest's `_TARGET_MODULE`
  constant and which expose `enable_test_harness_trust` — i.e. it identifies the boundary *by capability*,
  not by name alone;
* de-duplicate **by identity** (`id`), so the same object cannot be armed twice or restored twice out of
  order.

The `gc.get_objects()` sweep is deliberate and slightly alarming: it is the only reliable way to find a module
object that nothing references by a name you know. Do not "simplify" it without reproducing the two-namespace
failure first — and note that the exact value of `_TARGET_MODULE` is **UNVERIFIED in this handbook**: read it
from the file.

## 5.7 How to write a test that needs the harness

```python
import pytest
from web_ui.backend import auth_boundary

@pytest.mark.trust_harness          # <-- opt in; without this the request will be rejected
def test_endpoint_returns_payload(client):
    ...
```

Rules that follow from the flip:

* **A test that intentionally exercises the boundary must NOT be marked.** Its whole value is that it runs
  unprivileged. If you find yourself adding the marker to make an auth-rejection test pass, you have deleted
  the test.
* **A test that is testing something else through the HTTP API must be marked**, and if it fails with 401 after
  an unrelated change, the first question is "did the marker survive?" not "is the boundary broken?".
* Prefer marking the **smallest** unit: a single test function. Marking a whole module arms the harness for
  every test in it, including any that claim to check rejection.
* Never set `TRUST_TEST_HARNESS` or call `set_suite_trust_value()` from *inside a test*. The fixture owns the
  global; a test that mutates it leaks into everything that follows. (This is the class of bug the audit doc
  `docs/audit-test-scaffolding-trust-boundary.md` is about; also the shape of C77.)

## 5.8 The evidence that the flip works

The flip is not "believed correct", it is **measured** — three runs, each in its own process, each with a
pytest summary line and `rc=0` (logs preserved under `.worktrees/c76-trust-harness/logs/`):

| Target | Result | Notes |
|---|---|---|
| 26-file "swept set", single process | `257 passed, 26 warnings in 54.53s` | **before** the fix this same set was `16 failed / 241 passed` |
| `tests/integration/` | `326 passed, 1 skipped, 30 warnings in 112.04s (0:01:52)` | skip is environmental: `SKIPPED [1] tests/integration/test_server_health.py:104: git binary not available in CI sandbox` |
| `web_ui/backend/tests/` | `300 passed, 5 xfailed, 35 warnings in 12.72s` | the 5 xfails are expected, not new |

**The 16 → 0 delta is the important number.** Sixteen tests were failing *because* the suite-wide harness was
masking/confusing them; with per-test opt-in they pass. That is the strongest available evidence that the old
default was not merely impure but actively wrong.

The single skip deserves its own note: it is not a trust problem at all, it is **C34** — `gen_handoff.py` and
friends need a `git` binary, and the sandbox has none (§4.1). Do not "fix" that skip by making the test pass
without git; it is reporting a real environmental dependency.

## 5.9 The pre-flip reference copy, and how to diff the two states

`/workspace/logs/conftest_prefix_phase2biii.py` is a preserved pre-flip snapshot:

* 253 lines, 11,153 bytes, sha256
  `5aeb59e88a3c2fac0ca98c007768fabf23b989208385d9bf0b955087a202b8bd`;
* and `/workspace/logs/p2biii_conftest.diff` (127 lines, **5 hunks**) is the saved diff against it. The five
  hunks, in order:

1. `gc` / `types` imports added (needed by `_boundary_modules()`);
2. the session fixture: docstring rewritten and the two `True` → `False` lines (the flip proper);
3. two **wording-only** hunks (comments/docstrings; no behaviour);
4. `_boundary_modules()` added;
5. the per-test marker fixture added.

Hunk 3 matters when you review a trust change: **wording-only hunks are where a real behaviour change hides.**
Read the diff, do not read the summary of the diff.

## 5.10 If the trust harness bites you: a triage order

1. **Which conftest?** Root vs worktree (§5.4). Print the path.
2. **Is the marker there?** `grep -n "trust_harness" <your file>` and check it is on the right function.
3. **Is the module copy the same one?** Add a temporary assert that
   `auth_boundary.TRUST_TEST_HARNESS is True` inside the test — if that fails, you are looking at a second
   module object (§5.6).
4. **Did something poison `sys.modules`?** C77 (`test_bridge_dedup.py` at collection). Run the suspect file
   alone; if it passes alone and fails in the suite, this is your bug.
5. **Did the reaper SIGTERM you?** rc=143 / spurious `SystemExit` → §4.3, not a trust bug.
6. **Only then** suspect the boundary itself, and if you do, say so with a reproduction — C76-class bugs have
   been "fixed" by loosening the boundary before, which is the worst possible outcome.

## 5.11 The invariants of §5, stated flatly

1. Trust OFF is the default; ON is opt-in per test, via the `trust_harness` marker.
2. Tests that prove rejection must run unprivileged — never mark them.
3. The global is owned by one fixture; nothing else may write it.
4. Restoration is per-module-object, from a snapshot, in a `finally`.
5. "The suite is green" is not evidence about the security posture; only the default state is.
6. A green run without a summary line and `rc=0` is not evidence at all.

---

# §6 — The test suite

## 6.1 Its shape, in numbers

All counts VERIFIED by file/grep inspection (no test was executed to produce them):

| Location | Size | What lives there |
|---|---|---|
| `/workspace/tests/` | **536** files named `test_*.py`, **6,076** occurrences of `def test_` | the bulk of the suite: unit + behavioural tests for agent, tools, session, security |
| `/workspace/tests/integration/` | **38** `.py` files, collecting **327** tests | end-to-end-ish tests; includes `test_server_health.py` |
| `/workspace/tests/trust/` | (directory) | the tests that specifically exercise the auth boundary — read §5 before editing |
| `/workspace/web_ui/backend/tests/` | **19** files, **263** `def test_` | the HTTP layer, clients, bridge/dedup, event plumbing |
| `web_ui/frontend/src` | — | **no JS test runner wired into the Python suite** (VERIFIED only in the sense that the backend suite does not run one; do not assume a `npm test` gate exists) |

Consequence: **the full suite is not runnable in a worker container** (§4.4). 6,000-odd test functions in one
process does not fit; and there is a documented cap on what the pre-commit gate even touches — **C31**: the
pre-commit gate covers roughly **630 of ~6,482** tests. So "green locally" and "green in the gate" and "green
everywhere" are three different claims. Say which one you mean.

## 6.2 The layers, and what each one is for

Run them in increasing cost. This ordering is the practical content of this section.

| Layer | Command | Typical | Use it for |
|---|---|---|---|
| single test | `python3 -m pytest tests/test_x.py::test_y -q` | <1 s | red/green on one behaviour |
| single file | `python3 -m pytest tests/test_x.py -q` | ~1–5 s | a module's own tests |
| backend | `python3 -m pytest web_ui/backend/tests -q` | **12.72 s** | anything touching the HTTP layer |
| swept set (26 files, one process) | via batch runner, §6.5 | **54.53 s** | the files most likely coupled to your change |
| integration | `python3 -m pytest tests/integration -q` | **110–112 s** | before you claim a change is done |
| everything | — | — | **do not**; see C88/OOM and §4.4 |

The three timings in bold are measured (log-backed, §5.8). Treat them as budgets, not as trivia: a
single-file test that takes 30 s is a bug, and a change that makes `web_ui/backend/tests` go from 13 s to 60 s
will get reverted regardless of whether it is correct.

## 6.3 Non-negotiable test rules

These are the rules that this codebase actually enforces on you, distilled from the failures recorded in
`PRIORITIES.md` and the lessons files:

1. **A test must not depend on the suite's order.** If it passes alone and fails in the suite (or vice versa),
   the test is broken even if the product is fine. Two known instances of exactly this class: **C77** (a test
   file poisoning `sys.modules` at collection) and the 16 failures that the suite-wide trust harness used to
   cause (§5.8).
2. **A test must not depend on a global it did not set itself.** The `TRUST_TEST_HARNESS` saga is the canonical
   example: a suite-wide flag made every auth test meaningless. See §5.3.
3. **Never assert a margin equal to the production constant you are measuring.** From C10: the assertion in the
   cancel-promptness test must be *looser* than `_WAIT_SLICE_SECONDS = 0.5` (measured 0.501 s, 4/4 runs) — if
   your tolerance equals the constant, the test is a coin flip on a loaded machine.
4. **Name the symbol, not the line number.** Line numbers rot; `PRIORITIES.md` forbids them for that reason
   (§7.1). If a test message says "line 1233", it will be wrong next week.
5. **Skip loudly and for a stated environmental reason.** The model skip in this tree is
   `tests/integration/test_server_health.py:104` — "git binary not available in CI sandbox". One `pytest.skip()`
   with a message, at the narrowest point. A module-level skip (as in
   `tests/test_worker_runtime_cross_workspace.py`, per C2) hides an entire file; only acceptable while the
   `blocked` item is real.
6. **Never widen a test to make it pass.** If a security test fails, the answer is a product fix or a documented
   `blocked` item, not a relaxed assertion. C75 is the cautionary case: an AST guard was *parked* because **3 of
   its 4 tests fail on an untouched checkout** — parking was honest; deleting the failures would not have been.
7. **Do not run the suite to "see what happens".** Cost is real (OOM, §4.4), and an unattributed red run costs
   the next person an hour.
8. **A run counts only with a summary line and `rc=0`.** `326 passed, 1 skipped …` yes; "looks green" no.

## 6.4 Fixtures, markers, and the shape of a good test here

* **Prefer a real object to a mock**, and a fake to a magic mock. The interesting bugs in this repo are
  *seam* bugs — state passed between supervisor and worker (C86), a tool constructed with `state=None` (C22) —
  and a mock that returns 200 papers over exactly those.
* **A subprocess is an integration test**, not a unit test. `import subprocess` inside a test means you depend
  on the *sandbox's* binaries (no git! §4.1).
* **Anything that binds a port is slow and flaky.** Prefer the in-process app client; where a port is
  unavoidable, let the OS choose it (port 0) rather than hard-coding.
* **Mark trust explicitly** when you go through the boundary: `@pytest.mark.trust_harness` (§5.7). Do not mark
  tests that assert rejection.
* Keep the *arrange* section boring. A test whose setup needs three paragraphs is testing the setup.

## 6.5 The batch runner (the way to run anything slow)

Because the exec reaper can SIGTERM your process group (C90, §4.3), long runs are launched **detached** from a
manifest file:

```bash
cd /workspace && mkdir -p logs
cat > logs/my_tasks.txt <<'EOF'
backend|web_ui/backend/tests -q
integ|tests/integration -q
EOF
( PYTHONPATH=$PWD/logs/protect setsid nohup python3 logs/5b_batch.py logs/my_tasks.txt 2 \
    > logs/my_run_stdout.txt 2>&1 < /dev/null & )
sleep 25
cat logs/my_run_stdout.txt
```

Each finished entry prints one line: `<name> attempt=<n> rc=<n> <secs>s summary=True | <pytest summary>`.
Per-run logs land in `logs/<name>.txt`. Read those files; do not pipe pytest through `tail` (§4.3).

**Two suites, sequentially, never in parallel.** Parallel pytest processes is how the backend container gets
OOM-killed (C88).

## 6.6 Adding a test: the checklist

1. Find the *closest existing* test file; put the test beside its siblings rather than inventing a new file.
2. One behaviour per test; the name should state the behaviour, not the method (`test_rejects_origin_null`,
   not `test_check_2`).
3. Assert on the observable contract (status, exit code, returned dict), not on internal call order.
4. If it needs the auth boundary, mark it (§5.7); if it asserts rejection, do **not**.
5. If it needs `git`, a browser, a port, or >5 s, say so in the docstring — those are the four things that
   break in CI.
6. Run it **alone**, then its **file**, then the layer. Three greens, cheapest first.
7. If it is flaky, delete it or fix the flakiness. A flaky test is worse than no test because it trains people
   to re-run.
8. Never leave a `sleep()` in a test as a synchronisation device. If you must wait, poll a condition with a
   timeout, and give the timeout a *reason* in the message.

## 6.7 Where the suite is known to be thin

Useful to know so you do not mistake silence for coverage:

* **`scripts/gen_handoff.py`** — **C37**: untested. **C33**: parser defects. **C34**: needs a git binary, which
  CI lacks, so it cannot be tested there as written. Anything you believe about handoff generation is currently
  unverified by tests.
* **`tools/mcp_client.py`** — **C74**: bypasses the host-port chokepoint; roughly eleven other unadjudicated
  `import subprocess` sites exist. The suite does not pin this.
* **Control-plane paths** — **C23**: four unprobed paths, with the contract tags
  `[CONTROL_PLANE_STATE]`, `[CONTROL_PLANE_PAUSE]`, `[CONTROL_PLANE_GATE]`, `[CONTROL_PLANE_RESTART]`,
  `[CONTROL_PLANE_CONTROLLER]`, `[CONTROL_PLANE_WORKER_CLEAR]` marking what *should* be probed. If you grep for
  those tags you will find the intended shape.
* **Worker trust boundary** — the second C76 entry: the same question as §5, asked of worker processes, still
  open.
* **Tool wrapping** — **C75**: the AST guard that would stop tools being wrapped unsafely is parked.

## 6.8 Reading a failure

* `E` at collection = import error; run that file alone. Suspect C77-class `sys.modules` poisoning.
* `F` with a 401/403 = almost always a missing `trust_harness` marker (§5.10).
* `SystemExit` / rc=143 with no product traceback = the reaper (§4.3), not a product bug.
* An `xfail` that suddenly reports as `X` (xpass) = something got *better*; under `xfail_strict` that is a
  failure, and it means the bug the xfail documents is fixed — remove the xfail deliberately.
* A skip that says "not available in CI sandbox" = an environmental dependency (C34), not permission to weaken
  the test.

---

# §7 — The open backlog (C-items)

## 7.1 How to read the backlog without drowning

The backlog is **`/workspace/.thoughtmachine/knowledge/project/PRIORITIES.md`** — note the path: there is **no
root `PRIORITIES.md`** (VERIFIED). It is large: **42,556 bytes** as read for this handbook, **42,732 bytes** at a
directory listing taken minutes earlier. That disagreement is not transcript error; it is the file changing
under you. Quote a size and it is already stale — quote a **dated snapshot** instead.

Its structure (heading offsets, VERIFIED against the 42,556-byte read):

| Offset | Heading |
|---|---|
| 0 | `# PRIORITIES.md — pending C-items` |
| 747 | `## Active` |
| 20,013 | `## Filed by the seat, Gen 63 — MODE_PROCESS follow-ups` |
| 36,080 | `## Numbering (Gen 63 housekeeping)` |
| 38,476 | `## Archived (pre-Gen 42 brain dump — do not read as current work)` |

**Read `## Active` and stop.** The last section is explicitly labelled "do not read as current work" — it is a
pre-Gen-42 brain dump that will convince you the codebase is full of bugs that were fixed years of generations
ago.

The house rules for adding/editing an item, as stated in the file itself:

* **one item per bullet**;
* **status is one of** `open` / `blocked` / `landed`, and a `landed` item names its **PR and/or SHA**;
* **name symbols, not line numbers** (lines rot; `git_info_tool.py:1233` is a snapshot, not an address);
* **cite dated snapshots** in the form `verified at dev@<SHA>`;
* **corrections go in place**, prefixed **`Correction:`** — never silently delete or rewrite an item so that it
  looks as though it was never wrong.

That last rule is the most valuable cultural artifact in the repo. A backlog where mistakes are erased teaches
nothing; one where they are marked teaches the next person what *actually* happened.

## 7.2 The C-item digest (as read for this handbook)

Everything below is **REPORTED from `PRIORITIES.md`** as of the read for this handbook. It is a *digest*, not
the source; the file is authoritative and is the thing you should quote in a PR.

### Recently landed (do not re-open; these are done)

| Item | Subject | State |
|---|---|---|
| **C1** | Stop Signal Propagation | **landed** `fea41200`, PR #312 |
| **C10** | Cancel promptness — the wait slice lives in `ContainerManager.exec`, `_WAIT_SLICE_SECONDS = 0.5`, exit code **`-3`** = `turn_cancelled`, measured **0.501 s, 4/4** | **landed** `82589a23`, PR #313 |
| **C26** | — | **landed** `3f839766` |
| **C27** | — | **landed** `e5260677` |
| **C28** | — | **landed** `dc7b0899` + `d8d65dd6` |
| **C29** | — | **landed** `9082e2cd` |

Two lessons out of C10 that outlive the item: (a) **never set an assertion margin equal to the production
constant it measures** — 0.5 s of tolerance on a 0.5 s wait slice is not a test; (b) grep counts are
**inflated by `.worktrees/`** — the same search gave **57** hits with worktrees and **19** without. Always
`--exclude-dir=.worktrees` when you count things (this handbook's own counts were taken that way).

### Open / blocked — the ones you will actually meet

**C2 — Worker Process Boundary — `blocked`.**
Six supervisor→runtime message kinds must be validated: `dispatch_query`, `cancel`, `control`, `shutdown`,
`config_update`, `ping`. The requirement is that the check happens **at the child's `SecurityGate`**, not in the
supervisor that sent the message (a supervisor-side check protects nothing if the channel can be forged).
`tests/test_worker_runtime_cross_workspace.py` **skips at module level** while this is blocked — that skip is
honest and is the reason the file is invisible in a normal run.

**C3 — Host Bash danger colour — `open`.** Frontend work in `web_ui/frontend/src`: a dangerous bash command is
not visually distinguished. Small, well-scoped, low risk, needs a UI opinion rather than a systems one.

**C4 — Agent system-prompt addendum — `open`.**
**C5 — Vision tool — `open`.** Aspirational; no vision capability shipped.

**C11 — exec abandons the PID by design — `open`.** `docker_code_runner.py` has a `finally` that stops the
container; **`git_info_tool.py` and `visual_tool.py` (two call sites) do not**. Consequence: an interrupted tool
call can leave a process running. Named sites: `git_info_tool.py:1233`, `visual_tool.py:486` and `:515`
(REPORTED line numbers — treat as a snapshot, per §7.1).

**C13 — Persistent container timeout self-healing — `open`.** Decided shape is **Option A, status quo**: on
timeout neither `container_killed` nor `container_removed` is set — i.e. we do not silently destroy the user's
persistent container. The item exists to record that this is a *decision*, not an oversight.

**C22 — `ToolExecutor` can be constructed with `state=None` — `open`.** There is no `None` guard, so the failure
is an **`AttributeError` crash**, not a fail-open or a clean error. **Correction recorded in place:** the worker
path re-binds state at `agent.py:531`, so the crash is not reachable from every entry point — the item stands
but is narrower than first written. (Reading that correction is a small masterclass in why the rule exists.)

**C23 — Control-plane unprobed paths — `open`.** Four paths have no probe. Grep the contract tags
`[CONTROL_PLANE_STATE]`, `[CONTROL_PLANE_PAUSE]`, `[CONTROL_PLANE_GATE]`, `[CONTROL_PLANE_RESTART]`,
`[CONTROL_PLANE_CONTROLLER]`, `[CONTROL_PLANE_WORKER_CLEAR]` to find what should be probed.

**C25 — Worker state reattachment — `open`.** A restarted worker must reattach to the right state; related to
C13 and C86.

**C30 — Expose `cpu_quota` on recreate/restart — `open`.** The create path takes a CPU quota; the
recreate/restart paths do not expose it, so a restarted container silently gets the default.

**C31 — Pre-commit gate covers ~630 of ~6,482 tests — `open`.** Your "green" is a coin flip on the other 5,850.
This is the single most important limit to understand about verification in this repo (§6.1).

**C32 — `git_read` selectors silently ignored — `open`.** Passing a selector that the tool does not implement
does not error; you get the unfiltered result. A silent-wrong-answer bug, which is worse than a crash.

**C33 / C34 / C37 — `scripts/gen_handoff.py`.** Three separate defects: parser defects (**C33**), it requires a
`git` binary the CI sandbox lacks (**C34**), and it is **untested** (**C37**). Do not build process on top of it
without checking its output by hand.

**C35 — Worker force-summarisation drops pending dispatch payloads — `open`.** When a worker is forced to
summarise, work that was dispatched but not yet consumed is lost. Data-loss class.

**C36 — Two different items share the number.** (i) `personal/bugs_and_fixes.md` is ~**81,000 tokens**, i.e.
unreadable in a context window — an archive-rotation problem, not a code problem. (ii) "Verify Worker Trust
Boundary" — the worker-process sibling of C76 (§5). **The duplicate number is itself a defect**; when you cite
"C36", say which one.

**C74 — `tools/mcp_client.py` bypasses the host-port chokepoint — `open`.** The MCP client shells out / opens
its own path to the port instead of going through the single chokepoint, and roughly **eleven other
unadjudicated `import subprocess` sites** exist in the tree. "Unadjudicated" is the important word: nobody has
decided whether each of those sites is acceptable. If you add a twelfth, you inherit C74.

**C75 — AST no-tool-wrapping guard is parked — `open`.** The intended defence (an AST check that a tool is
never wrapped in a way that bypasses the executor) is written but parked, because **3 of its 4 tests fail on an
untouched checkout**. Honest parking; see §6.3 rule 6.

**C76 — `TRUST_TEST_HARNESS` ON for the entire suite — `in progress`.** The subject of §5. Pre-flip image is
still what sits at `/workspace/conftest.py`; the flipped image lives in
`.worktrees/c76-trust-harness/conftest.py` and has three green measured runs behind it (§5.8). **If you read
only one item in this backlog, read this one.**

**C77 — `web_ui/backend/tests/test_bridge_dedup.py` poisons `sys.modules` at collection — `open`.** An
order-dependent import side effect: the file mutates the module table while pytest is still collecting, so
*other* files' tests can see a different module object than they imported. Symptom: passes alone, fails in the
suite. Same class as §5.6.

**C78 — Pre-flight diagnostics tell less than the truth — `open`.** Two port probes (so "port free" can be true
of one probe and false of the other) and advisory output rendered with **FAIL** weight, which makes a healthy
system look broken. A trust-in-the-tooling bug: once people learn to ignore a FAIL, every FAIL is ignored.

**C79 — Undeclared load-bearing config key `git_allow_worktree_commits` — `open`.** A key that changes
behaviour is not in the declared schema, so nothing validates it, and the worker worktree bootstrap can enter a
**crash loop** when it is set to a surprising value. Config keys that matter must be declared; this one is not.

**C80 — `terminate_all` skips subprocesses with no pid — `open`.** A tracked subprocess that has not yet
reported a pid is silently not terminated. Shutdown-leak class.

**C86 — Process-Mode Observability: the state seam leaks — `open`.** The most interesting systems bug in the
list. Symptoms recorded: a caller asking for a **10 s** operation observes a **70 s** block; there is **no exit
code reader**, and `_last_event` is **never read** by anyone. Twelve proposals are listed in the audit document.
Translation: the layer that reports what a process is doing is not wired to the layer that knows. If you are
looking for a meaty, high-value project that is not security-sensitive, this is it.

**C88 — Host resource guardrails — `open`.** Under a three-workspace load the host **OOM-kills** the backend.
This is the item that explains why every instruction in §4 says "one process at a time". The guardrails
(memory limits, admission control, backpressure) are not there yet.

**C89 — Session autosave — `built`.** `_periodic_session_flush_loop` flushes every changed live session every `_SESSION_FLUSH_INTERVAL_S = 30.0` s (`web_ui/backend/server.py:1231`; loop `def` :1292, body :1292–1307). The bound is not a clean interval: the loop sleeps *before* the tick (:1301) and awaits each session's `to_thread` save in turn (loop :1278–1288, save call :1280), so the period is `interval + Σ(save times)` and "at most one interval of loss" holds only while a full sweep is faster than the interval.

**C90 — Exec reaper sends SIGTERM (rc=143) — `open`.** The workaround (`setsid`, detach, redirect) is in §4.3
and in `logs/5b_sigterm_finding.md`. `ContainerExecTool`/`DockerCodeRunner` kill the **process group** even when
memory is fine, and the product's in-process SIGTERM handler turns that into a spurious `SystemExit` test
failure.

### Numbering gaps — say this out loud

The dump read for this handbook contains **no** C6–C9, C12, C14–C21, C24, C38–C73, C81–C85, or C87. That is
**not** evidence those items never existed. Either they were never filed, were archived (the `## Numbering (Gen
63 housekeeping)` section exists precisely because the numbering has drifted), or the numbers were reused —
which has demonstrably happened (C36). Do not assume "gap = nothing happened"; do not invent a subject for a
missing number either. **UNVERIFIED** is the correct label.

## 7.3 How to choose what to work on

A decision procedure that matches how this repo actually behaves:

1. **Never start with a `blocked` item** unless you can name the thing that unblocks it. C2 is blocked on a
   design decision about where the check lives, not on effort.
2. **Never start with C76-adjacent work by loosening something.** If your fix makes an auth test pass by
   relaxing the boundary, stop.
3. **Prefer an item with a measurement over an item with an adjective.** "Cancel takes 0.501 s, want < 0.5 s"
   is work. "Cancellation feels slow" is a conversation.
4. **Prefer `open` items that are small, isolated, and have a natural test**: C3 (frontend colour), C30
   (`cpu_quota` passthrough), C80 (terminate with no pid) are the classic "first real change" shape.
5. **Do not pick C31/C88/C86 as a first task.** Each is a project, each touches everything, and each will
   absorb a week before producing a line of code.
6. **When you finish, mark it `landed` with the PR/SHA — in place, same bullet.** Do not append a new item that
   says "fixed C-nn"; the file's own rule is one item per subject.

## 7.4 Writing a good item

* Title: the *defect*, in noun form ("Exec reaper SIGTERM", "Worker state reattachment"), not the fix.
* State the **symptom as observed**, then the **mechanism as understood**, then the **shape of the fix**, then
  what would **prove** it fixed (a command and an expected summary line).
* Name symbols and files. Never line numbers (§7.1).
* If you got something wrong, add `**Correction:**` — do not rewrite. C22 is the model.
* If you cannot verify a claim, write **UNVERIFIED** next to it. A backlog that admits uncertainty is usable; one
  that sounds certain and is wrong is worse than empty.

---

# §8 — Bugs, traps and ghosts

Everything here has bitten someone. Where a claim is inherited rather than re-verified, it is marked.

## 8.1 The traps that cost the most time

### T1 — `exit_code 143` (and the phantom `SystemExit`)

**Symptom:** a command or test run dies at 143, or pytest reports a `SystemExit` failure in a test that has
nothing to do with exiting.
**Cause:** the exec reaper SIGTERMs the process group (C90). The product's own SIGTERM handler then runs *inside
your process* and the interpreter exits under pytest's feet.
**Fix:** `setsid` + detach + log to file (§4.3). **Not** to be confused with a product bug.
**Cost if missed:** you will spend an hour "reproducing" a shutdown bug that does not exist.

### T2 — the container disappears mid-command

**Symptom:** `container ... is not running`; every subsequent exec fails.
**Cause:** either the 30 s exec timeout (which **kills the container**, not the command) or an OOM (C88).
**Fix:** poll with short `sleep`s in separate calls; one pytest at a time; `ContainerRestartTool` to recover
(`/workspace` survives).

### T3 — the heredoc that never ends

**Symptom:** your python heredoc hangs until the exec timeout.
**Cause:** the command string was truncated in transit (very large heredocs), so the terminator never arrived and
python is still reading stdin.
**Fix:** keep commands ≲10–12 kB; split file writes into several medium appends.

### T4 — `git` is a 0-byte file

**Symptom:** `git status` fails bizarrely; `scripts/gen_handoff.py` crashes.
**Cause:** `/workspace/.git` is a **0-byte regular file** in worker containers, not a directory, and there is no
git binary (VERIFIED; see C34). Worktrees under `.worktrees/` exist as *copies*.
**Fix:** do not build process on git. If a test needs git, it must skip (§6.3 rule 5).

### T5 — "it passed" without a summary

**Symptom:** an agent (or you) reports success; a later run is red.
**Cause:** output was piped through `tail`, or killed before the summary line, or a subset was run and reported
as the whole.
**Fix:** demand `N passed ... in Xs` plus `rc=0` (§4.7). C31 says the gate only covers ~630 of ~6,482 tests, so
also say *which* verification you are claiming.

### T6 — grep counts inflated by `.worktrees/`

**Symptom:** your search finds 57 hits; the file has 19.
**Cause:** every worktree is a full copy of the tree. C10 records exactly this 57-vs-19 measurement.
**Fix:** always `--exclude-dir=.worktrees` (and usually `--exclude-dir=node_modules`). Every count in this
handbook was taken that way.

### T7 — the second module object

**Symptom:** you set a module global and the code does not see it; or you restore it and it stays armed.
**Cause:** two import namespaces yield two module objects for the same file (§5.6); C77 shows a test file that
poisons `sys.modules` at collection.
**Fix:** enumerate live copies (`_boundary_modules()`), or don't use module globals for behaviour.

### T8 — passes alone, fails in the suite

**Symptom:** the classic.
**Cause, in this repo, in order of likelihood:** (1) `sys.modules` poisoning (C77); (2) a global mutated by an
earlier test — historically the suite-wide trust flag (§5); (3) a port or file left behind; (4) a shared
`ContainerManager`/`ToolExecutor` whose state another test replaced (C22, C25).
**Fix:** bisect by running the file with `-p no:randomly` (if available) or by running the two files together;
then fix the *test*, not the ordering.

### T9 — silent selector drop

**Symptom:** `git_read` returns everything; your filter appears to do nothing.
**Cause:** C32 — unimplemented selectors are silently ignored rather than rejected.
**Fix:** verify the tool actually applied the filter (compare against an unfiltered call) before trusting a
negative result.

### T10 — the config key that is load-bearing but undeclared

**Symptom:** a worker worktree bootstrap crash loop, with no schema error to explain it.
**Cause:** C79 — `git_allow_worktree_commits` changes behaviour but is not in the declared config schema, so
nothing validates it.

## 8.2 Ghosts — things that look like bugs and are not

| Looks like | Actually is |
|---|---|
| "pytest printed `SystemExit` / 143" | the exec reaper (T1, C90) |
| "unauthenticated request succeeded" | a test that legitimately opted into `trust_harness` (§5.7) |
| "the whole worker test file is missing" | it skips at module level while C2 is `blocked` |
| "`git` integration test skipped" | no git binary in CI sandbox (C34) — correct behaviour |
| "5 xfailed in the backend suite" | expected xfails, not regressions (§5.8) |
| "the container is gone" | timeout/OOM (T2, C88) |
| "the suite is 6,000 tests and the gate is 630" | C31, by design for now |
| "cancellation sometimes exceeds half a second" | the tolerance equals the constant (C10) — a bad test, not a slow product |

## 8.3 The bug shapes this codebase actually produces

Worth internalising, because they predict where to test:

1. **Seam bugs.** State handed from supervisor to worker, or server to container, and the two sides disagree
   about its shape. C86 (10 s requested, 70 s blocked, no exit-code reader, `_last_event` never read), C25
   (reattachment), C35 (dropped pending payloads), C2 (where the security check lives).
2. **Chokepoint bypasses.** A new code path serves or shells out around the one place that enforces a property.
   C74 (`mcp_client.py`), the tool-wrapping guard in C75.
3. **Globals as configuration.** Behaviour stored in a module-level flag that is set somewhere else.
   `TRUST_TEST_HARNESS` (C76) is the archetype; `_suite_trust` is its carrier.
4. **Undeclared coupling.** A config key, a marker, or a fixture that is load-bearing but not in any schema
   (C79), so nothing can validate it and nobody can discover it.
5. **Cleanup asymmetry.** Some paths have `finally: stop()` and some do not (C11 — `docker_code_runner.py` yes,
   `git_info_tool.py`/`visual_tool.py` no; C80 — no-pid subprocesses never terminated). Whenever you add a
   resource, ask the question "who stops this on the exception path?".
6. **Truthful-looking diagnostics.** C78 (two probes, FAIL weight on advisory output). A diagnostic that
   overstates certainty trains people to ignore it, and then the real failures are ignored too.

## 8.4 Rules that would have prevented every bug in §8.3

* **One owner for every mutable global**, and that owner is a fixture or a constructor — never a call site.
* **Every resource acquired in a `try` is released in the matching `finally`**, including the exception path and
  the timeout path. Write the two lines together.
* **A security or correctness property is enforced in exactly one place**, and that place is *below* everything
  that could bypass it.
* **State that crosses a process boundary is versioned or validated**, not passed as a dict of "whatever".
* **If a diagnostic can be wrong, say which probe produced it** and never render advisory output with failure
  weight.
* **If you cannot verify it, label it UNVERIFIED** — in code comments, in PR text, and in the backlog.

---

# §9 — Working agreements

These are not style preferences. Each one is the residue of a specific failure recorded elsewhere in this
handbook; where that is the case, the item is cited.

## 9.1 Claim only what you verified

The single most important agreement. In this repo, "I verified X" is a technical term and it means: **you ran a
command, and you can show its output.**

Three levels, and you must say which you are using:

| Label | Means | Example |
|---|---|---|
| **VERIFIED** | I ran it in this environment and saw the result | `wc -c` said 12,875; the run printed `326 passed` |
| **REPORTED** | A document or another run says so; I did not reproduce it | `PRIORITIES.md` says C1 landed `fea41200` |
| **UNVERIFIED** | Nobody has shown this; it is a hypothesis | "the SIGTERM handler is installed by `X`" |

Corollaries:

* Never upgrade REPORTED to VERIFIED by repeating it more confidently.
* If two observations disagree — e.g. the same worktree `conftest.py` hashing to two different values twenty
  minutes apart (§5.5) — **report both** and say the file changed. Do not pick the convenient one.
* Cite the *shape* of the evidence: the command, the summary line, the byte count. `PRIORITIES.md` requires
  dated snapshots (`verified at dev@<SHA>`) for the same reason.
* When you cannot resolve a question, write **UNVERIFIED** in the deliverable. An admitted gap is cheap; a
  confident guess is expensive.

## 9.2 Smallest correct change

* One behaviour per change. If a diff needs the word "also", consider splitting it.
* Do not refactor adjacent code to make your change easier. The reviewer cannot distinguish "necessary" from
  "nice" in a large diff, so they will stop reading — and then the necessary part slips through unreviewed too.
* Do not touch test scaffolding, the trust harness, or `conftest.py` while doing something else. §5 exists
  because those files are load-bearing.
* If you must touch a shared thing, say so in the first line of the description, before anything else.

## 9.3 Never weaken a check to make a test pass

This is the most heavily evidenced agreement in the repository:

* **C76/§5:** the suite-wide trust harness made hundreds of auth tests meaningless. The temptation to re-add it
  because "a test failed" is the exact failure mode.
* **C75:** an AST guard was *parked* with **3 of its 4 tests failing on an untouched checkout** rather than
  having those tests deleted. That is the standard.
* **C10:** a timing test's tolerance must be looser than the production constant, not equal to it — the fix is
  to fix the assertion, not to widen it until it always passes.
* **C31:** "green" in the gate does not mean green. Widening coverage is the honest response; declaring victory
  is not.

If a check blocks you, the options are, in order: fix the code; file a `blocked` item naming what unblocks it;
park the check *with its failing tests intact*. "Delete the assertion" is not on the list.

## 9.4 Corrections in place

When you discover you were wrong: **edit the original statement and prefix it `**Correction:**`**. Do not
delete it, do not silently rewrite it, do not append a second item that contradicts the first.

Why: C22 is the model. The item said `ToolExecutor` can be built with `state=None` and there is no guard — true,
and the failure mode is an `AttributeError` crash rather than a fail-open. Then the correction records that the
worker path re-binds state at `agent.py:531`, so the bug is narrower than written. A reader who only saw the
final version would not know that anyone had ever believed otherwise — and would not learn the general lesson
(that "crash, not fail-open" is a *better* outcome, and that reachability differs per entry point).

## 9.5 Say when you are blocked, and name the blocker

A `blocked` item must name the thing that unblocks it. "Blocked on design" is not a blocker; "blocked because we
must decide whether the check runs in the supervisor or the child's `SecurityGate` (C2)" is.

From a worker's point of view this is also self-protective: an honest "I could not verify X because there is no
git binary (C34)" is valuable input. A confident wrong answer is not, and it costs someone else a day.

## 9.6 Do not widen scope to fill time

Nothing in this repo rewards a large diff. If your task is done and you have capacity, the correct moves are:
write down what you learned (a lesson, a backlog item, a test), or pick a small `open` item from §7.3 — not to
start the adjacent refactor.

## 9.7 Preserve the evidence, not just the conclusion

* Logs belong in `logs/` and their paths go in the write-up. The three green runs in §5.8 are cited with their
  log directory for exactly this reason.
* When a measurement matters (0.501 s, 57 vs 19 hits, 16 failed → 0), put the *number* in the text.
* A diff you cannot re-open is an opinion. Save it (as `/workspace/logs/p2biii_conftest.diff` was).

## 9.8 Reporting: the shape people actually read

1. **What changed**, one line.
2. **Evidence**, verbatim: the command and its summary line.
3. **What is not done / not verified**, explicitly.
4. **Anything the next person needs** — a trap, a path, a decision.

Length is not a virtue. A four-line report with a summary line beats four paragraphs of narrative. The reverse
is also true: a report that omits the evidence is not a report.

## 9.9 The five sentences worth memorising

1. "Trust OFF is the default; ON is opt-in per test." (§5.11)
2. "A run counts only with a summary line and `rc=0`." (§4.7)
3. "Never assert a margin equal to the production constant it measures." (C10)
4. "Name symbols, not line numbers." (§7.1)
5. "If you cannot verify it, label it UNVERIFIED." (§9.1)

---

# §10 — The knowledge base

## 10.1 What it is and where it lives

Two things share the name "knowledge base", and confusing them wastes an afternoon:

1. **`/workspace/.thoughtmachine/knowledge/`** — the *machine's* memory: per-project and per-agent notes,
   priorities, lessons, handoffs. This is the one this section is about.
2. **`/workspace/docs/`** — the *repository's* documentation: contracts, design docs, audits. That is §2/§3
   territory.

Layout of (1), VERIFIED by directory listing:

```
.thoughtmachine/knowledge/
├── manifest.yaml
├── tool_categories.md
├── personal/          # the agent's own working memory
├── project/           # shared, curated project knowledge
├── archive/  _archive/  # rotated-out material
```

`personal/` (VERIFIED file list) contains: `agent_tooling_notes.md`, `architecture.md`, `bugs_and_fixes.md`,
`lessons_learned.md`, `lessons_learned_archive_2026-10-29.md`, `lessons_learned_archive_2026-11-05.md`,
`bugs_and_fixes_archive_2026-11-05.md`, `handoffs.md`, `live_harness_findings.md`, `parking_lot.md`,
`redteam_clientclaim.md` (plus `.bak-gen50`, `.bak-gen50b`, `.bak-gen50c`, `.bak-gen50d`), `session_modes.md`,
`task_tracker.md`, `task_tracker_archive_2026-10-29.md`, `commit_probe.md`, `wave_calibrations.md`,
`worker_experience_report.md`, `worker_notes.md`, `worker_protocol.md`, `w2_credential_closeout.md`.

`project/` (VERIFIED sizes, bytes):

| File | Size | What it is for |
|---|---|---|
| `core.md` | 43,001 | the durable core description — start here if you want the model in prose |
| `PRIORITIES.md` | 42,556 (read) / 42,732 (listing) | the C-item backlog (§7) — **the living one** |
| `ORCHESTRATOR_GUIDE.md` | 18,543 | how the orchestrating agent is expected to behave |
| `MAIN_ONBOARDING.md` | 16,846 | the primary onboarding doc — **read this first, it predates this handbook** |
| `INFRA_ONBOARDING.md` | 14,610 | containers, infra, sandbox mechanics |
| `CI_PROCESS.md` | 11,787 | how CI and the pre-commit gate work |
| `HANDOFF.md` | 9,168 | the current handoff between generations |
| `architecture_invariants.md` | 8,723 | the invariants — short, load-bearing |
| `current_map.md` | 7,771 | where things are *right now* (drifts; verify) |
| `MANDATORY_STOP.md` | 4,047 | conditions under which you must stop and ask |
| `KB_MAP.md` | 3,468 | the map of the knowledge base itself |

Plus a large number of `design_*` and `audit*` files that are project-specific and read-on-demand.

**Note the size disagreement on `PRIORITIES.md`** (42,556 vs 42,732). It is the same phenomenon as §5.5 and
§7.1: the file is live, and a listing and a read taken minutes apart can differ. Prefer the smaller claim, cite
a date, and never quote a size as though it were a property of the file.

## 10.2 The order to read them in

If you have one hour:

1. `project/MAIN_ONBOARDING.md` — the intended starting point.
2. `project/architecture_invariants.md` — the rules you must not break.
3. `project/core.md` — skim headings, read the section relevant to your task.
4. `project/PRIORITIES.md`, `## Active` only (§7.1).
5. `personal/lessons_learned.md` — **do not read end to end**; grep it (see 10.3).

If you have ten minutes: this handbook §2, §5, §9.

## 10.3 The size problem, stated honestly

`personal/lessons_learned.md` is **177,853 bytes**, and `personal/bugs_and_fixes.md` is reported at roughly
**81,000 tokens** (C36) — i.e. a file that cannot be read into a context window at all. Both are valuable and
both are unreadable linearly. This is a known, filed defect (C36 is *about* this), not something you should try
to power through.

What actually works:

* **grep for the symptom, not the topic.** `grep -n -i "143\|SIGTERM\|reaper" personal/lessons_learned.md`.
  You almost always have a symptom, not a topic.
* **grep for the symbol.** If your failure names `_WAIT_SLICE_SECONDS`, search for that exact string across
  `personal/` and `project/`.
* **Read the archive files only when the live file's mtime suggests the answer rotated out** — the
  `*_archive_<date>.md` names encode when material was last moved.
* **Never summarise them into a new file without a date in the filename.** Rotation by date is the only scheme
  here that has survived.

## 10.4 Where a new lesson goes

| What you learned | Where |
|---|---|
| A durable rule about the system | `project/architecture_invariants.md` |
| A defect with a mechanism and a fix-shape | `project/PRIORITIES.md`, a new C-item (§7.4) |
| A trap that cost you time | `personal/lessons_learned.md` |
| How a tool actually behaves | `personal/agent_tooling_notes.md` |
| Where files are / what a subsystem is | `personal/architecture.md` or the §2/§3 of this handbook |
| A verified measurement (timings, counts) | the same place as the claim, **with the number in the text** |
| Something you could not verify | anywhere, with the word **UNVERIFIED** attached |

Two rules: **date it**, and **do not silently overwrite**. If you correct an earlier note, keep the earlier note
and mark the correction (§9.4).

## 10.5 `manifest.yaml` and `tool_categories.md`

`manifest.yaml` is the index of the knowledge base; `tool_categories.md` classifies the tool surface by
category. Both are small and both are worth one read — the second in particular tells you what *kind* of
capability each tool is, which is what you need when deciding whether a new tool belongs at all. (The exact
schema of `manifest.yaml` is **UNVERIFIED here** — read the file; it is short.)

## 10.6 The single most useful habit

When something surprises you, **run one command that turns the surprise into a number, and write the number
down.** "Containers seem to die under load" is worth nothing. "Three workspaces, backend OOM-killed; filed as
C88" is worth a day. Every durable fact in this handbook is a number or a path with a command behind it.

---

# §11 — Glossary

Terms are grouped so you can read a group at once. "See" pointers are to the section that explains the term in
context, which is usually more useful than the definition.

## 11.1 Actors and processes

| Term | Meaning |
|---|---|
| **Agent** | An LLM-driven actor with a tool surface. The main agent plans and talks to the user; worker agents execute scoped sub-tasks. |
| **Worker agent** | A sub-agent given one sub-task; runs in its own container, reports back via `Respond`. Cannot commit to git, cannot write the vault. |
| **Supervisor** | The process that owns and talks to workers. Sends the six message kinds listed in C2 (§7). |
| **Turn** | One user→agent→user cycle. Cancel semantics are per-turn (C10, §7). |
| **Session** | The durable conversation + workspace state. Autosave is C89 (§7). |
| **Generation ("Gen")** | A numbered era of the project's own development, used in file names and backlog numbering (e.g. "Gen 63"). |
| **Seat** | The project's shorthand for the agent currently holding the orchestrating role. |

## 11.2 Containers and execution

| Term | Meaning |
|---|---|
| **Ephemeral container** | One-shot; destroyed after use. `DockerCodeRunner` semantics. |
| **Persistent container** | Stays alive across calls; `ContainerStartTool` semantics. Timeout self-healing is C13 (§7). |
| **exec** | A command run inside an existing container. **On timeout it kills the container** (§4.3). |
| **Reaper** | The supervisor that SIGTERMs a run's process group — the source of `rc=143` (C90, §4.3). |
| **`rc=143`** | 128+15 = killed by SIGTERM. Trap T1 (§8.1). |
| **`exit_code -3` / `turn_cancelled`** | The product's *deliberate* cancel code (C10, §7) — not the same thing as 143. |
| **Worktree** | A full copy of the tree under `.worktrees/`, with its own `conftest.py`. Inflates greps (T6, §8.1). |
| **Chokepoint** | A single place a property is enforced (e.g. the host-port path). Bypassing one is a bug class (C74, §8.3). |

## 11.3 Testing and trust

| Term | Meaning |
|---|---|
| **`TRUST_TEST_HARNESS`** | Module-global boolean on the auth boundary; `True` disables the boundary's rejection for the process (§5.3). |
| **The flip** | Changing the harness default from ON-for-the-session to OFF-by-default / ON-by-marker (C76, §5.5). |
| **`trust_harness`** | The pytest marker that opts a test into the harness (§5.7). |
| **`_boundary_modules()`** | Enumerates every live module object of the boundary so all copies can be armed/restored (§5.6). |
| **Suite trust** | The suite-level value held in `_suite_trust` / managed by `set_suite_trust_value` (§5.5). |
| **Swept set** | The 26-file set run in one process as a smoke test: 54.53 s (§5.8, §6.2). |
| **xpass / xfail** | Unexpected pass / expected failure. An xpass means *remove the xfail deliberately* (§6.8). |
| **Pre-flip / post-flip** | The two conftest states: root `/workspace/conftest.py` vs `.worktrees/c76-trust-harness/conftest.py` (§5.5). |

## 11.4 Process terms

| Term | Meaning |
|---|---|
| **C-item** | A backlog entry in `project/PRIORITIES.md`, numbered `C1`…, status `open`/`blocked`/`landed` (§7). |
| **Landed** | Merged, with PR and/or SHA recorded in the item (§7.1). |
| **`Correction:`** | In-place amendment to an item, never a silent rewrite (**C22** is the model, §9.4). |
| **CDD** | Contract-Driven Development. No claim without a test that can fail. No test without a mutation that proves it bites. No cross-layer claim without a cross-layer test. A worked CDD page — seven stations, each with its can-fail test — is `project/resource_arc_contract.md`. |
| **UNVERIFIED** | Explicit label for a claim nobody has demonstrated (§9.1). |
| **Dated snapshot** | `verified at dev@<SHA>` — the only acceptable way to make a claim about a moving file (§7.1). |
| **Parked** | A check kept in the tree with its failing tests intact, rather than fixed or deleted (C75, §9.3). |

## 11.5 Handoff and continuity

| Term | Meaning |
|---|---|
| **Handoff** | The document/process by which one generation tells the next what happened. `project/HANDOFF.md`, `personal/handoffs.md`, and `scripts/gen_handoff.py` (C33/C34/C37 — unreliable, §6.7). |
| **Lessons** | `personal/lessons_learned.md` (177,853 B) — grep it, never read it linearly (§10.3). |
| **Parking lot** | `personal/parking_lot.md` — ideas deliberately not being pursued. |
| **Knowledge base** | `.thoughtmachine/knowledge/` (§10) — distinct from `docs/`. |

## 11.6 Domain shorthand

| Term | Meaning |
|---|---|
| **ThoughtMachine / TM** | The project: an agentic system with tools, containers, sessions, and a local web UI. |
| **Preset** | A packaged configuration under `presets/`. |
| **MCP** | Model Context Protocol; `tools/mcp_client.py` speaks it — and bypasses the host-port chokepoint (C74, §7). |
| **Sysprompt** | The agent's system prompt; an addendum is open as C4 (§7). |
| **Vision tool** | The not-yet-shipped image-understanding tool (C5, §7). |
| **Host bash** | Running shell commands on the host rather than in a container; its danger-colour UI is C3 (§7). |

---

# §12 — Your first week

A checklist, in order. Each step is small and each produces something you can show. Do not skip to step 6.

## Day 1 — orientation (no code)

1. `pwd; ls -la /workspace | head -40` and read §3 of this handbook alongside it. Confirm the directories you
   see match the map.
2. Read `project/MAIN_ONBOARDING.md` (§10.1). It predates this handbook and is still the intended entry point.
3. Read `project/architecture_invariants.md` (8,723 B). Short; these are the rules you must not break.
4. Read §5 of this handbook. Even if your first task is frontend.
5. Read `project/PRIORITIES.md`, **`## Active` only** (§7.1). Note three items you do not understand and ask
   about them.
6. Confirm the environment facts for yourself: `python3 -VV`; `ls -la .git` (0-byte file, §8 T4); confirm there
   is no `git` binary. **Do not** try to fix any of it.

Deliverable: you can state, in three sentences, what the auth boundary is for and why the trust harness is
dangerous. If you cannot, re-read §5.3.

## Day 2 — the dev loop, by hand

7. Run one single test, then one test file, then the backend suite (§6.2):
   `python3 -m pytest web_ui/backend/tests -q` → expect ~13 s and a summary line well clear of zero failures.
   Record the exact summary line. That line is your baseline; you will compare against it for the rest of the
   week.
8. Do one long run **detached**, via the batch runner (§6.5): `tests/integration`, ~110 s. Watch a `sleep 20`
   poll, not `tail -f`. If the run dies at 143, you have met T1 (§8.1) — good; you now recognise it.
9. Break something small on purpose (edit a docstring), run the nearest test, revert. This is how you learn the
   cost of the loop before you have a real task.

Deliverable: a baseline summary line for `web_ui/backend/tests`, and one sentence on what killed your first long
run if it died.

## Day 3 — read a bug you did not cause

10. Pick one `open` item from §7.3's "first real change" shape (C3, C30, C80). Read the item, then find the
    symbol it names, then write down — without changing code — what you think the fix is and what would prove
    it.
11. Check it against the item's own stated evidence. If your fix-shape differs from the item's, that is
    interesting: one of you is working from an out-of-date snapshot (§7.1). Say which, and why.
12. Read C22's `Correction:` (§7.2) and C76 (§5) side by side. They are the two most instructive entries in the
    backlog: one shows how a claim narrows under evidence, the other shows what happens when a test scaffold
    quietly disables the thing it is supposed to test.

Deliverable: a short written analysis of one item. Not a fix — an analysis. It will be reviewed harder than a
fix would be, because it is harder to fake.

## Day 4 — make one small change

13. Apply the change from step 10 if it is genuinely small (C30 and C80 are; C3 needs a UI opinion).
14. Write or extend a test **first** if you can (§6.6). Run it alone → its file → the backend layer.
15. Before you report: unstage nothing, revert nothing, and check you touched only what you meant to. `git_read`
    works (though `git` itself does not); use it, or compare mtimes.
16. Report in the shape of §9.8: what changed, the verbatim summary line, what is not verified, what the next
    person needs.

Deliverable: one diff, one test, one summary line.

## Day 5 — pay the tax

17. Write down everything that cost you more than ten minutes this week, with the symptom and the fix. Put it
    where §10.4 says it goes — `lessons_learned.md` for traps, a C-item for defects.
18. Correct anything in this handbook you found wrong, **in place**, in the same style (§9.4). This handbook is
    not authoritative; `PRIORITIES.md` and the source are.
19. Pick your next task from `## Active` and say why, using §7.3's criteria.

Deliverable: at least one durable note, and a stated next task with a reason.

## The five things that must be true by Friday

* You can distinguish **VERIFIED / REPORTED / UNVERIFIED** and have used all three (§9.1).
* You know that `rc=143` is the reaper, not the product (T1, §8.1).
* You know trust is OFF by default and ON by marker, and you know never to mark a rejection test (§5.11).
* You have quoted a pytest **summary line** as evidence at least once (§4.7).
* You have run something that took longer than two minutes without killing the container (§4.3).

## What to do when you are stuck for more than 20 minutes

1. Re-read the error for what it *says*, not what you expected.
2. Check §8.2 ("ghosts") — it may not be a bug at all.
3. grep the knowledge base for the **symptom** (§10.3), not for the concept.
4. Reduce: one test, one file, one process, one flag.
5. If it is still opaque, say so precisely — "X fails with Y under Z, and I have ruled out A, B" — and stop.
   That message is worth more than another hour of guessing, and it is the behaviour this project rewards most.
