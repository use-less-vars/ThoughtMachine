---
tier: 0
title: Permission model - intent vs domain - SUPERSEDED 2026-12-20
owner: main
---

# design/permission-model: intent vs domain

> SUPERSEDED 2026-12-20 — the permission model was re-ruled: a resource declares a vocabulary of named entries and each entry carries its own policy of deny, ask or allow, evaluated after the binary workspace ceiling and the host-execution switch (neither prompts), with an absent entry meaning deny. This page describes the earlier model and no longer governs. Design doc of record: docs/design-named-vocab-entry-policy-2026-12-20.md.

**Established:** 2026-10-16, Gen 44. **Status:** design ruling (operator, 2026-10-16).

**Purpose:** name the principle behind what a permission grain gates, so the
"does FS banned mean no disk?" question does not get relitigated.

## The principle

**Permissions express user intent, not a technical domain boundary.**

- **Filesystem: banned** means "the agent must not change (or read) my
  workspace files." It does NOT mean "the agent cannot touch disk anywhere."
- **Network: banned** means "the agent must not go to the web and do work."
  It does NOT mean "the LLM API is unreachable."
- **Host bash: banned** means "the agent must not run commands on my host."
  It does NOT mean "the machine cannot reach the host at all."

The user's mental model is: *"I set this to keep the agent from doing X when I
wanted it to do Y."* The permission model must match that mental model.

## What is gated, and by what

| Tool | Gated by | Reason |
|---|---|---|
| FileEditor, ReadFile, DirectoryTreeTool, CodeModifier | filesystem | Workspace files, obvious. |
| KnowledgeBaseTool (workspace scope) | filesystem | Workspace KB is workspace content. |
| KnowledgeBaseTool (global scope) | its own grain | Cross-project by design. |
| **git_read** | **filesystem** | **Per operator ruling 2026-10-16** — git content is file content; a secret in a tracked file must not be readable under FS banned. |
| git_write | filesystem + git | Already enforced. |
| ContainerBuildTool | container grain | Builds to Docker image store, not workspace files. Out of scope for filesystem. |
| ContainerStartTool / Stop / Restart / Remove | container grain | Manages containers, not workspace files. |
| DockerCodeRunner / ContainerExecTool | filesystem (execution writes scratch) | If exec writes to workspace/tmp, filesystem gates it. |

## What this ruling closed

- **git_read gate.** Repo content is file content. If FS is banned, git reads
  are refused. Operator ruled 2026-10-16.
- **KB gate.** Workspace KB reads/writes obey filesystem. Ruled same day.
- **ContainerBuildTool.** Not gated on filesystem. It writes to Docker's image
  store, not the workspace. Operator confirmed 2026-10-16.
- **Cross-workspace visibility** (vault_status, event_log, ContainerStatusTool)
  is a **different** principle — not intent, but tenancy. Those gates are
  about scope, not intent.

## What's still open

- Whether `Respond`'s report_body path obeys filesystem (currently under test).
- Whether sub-agents (workers) inherit the session's effective grains.
- The tmpfs vs mounted-workspace distinction — which tool writes where.
  Filed under `design/container-resource-sizing`.

---

## The scoping clause (Main's ruling, 2026-10-16)

The intent model has a slide risk: if "filesystem banned means workspace
files, not all disk," a future contributor argues "Docker image store isn't
workspace files, so it's fine" — and now filesystem banned means nothing.

**Every grain must name its object precisely.** Intent without a scoped
object degrades into "whatever we feel like."

### filesystem

> **"Workspace files" = files bound to this workspace's mount, plus any
> file whose realpath is inside the workspace root. Docker image store,
> host filesystems, and other workspaces are outside by definition, not by
> judgment.**

- **Inside:** `/workspace/**`, `<workspace>/**`, the mounted volume's content.
- **Outside:** Docker's image store, host `/tmp`, host `/etc`, other
  workspaces' mounted volumes.

The `git_read` gate (2026-10-16) falls inside: repo content is content of
files under the workspace root.

The `ContainerBuildTool` exclusion falls outside: it writes to Docker's
image store.

### network

> **"Network" = egress initiated by a tool call to a destination outside
> the sandbox. The LLM API path is control-plane, not the network grain.**

### host_bash

> **"Host bash" = commands that execute on the operator's host. Container
> exec is not host bash.**

## What this clause forecloses

- Arguing "Docker image store isn't workspace files, so filesystem banned
  doesn't apply" — it doesn't apply because the image store is *outside the
  object of the grain*, stated above, not because someone judged it.
- Arguing "the LLM API is network" — same.
- Any future grain: name the object or the grain is not a rule.
