---
tier: 2
title: Execution tooling limitations ledger
owner: infra
last_verified: 2026-12-15
verified_against: [scripts/kb_size_baseline.json, tools/docker_code_runner.py, tools/git_write_tool.py, tools/knowledge_base.py, infra/container_manager.py, agent/config/defaults.py, resources/default_dockerfile.txt, .gitignore]
expires_when: when resources/default_dockerfile.txt sets TMPDIR (item 1) and the code-runner timeout path drains its output (item 2)
---

[MEASURED] This ledger records five limits of the execution tooling that each cost
real work, one line of what was measured and one of the fix. All line numbers in
this file are as of bd1b6e6a.

## 1. /var/tmp is not writable inside code execution

[MEASURED] `infra/container_manager.py:2372-2378` mounts two tmpfs mounts and no
others: `/tmp` (options from `agent/config/defaults.py:235`,
`EXEC_TMPFS_OPTIONS = "rw,noexec,nosuid,size=512m"`) and `/home/agent`
(`rw,exec,size=256M`). No repository code sets `TMPDIR`. `/var/tmp` therefore lives
on the read-only container rootfs: `mkdir` under it fails `EROFS`, which surfaces as
a vitest `ENOENT`. Workaround that works today: `TMPDIR=/tmp`. The same limitation
is already recorded at `docs/gen80-engineer-report.md:92`.

[PLAN] Set `TMPDIR=/tmp` in the shipped default Dockerfile
`resources/default_dockerfile.txt` (18 lines; today it carries only
`ENV HOME=/home/agent` at :13), so the fix does not depend on every caller
remembering it.

## 2. The code-runner timeout path drops the output

[MEASURED] `infra/container_manager.py:3012-3018`: on timeout the container is
killed and dropped (`:3012-3017`) BEFORE its output is drained, and only then is
`TimeoutError` raised; `tools/docker_code_runner.py:529-537` turns that into
`exit_code=-2`, `timed_out=True`, `stdout=""`. The interrupt path already does the
right thing: `_drain_partial_output` (`:2866-2906`) and `_interrupted_payload`
(`:2908-2940`). The ~280s per-call ceiling is NOT in this repository (no occurrence
of 280; `DockerCodeRunner.timeout` defaults to 30 at
`tools/docker_code_runner.py:141-144`) - it is a host/harness ceiling.

[PLAN] Drain the timeout path exactly the way the interrupt path already drains, so
a timed-out run still returns the output it produced. Practical consequence: run
verification as ONE command per invocation, because a kill loses the evidence of
earlier steps.

## 3. git_write has no cherry_pick, by design

[MEASURED] `tools/git_write_tool.py:196-197` documents the deliberate omission:
"Deliberately NOT exposed on the WRITE surface (design §C, §E6): fetch, reset,
clean, config, cherry-pick, rebase, and any ref/branch deletion". The operation
enum is 14 ops at `:211-219` and the dispatch at `:523-548`; the file is 1744
lines.

[PLAN] Either replay a commit as blob reconstruction through the existing
read/write surface, or add one narrow `cherry_pick` operation - this is an
operator decision, not a housekeeping one.

## 4. Lane isolation (the convention this file exists to enforce)

[MEASURED] One `/workspace` checkout shares one `.git`, and three lanes were told
to "work from the main checkout". Measured consequence: `/workspace` sat on branch
`fix/worker-panel-surface-truth` at f4ab2169 with 7 files uncommitted, and that
shared tree is what left PR #705 red (a partial commit of 2 of 9 files was built
against the old code). The workspace KB also anchors to the MAIN checkout by
design, so KB appends from any lane land in `/workspace/.thoughtmachine/knowledge`
- that is expected, not a lane violation.

[PLAN] The main checkout stays on `dev` and read-only; one git worktree per lane
(`.worktrees/<lane>` with its own branch). `git_write worktree_add` without
`branch=` leaves a DETACHED HEAD (measured: `.worktrees/dev-diag` detached at
f3ccde6f), so always create the branch first and pass `branch=`.

## 5. No visual output channel for a worker

[MEASURED] A worker's code runner returns text: the `DockerCodeRunner` envelope
is `success`/`exit_code`/`stdout`/`stderr`/`command`/`duration`/`timed_out`
(`tools/docker_code_runner.py:84-94`), and there is no field in it for a frame.
A tool result cannot carry one either - `ToolResultBlock.content` is a `str`
with no image part (`agent/core/ir.py:80-90`). A renderer does exist:
`VisualTool` (`tools/visual_tool.py:276`) screenshots one workspace file to a
PNG under `artifacts/visual/` (`:84`) and returns it BY REFERENCE - path, byte
size, MIME type - disclosing that "image delivery to the model awaits the
IR/provider prerequisite (ToolResultBlock image parts plus adapter support)"
(`:16-19`, `:96-101`). Images reach the model on ONE path only, a user message
(`agent/core/agent.py:1767`) carrying an operator-pasted screenshot
(`web_ui/backend/image_ingest.py:7`); no tool result path attaches one. So a
worker cannot see what it rendered, and "does this look right" is an operator
judgment.

[PLAN] This is a known ceiling, not a sprint item - no fix is proposed here. A
worker cannot self-verify appearance, so every UI task must end with an
operator look.
