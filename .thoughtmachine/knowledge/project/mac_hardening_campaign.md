# Mac hardening campaign

Owner: Main Agent (deliverable in docs/), Agent 1 (this ledger)
Status: OPEN — time-boxed
Opened: 2026-12-12
Delete this file when the campaign closes; do not let it become a permanent KB site.
Companion deliverable: docs/mac-hardening-campaign.md (does not exist yet).

Every bullet carries **[MEASURED]** (evidence in this repo/KB at `48522ae6`, cited
inline) or **[TOLD]** (operator recollection, unverified). Nothing else is asserted.

## Why now

[TOLD] A new user on macOS arrives in days. Architecture is not the risk — the
machine's design decisions are made and mostly settled. The first-run experience
is the risk. Every item below is something a macOS user meets before the machine
has done a day of work, and each fails in a way that reads as a broken product
rather than a mis-set-up one.

## CORRECTION — the Docker file-sharing toggle

This section outranks every other item on the page. It exists to stop a wrong
instruction being given to the new user.

- [TOLD] The plan was to tell the new user to select **VirtioFS** in Docker
  Desktop, for speed.
- [MEASURED] The KB records the opposite causal direction.
  `project/operator_observations.md` (2026-10-14, Infra Gen 41), L1047-1054 and
  L1305-1312: a macOS user's `git_read` failed with git's "dubious ownership"
  error — `fatal: detected dubious ownership in repository at
  /workspace/KI-Basis-Framework` (exit 128) — inside the container, while native
  git worked. Root cause: **Docker Desktop VirtioFS on macOS returning
  inconsistent file-ownership metadata (uid-flap)**. Cure: switch Docker Desktop
  to **gRPC-FUSE**. Closed by environment change; no code change, no
  `safe.directory` workaround.
- [MEASURED] The bug is already filed and HELD: `bug/virtiofs-uid-flap-macos`
  (`project/operator_observations.md` L1312).
- [TOLD] macOS expectations that follow from the same substrate: Docker Desktop
  runs a Linux VM; bind mounts are synthesized (VirtioFS / gRPC-FUSE), so
  `--user 501:20` does NOT change macOS host file ownership; a macOS runner has
  uid:gid 501:20, so `HARDENED_USER` becomes `501:20` and literal `1000:1000` /
  Linux tmpfs assertions go red.
  - [MEASURED] Provenance warning on the bullet above: the brief attributes it to
    `project/operator_observations.md` and it is **not there** at `48522ae6`. A
    grep of that file returns no `501:20`; a grep of `thoughtmachine/` and
    `scripts/` returns no `HARDENED_USER`. It is carried as [TOLD] until the
    section is located or re-measured on a Mac. Do not upgrade it to [MEASURED]
    by quoting the brief.
- [MEASURED] Unverified history: PR #101's merge SHA `f2e8bbb8` was checked with
  `git merge-base --is-ancestor f2e8bbb8 dev` and is NOT an ancestor of `dev`
  (`project/operator_observations.md` L981). Two other entries in the same file
  still read "Fix: PR #101 = `f2e8bbb8`" and "merged" (L1315-1317, L1335) — the
  file contradicts itself. Do not restate it as merged.

**What to tell the new user.** For correctness on macOS today the recommended
setting is **gRPC-FUSE**. VirtioFS is faster, and it is the documented cause of
the ownership failure above. Do not tell a new user to enable VirtioFS for
reliability: a mount that returns inconsistent ownership metadata is not a
reliability upgrade, however fast it benchmarks.

**The trade, stated rather than hidden.** gRPC-FUSE is I/O-slower. That is the
price of correct ownership metadata. Document the cost next to the recommendation
so the next reader does not "fix" it back. Do not let a benchmark reopen the
decision: if VirtioFS is ever re-tested, the test is the git "dubious ownership"
case — a `git` call inside a container against a bind-mounted repo, repeated
under bursty access — not a throughput number.

## The six concerns

Each item: what is reported, what the KB knows, one testable closing sentence.

### 1. Process spawn

- **Status:** OPEN
- [TOLD] Reported: the machine spawns worker processes, and a macOS user's
  checkout lives under `/Users/...`. The expected failure class is a hardcoded
  POSIX path in spawn logic that never meets a `/Users/...` shape on Linux.
- [MEASURED] The multiprocessing context is `spawn`:
  `tools/workspace/worker_runtime_process.py` L763 (`start_method: str =
  "spawn"`), applied at L848-850 (`_validated_start_method(...)` then
  `multiprocessing.get_context(method)`). The brief cites
  `agent/config/models.py` / `get_context("spawn")` for this fact; that file
  holds the config respawn-field tables, not the process context — corrected
  here so the next search starts in the right file.
- [TOLD] With `spawn` the child re-imports rather than inheriting the parent's
  memory, so a path computed at spawn time is computed from configuration on the
  user's machine. That is why this is a real risk, not a theoretical one.
- **Done when:** a worker spawned from a checkout under `/Users/<name>/...`
  completes a turn, and the spawn path contains no literal `/home/` or `/root/`
  string.

### 2. Git defaults

- **Status:** OPEN
- [TOLD] Reported: a `git commit` with no `user.name`/`user.email` fails
  outright. This is the first wall a new user hits, before any model call.
- [MEASURED] The KB already knows the fix shape, in this repo's own tool:
  `tools/git_write_tool.py` L38-41 defines `_NO_GIT_IDENTITY_ERROR` ("Cannot
  commit: no git identity. Set `git_identity` in the workspace config, or run
  `git config --local user.name/email`."), returned in place of git's advice
  block. The tool reads `git_identity` from workspace config, pins it for that
  invocation only, and deliberately never invents a fallback (L33-37: a commit
  attributed to the wrong author is worse than a refused commit).
- [TOLD] Consequence for this campaign: mirror the same remedy at workspace init
  — seed a safe fallback identity, e.g.
  `ThoughtMachine Agent <agent@thoughtmachine.local>`, at init, and never
  overwrite a value the user already has. The placement matters: the tool refuses
  an *in-tool* fallback, but a `git_identity` written into workspace config at
  init is exactly the remedy the error message already names.
- **Done when:** a fresh workspace on a machine with no global git identity can
  commit both through `git_write` and through a plain `git commit` in the
  container, with the identity seeded at init and no existing user value
  overwritten.

### 3. Provider setup

- **Status:** OPEN
- [TOLD] Reported: the user must be able to add an OpenAI-compatible endpoint
  (e.g. Ionos) plus a model name from the UI, with no manual JSON edit.
- [MEASURED] No KB entry on the macOS/provider-setup path was located for this
  worktree, and no citation was supplied with the report. The item is carried on
  the report alone; do not cite it as measured until someone finds the surface.
- **Done when:** a new user adds an OpenAI-compatible endpoint and model name
  through the UI and runs one turn, with no file edit at any point.

### 4. Startup script

- **Status:** OPEN
- [TOLD] Reported: Windows users hit vite on port 5173 and multiple terminal
  spawns. Desired behaviour: `--serve-frontend` serves `dist` on port 8000 and
  does NOT spawn vite.
- [MEASURED] No `--serve-frontend` flag exists today: the arg loop in
  `start_thoughtmachine.sh` L56-81 accepts `--dev`/`-d`, `--prod`/`-p`,
  `--check-only`, `--doctor`, `--rebuild-frontend`, `--help`/`-h`, and nothing
  else. The flag is a proposal, not a description of current code.
- [MEASURED] DO NOT create a second entry point. `start_thoughtmachine.sh` already
  exists with `--check-only` (also `TM_CHECK_ONLY=1`: L25-26, L60, L82-84),
  delegating to `scripts/doctor_checks.py`
  `--check-{tools,docker,stale-containers,port,node,dotthoughtmachine}`
  (`project/operator_observations.md` L977).
- [MEASURED] Defect (a) — `--check-only` is NOT a Docker gate. A failed Docker
  check is downgraded to a warning and the script continues into the
  `[3/8] Stale containers cleanup` stage: current code, L503-505
  (`permission_denied`), L525-527 (`daemon_down|lib_missing`), L547-549 (any
  other reason). The script's own contract is "run ONLY the preflight checks,
  then exit 0" (L25-26), so any CI lane asserting only the exit code passes
  vacuously — as `project/operator_observations.md` L978 already records. That
  entry cites `start_thoughtmachine.sh` L242-287, L397; those line numbers are
  from 2026-10-14 and have drifted (the file is now 845 lines), so re-locate the
  branch before quoting them.
- [MEASURED] Defect (b) — the macOS launcher bug class: the script assumed
  Linux-only tools (PR #101; `project/operator_observations.md` L1314-1317). The
  current file carries BSD-`ps` probing at L243-289, consistent with that class
  having been worked since.
- **Done when:** one entry point, OS-detected, and a Docker-less or node-less
  host fails loudly instead of continuing with a warning.

### 5. Host Bash / vault edit

- **Status:** OPEN
- [TOLD] Reported: the operator remembers manually editing a vault config file
  to make host shell work.
- [MEASURED] Where that edit lands: workspace ceiling =
  `<vault>/workspaces/<workspace_id>/config.json`, key `permissions`; session
  grants = `<vault>/workspaces/<ws>/sessions/<session_id>/permissions.json`,
  with a legacy fallback in the session record's
  `metadata.session_config.session_permissions`. `thoughtmachine/permission_store.py`
  L17-25 pins the exact layout and the read order (sidecar first, then legacy).
  Sources: `thoughtmachine/permission_store.py` ~107-300, and
  `project/d1_permission_lifecycle_recon.md` Q2. That second file does **not**
  exist at `48522ae6`, even though `scripts/kb_size_baseline.json` still carries
  a key and a size for it. Treat the Q2 citation as unavailable until the file is
  restored.
- [MEASURED] Authority model, three layers only: kill switch / workspace ceiling
  = max / session grant = effective. The `host_bash` vocabulary is
  `banned | ask | allow` (`security/resource_catalog.py` L145 for the session
  catalog, L230 for the workspace-ceiling vocabulary). A session grant that says
  `allow` while the workspace ceiling says less is clamped on `host_bash`'s own
  scale, `banned < ask < allow` (`security/security_gate.py` L411-441).
- [MEASURED] A script already exists for exactly this manual edit:
  `scripts/vault_permission_cleanup_dryrun.py` (read-only dry run; prints the
  plan, performs no writes). Its write side is
  `scripts/vault_permission_migrate.py` (`--apply`), which reuses the dry-run
  module as its single source of analysis. Prefer either over hand-editing vault
  JSON.
- **Done when:** a documented, supported path to enable host shell exists that
  does not require hand-editing vault JSON, and its failure mode names which of
  the three layers refused.

### 6. Docker/RAM + file sharing

- **Status:** OPEN
- [TOLD] Reported concern: Docker and RAM on macOS, read by a new user as "the
  machine is heavy".
- [MEASURED] The file-sharing half is owned by the CORRECTION section above;
  nothing in this item overrides it.
- [TOLD] RAM: Docker Desktop requires dedicated RAM because it runs a Linux VM.
  This is expected. Document the number the user must allocate; do not file it,
  and do not call it a bug.
- [TOLD] Apple Silicon: x86/amd64 emulation is a separate toggle from file
  sharing. Do not conflate them when diagnosing a slow boot, and do not present
  one as a fix for the other.
- **Done when:** the guide names the two Docker Desktop settings to change, in
  order, and states what each one costs.

## Not in scope

- bubblewrap / seatbelt host sandboxing — V3.1, not being built.
- Any new CI lane that requires Docker Desktop on macOS — the boundary
  `project/operator_observations.md` L979 already names explicitly ("No CI lane
  uses Docker Desktop + VirtioFS"), so that no reader expects one job to close
  both bug classes.

## Rot guard

- This file is a ledger, not a guide. User-facing prose goes to
  `docs/mac-hardening-campaign.md`; this page keeps evidence, status and
  citations.
- Do not create sibling files for individual items. Append here — a file per item
  is how a time-boxed campaign becomes a permanent KB site.
- When the campaign closes, delete this file and remove its
  `scripts/kb_size_baseline.json` entry in the same commit. Do not leave the
  baseline key behind.
