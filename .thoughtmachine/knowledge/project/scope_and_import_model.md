---
tier: 2
title: The scope and import model — referenced vs copied, presets, and the list-only slice
owner: infra
created: 2026-12-19
last_verified: 2026-12-31
verified_against:
  - docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md
  - security/permission_axis.py
  - docs/onboarding/NEW_ENGINEER_HANDBOOK.md
  - .thoughtmachine/knowledge/project/resource_arc_contract.md
  - .thoughtmachine/knowledge/project/resource_model_design_2026-12-17.md
verified_blobs:
  - docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md=4f0403858b44f4353a9297176b346ec6603d0f8e
  - security/permission_axis.py=80ae773e5f5896d0a3fdd87a45fe34a6643c69dc
  - docs/onboarding/NEW_ENGINEER_HANDBOOK.md=fe625db254a2e00056655694f512fae40ab6f1a9
  - .thoughtmachine/knowledge/project/resource_arc_contract.md=683707557a1b6a878efdb0efe1eb32d1fb7df9ee
  - .thoughtmachine/knowledge/project/resource_model_design_2026-12-17.md=d6fa2e06d0d5349e8e1444b7e7384b6541cdf515
expires_when: never
---

## 0. What this page is, and what it is not

[MEASURED] This is a **decision record** of rulings given by the operator on 2026-12-19 — not a description of shipped code. Every claim about the feature itself is [PLAN] until it is built; a [PLAN] line that has become true must be re-measured and moved to [MEASURED], not left reading as it does now.

[MEASURED] Where it sits: the scope ladder at `docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md:36` and the two-axis gate in `security/permission_axis.py`; the Resource arc contract is `project/resource_arc_contract.md` (its shape at :25-33).

[MEASURED] Rule obeyed: `docs/onboarding/NEW_ENGINEER_HANDBOOK.md:1492` — Contract-Driven Development: no claim without a test that can fail. A [PLAN] line has no test yet, which is exactly why it is tagged [PLAN].

## 1. Import polarity — three things are referenced, one thing is copied

[PLAN] **Resources, providers and credentials are imported by reference.** A workspace holds a pointer, not a copy. A change made centrally propagates to every workspace that references it — no re-import, no sync step.

[PLAN] **A reference fails closed at next use.** If the referenced thing is removed, or its contract changes incompatibly, the next call using it is refused — it does not silently degrade, and it does not keep a stale copy alive.

[PLAN] **The credential value is re-read at call time, in the port.** The value is not snapshotted at import; the pointer is resolved when the call is served (the Port station resolves `credential_ref` — see `project/resource_arc_contract.md`).

[PLAN] Consequence: a workspace's usable set is never a frozen answer — it is computed against today's references, today's grants and today's ceiling.

## 2. Workers are copied

[PLAN] **Workers are imported by copy**, not by reference: a definition is copied into a session instance, the instance is editable, and saving back to the template is an explicit act. Editing an instance never silently edits the definition, and editing the definition never retroactively rewrites a live instance.

## 3. Modes are presets, not locks

[PLAN] **Modes are presets.** The lock is gone: a preset seeds a prompt and a tool set, and the operator may then deviate.

[PLAN] Agent preset = a general prompt plus all tools. Engineer preset = long-range work and delegation. Custom = whatever the operator assembles.

[PLAN] Tools are always available for now; there is **no tool import** in this model.

## 4. Workspace: rename the label now, relocate the path later

[MEASURED] **Renaming the workspace label is a separate, small action, and it is built.** `PUT /api/workspace/{ws_id}/label` (`web_ui/backend/workspace_routes.py:3608`) changes the label only — the root path is never rewritten.

[PLAN] **Relocating the workspace path is a different action, built later**, and it is not a rename: it refuses or warns while live containers or sessions exist, and a restart is needed before the new path takes effect.

## 5. Overview stats — what the numbers measure

[PLAN] **File count and bytes exclude `.git`, `.venv` and `node_modules` by default** — those three are the default exclusions, so the number is a workspace's own files, not its installs or its VCS object store.

[PLAN] The overview shows: that file count and byte total, a container count, a sessions→workers list (each live session and the worker behind it), and a KB line that is a **placeholder** for now — it is not a computed knowledge measure yet.

## 6. The slice being built, and the four answers that bound it

[MEASURED] **The first slice is list-only, and it is built.** One read model, `get_session_resources(session_id)` (`web_ui/backend/session_routes.py:660`), behind one route, `@router.get("/{session_id}/resources")` (`web_ui/backend/session_routes.py:659`; the router prefix is `/api/session`, so the path is `GET /api/session/{sid}/resources`). The response keys are `resources`, `resolved_at` and `fail_closed_reason` (`web_ui/backend/session_routes.py:695-699`). There is no write route and no import route in this slice.

[MEASURED] **Unusable rows are included, not hidden.** A thing that exists but cannot be used is listed, not filtered out: `effective_level` carries the gate's resolved per-entry policy map VERBATIM — e.g. `{"read": "allow", "commit_on_feature_branches": "allow", "commit_all_branches": "allow", "push": "deny"}` — or a boolean. The row has no separate `reason` field: `session_level` / `session_policy` / `workspace_ceiling` carry the two axes and the ceiling. The row keys are exactly `name`, `session_level`, `session_policy`, `workspace_ceiling`, `effective_level`, `source` (`web_ui/backend/session_routes.py:648-653`). `source` is one of three literals — `session grant`, `workspace host-resource policy`, `workspace ceiling (<level>)` (`web_ui/backend/session_routes.py:543-549`). Hiding a row would make "why can't I use this?" unanswerable from the screen.

[MEASURED] **No new grain and no new hand-written catalog row.** This slice adds no permission grain, does not touch `thoughtmachine/host_port.py`, `tools/host_solver_tool.py` or `security/security_gate.py`, and leaves the door-inventory tests unchanged. `RESOURCE_CATALOG` is not hand-written: `RESOURCE_CATALOG = _definitions_loader.resource_catalog_view(_DEFINITIONS)` (`security/resource_catalog.py:138`) is GENERATED from `thoughtmachine/resource_definitions/*.json`, and it already contains an `ee_solver` resource.

[PLAN] **The next write surface, after the list, is credential+provider import**, then resource import and binding. It is deliberately not this slice: the read model is what makes the write model reviewable.

## 7. What this page does not do

[MEASURED] It does not describe how the gate computes a level — that is `project/resource_arc_contract.md` and `security/permission_axis.py`.

[MEASURED] It does not record the port's credential and network fields — that is `project/resource_model_design_2026-12-17.md`.

[MEASURED] It specifies no UI layout and no API shape beyond the one route named in §6.

[MEASURED] It contains no [MEASURED] claim about a route or a stat that does not exist yet; if you need one, build it, measure it, then write it here.
