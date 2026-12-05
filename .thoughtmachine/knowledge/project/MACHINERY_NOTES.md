---
tier: 0
title: Machinery notes - measured faults in the agent/worker substrate
owner: housekeeping
last_verified: 2026-12-05
verified_against: []
expires_when: never
---

# Machinery notes — measured faults in the agent↔worker substrate (append-only, dated, sha-pinned)

## Gen 73 · 2026-12-01 · dev@35cd352 · session grant `host_bash` is NOT sticky, and the wall clamped to 120 s
- `host_bash` was granted, used successfully for 13 tool calls and roughly 5 minutes (git fetch/merge/commit/push all executed host-native), then revoked mid-run: `host_bash:banned`. Next call had to fall back to the sandbox. The sandbox for this workspace mounts the repo at `/workspace` but has NO git binary (`/bin/sh: 1: git: not found`) and `/workspace/.git` is a 0-byte file — so a worker that loses host_bash loses all git capability, and any git step must be handed to a context that still has it.
- Consequence for planning: never place a git write and its verification in the same worker call unless host_bash is re-probed first. Probe with a single `git rev-parse --abbrev-ref HEAD` before any brief that depends on shell git.
- The wall clamped a 220 s request to a 120 s cut (`cut.requested_seconds: null`, `effective_seconds: 120`, `cut_by: unknown`) — a new low for the elastic wall (previously observed 125/136/148/190/300/360/402/541 s). A cut is not a failure of the brief: the census call returned its full deliverable and `status: timeout` at once. Read the payload, do not re-dispatch.
- Untracked pollution in the repo root at the same sha: `.tm-kb536/` (a stale worktree copy containing its own `.commit-msg.txt`), `b1a_flagoff_measurement.md`, `b2_flagoff_measurement.md`, `ci_failure.log`, `full.log`, `gate-concurrency-wall.log`, `gate-integration-bugs.log`, `gate_tool_refusal.log`, `chrome-libs/`. None of it is version-controlled; `git worktree list` does not list `.tm-kb536`, so it is an orphan directory, not a registered worktree.
- The two shell/publish gates are INDEPENDENT layers, both measured in this session minutes apart. `host_bash:banned` (denied by session grant) stops the worker from running any shell command at all - not a shell error, the tool refuses before a shell exists. Separately, the agent's own `GitWriteTool.push` is refused with `Tool requires network:outbound, but the effective grant is network:banned (denied by: session grant)`. So a context can hold working local git writes, no shell and no network: it can commit and cannot publish. Probe each layer separately and name which one refused - neither layer's absence implies the other's availability, and "git works locally" is not evidence that anything can be pushed. When both are banned, the correct move is to commit locally, STOP, and hand the push to a context that holds the grant (measured: ten minutes earlier in the same session host_bash was allow and a worker did fetch, merge, commit and push host-native; nothing in the repo changed in between).
