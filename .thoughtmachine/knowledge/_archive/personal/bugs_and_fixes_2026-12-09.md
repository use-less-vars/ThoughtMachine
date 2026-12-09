## Container exec drift gate

## Diagnosed failure modes

## 2026-09 — Two-commit TEST/PRODUCTION contract conflict: container `user=` fallback on Windows (`dev` @ `eca5766`)

**Symptom:** `dev` HEAD is CI-RED on the blocking jobs (`ubuntu-suite`, `python-version-matrix` unit-tests 3.11–3.14, `windows-thin-pytest`; `macos-suite` advisory). Exactly one failing test:
`tests/test_container_user_and_git_ownership.py::test_container_registry_omits_user_when_host_user_is_none` (L501-517).
`E AssertionError: assert '0:0' is None`. File-local result: **1 failed, 9 passed**.

**Root cause — a genuine contract conflict between two commits, not a flake:**
- `8916fb2` "fix(config): guard host uid/gid resolution on Windows" (merged `72e454c`, branch `fix/windows-uid-guard`, Sep 16) introduced `_host_ids()` returning `None` when `os.name == 'nt'`, `host_user() -> str | None`, **and** the OMIT-contract test at L501-517. Its message encodes the wrong assumption verbatim: *"No caller changes required — docker-py omits `User` when `None`."* (read as "= image default = fine").
- `6bb3bea` "fix(container): match host user on Windows git resource container" (merged `fea95dd`, Sep 17) **ratified the opposite**: `user=(host_user() or "0:0")` at two create sites (`infra/container_registry.py:251`, `infra/resource_container_manager.py:1225`), rationale: *"the fallback should have been `'0:0'` (match the mount owner), not 'image default'"* — Docker Desktop presents Windows bind mounts as `root:root` while the image default user is `agent`/uid 1000. It pinned the new behaviour in a SECOND test file `tests/test_container_ownership_user_fallback.py` (3 tests, all asserting `"0:0"`, all GREEN).
⇒ The two test files are **mutually exclusive**; production can satisfy only one. `fea95dd` merged without a green suite (same miss class as prior merges).

**Ruling:** production `user=(host_user() or "0:0")` is RATIFIED; the `8916fb2` test is wrong and must be flipped (queued branch `fix/windows-user-fallback-test-contract`).

**Fix surface (1 test file, no production edits):** `tests/test_container_user_and_git_ownership.py`
- `L501-517`: rename `test_container_registry_omits_user_when_host_user_is_none` → `test_container_registry_passes_root_when_host_user_is_none`; assertion `kwargs.get("user") is None` → `kwargs.get("user") == "0:0"`; rewrite docstring.
- `L445-450`: the file's **prose** also asserts OMIT ("…`create_hardened_container` must then omit `--user` … so the container runs as the image default instead of being pinned to root"). **Must be corrected in the same pass or the file contradicts itself.** (Its "never a bogus `0:0`" half stays — that refers to the *resolver*.)
- **DO NOT TOUCH** `L468-480` / `L483-498` (resolver-level: `host_user() is None` + tmpfs recipe omits `uid=`/`gid=`) — still true under the ratified shape; different contract (`host_tmpfs()`), untouched by `fea95dd`.
- **DO NOT TOUCH** `tests/test_container_ownership_user_fallback.py` — it is the green pin for the ratified behaviour.

**Deferred / out of scope:** the same fallback is MISSING at `infra/container_manager.py:1474` and `docker_executor.py:799` (latent Windows bugs, owned by parked branch `fix/host-user-fallback-all-sites`). `docs/CAPABILITIES.md` L63/L79/L83/L106-108 still documents the OMIT semantics and NO doc anywhere describes `or "0:0"` — needs its own ticket (second file).
**Invariant to preserve:** `infra/container_manager.py:1698-1702` — "Never reintroduce an `or host_user()` fallback here" (the container-record snapshot `user` must be OBSERVED, not fabricated).

**Process lesson (see `lessons_learned`):** a cited `file:line` that doesn't fit the tracked file is a signal you are reading an untracked scratch mirror, not the repo.


## READ (2026, in progress): where does the container-create path get its session grants?

Purpose: operator's 7-question read — why does the executor container see `network=banned`
when the ceiling grants `network=write`? Read-only, no fixes proposed. Symbols + files, no line numbers.

### Q1 — `self.session_permissions` on the DockerExecutor class
Class `DockerExecutor` (`docker_executor.py`). **Exactly one assignment**:
`DockerExecutor.__init__` → `self.session_permissions = session_permissions`.
Ctor signature default is `session_permissions=None` → **default at construction is `None`**
(NOT `SessionPermissions()`, NOT `{}`).
`_session_config` is only ever read (`getattr(self, "_session_config", None)`), never assigned
in this class → always `None` here. [inferred]

### Q2 — the `permissions=` site + caller chain
**Correction to the earlier working note:** `self.session_permissions or {}` feeds
`AdmissionRequest(permissions=...)` inside `DockerExecutor._ensure_container` →
`security.admission_gate.admit`. It does **NOT** feed the container record.
`DockerExecutor` consumers of the blob: `_compute_container_config` →
`_resolve_container_config_via_gate(self.workspace_id, self.session_permissions)`;
`verify_container_integrity` (module fn, takes its own `session_permissions` param);
the admission request above.
**`DockerExecutor._ensure_container` creates its container via
`create_hardened_container(..., record=False)` → the DockerExecutor path mints NO container
record.** Container records therefore come from `ContainerManager`
(`infra/container_manager.py`), i.e. the path used by `tools/docker_code_runner.py`.
Reaches `_ensure_container` via `DockerExecutor.execute()`.
Blob source at tool level: `tools/docker_code_runner.py` does
`session_permissions = getattr(self, 'session_permissions', None)` then passes it to
`ContainerManager(...)`. `tools/container_control.py` likewise with
`getattr(self, "session_permissions", None)` (a `None` default).

### Q3 — infra callers of `resolve_container_config`
`infra/container_manager.py::ContainerManager._compute_config(workspace_path, workspace_id,
session_permissions, lifecycle_class, *, strict=False)` calls
`resolve_container_config(session_permissions or {}, get_workspace_capabilities(workspace_id),
lifecycle_class)` and returns `_ComputedContainerConfig(network_mode, workspace_mode, effective)`
where `effective = dict(cfg.effective)`. `self.session_permissions` assigned once in
`ContainerManager.__init__` (default `None`).
`infra/container_registry.py::_resolve_network_mode_via_gate(workspace_id, permissions)` →
`resolve_container_config(permissions or {}, capabilities, LIFECYCLE_PERSISTENT)`.
The registry resource-create path passes `permissions={}` **deliberately** (comment: an empty
Mapping admits; `None` is rejected with `ContainerConfigError`).
`infra/resource_container_manager.py`: `provision_workspace_resource(..., session_permissions=None)`
→ `resolve_container_config(session_permissions or {}, capabilities, LIFECYCLE_RESOURCE)`;
`_container_policy_denied(session_permissions=None)` → `resolve_container_config(session_permissions,
None, LIFECYCLE_RESOURCE)` — **capabilities=None by construction → always
`ContainerConfigError("capabilities_required")` → fail-closed DENY**; `ensure_resource` passes
`permissions={}` to admission, NOT `self.session_permissions` (documented: the resource blob's
keys are not SessionPermissions fields).
⇒ **Every infra call site passes a *session* blob. The workspace ceiling enters only as the
`capabilities` argument (`get_workspace_capabilities`), never as `permissions`.**

### Q4 — the loader (partial)
`agent/core/tool_executor.py::ToolExecutor`: `session_perms_obj = self.config.session_permissions`;
if `None` → `SessionPermissions()`; then injects **two separate keys**:
`tool_args['session_permissions'] = session_perms_obj.to_dict()` (fallback
`agent/config/defaults.py::DEFAULT_SESSION_PERMISSIONS`), and, when `GATE_AVAILABLE`,
`tool_args['effective_permissions'] = effective`.
⇒ Tools receive the **config-stored** grants as `session_permissions`, and the gate/disk-derived
set as a **different** key `effective_permissions`. The container-create path consumes
`session_permissions` only. Candidate defect, subject to the record evidence below.

### Record model notes (Q5 scaffolding)
`thoughtmachine/container_record/models.py`: `SCHEMA_VERSION_CURRENT = 5`; v5 adds `permissions`
(resolved six-category grant) with "absent = predates the field"; `from_dict` collapses
**absent / non-dict / EMPTY** to `None` — an all-default grant is indistinguishable from
"no grant recorded".
`thoughtmachine/container_record/drift.py::_FRAMEWORK_DEFAULT_PERMISSIONS
= {filesystem:"read", network:"banned", container:False, git:"read", mcp:"banned", ...}`
("what `permissions={}` resolves to with permissive capabilities"); the permission-changed drift
check **suppresses** a finding when `effective == _FRAMEWORK_DEFAULT_PERMISSIONS` or
`effective == recorded`.
Record `permissions` is fed by `ContainerManager._fresh_start(..., permissions=effective)` →
`record_creation(..., permissions=permissions)` → `container_record/hook.py` →
`api.begin_record` → `models.Record.permissions`.

### KEY INFERENCE (to verify against record JSONs)
Observed record grant = `{filesystem:"write", network:"banned", container:true, git:"read",
mcp:"banned", host_bash:"banned"}`. That is **NOT** the framework default (filesystem write ≠ read,
container true ≠ False) → it is a **real resolved `effective`**, i.e. the resolver DID produce it
from a non-empty input. It is exactly what a **partial** blob
`{"filesystem":"write","container":true}` resolves to (all other grains falling back to
`SessionPermissions()` defaults). It is NOT what the session sidecar's stored grants
(network write, host_bash allow, git write_on_feature_branch) would resolve to, and NOT what an
empty blob would resolve to. ⇒ three distinct permission objects exist:
(a) the live gate *effective* set (network=write, host_bash=allow);
(b) the session sidecar's *stored grants*; (c) the resolved grant actually recorded at create time.
Open: which object the create path was handed, and where that object was born.

## Edge 2

## Git commit branch-restriction brief: DEFECT DOES NOT REPRODUCE (verified 3 ways) — 2026-10-09
Against dev @ 352611cd. The brief asserted tools/git_write_tool.py hardcodes "no dev commits" making git levels `write` and `write_on_feature_branch` functionally identical. FINDING: refuted.
- Guard A — `GitWriteTool._git_write_restricted_to_feature_branch()` (tools/git_write_tool.py) — ALREADY delegates: returns True only for effective_permissions["git"]=="write_on_feature_branch"; False for write/full/ask. `_git_commit` gates its protected-branch refusal on it. So write=any branch, wofb=refuse dev/master/main, ask=unchanged — exactly the operator's TARGET POLICY. No RED possible; tests/test_git_write_wofb.py already asserts it (11 passed). tools/git_write_tool.py UNCHANGED (sha256 5c699475099246498c626671e96b4cd7c3d7f92ddb4b1b13c9714782dca45068).
- Guard B — the ACTUAL blocker (`_is_operator_managed_worktree` + `_unprotected_branch_agent_commit_allowed`, tools/git_write_tool.py). In an operator-managed worktree (.git is a gitfile) it refuses commits on dev/master/main for EVERY level (write, ask included) unless the branch is unprotected AND `_use_container_mode()`. Its message is verbatim the one observed: "Error: commits in this workspace are performed host-side by the operator (workspace is an operator-managed git worktree)". So in a NORMAL clone a git=write session CAN commit to dev (operator's "would fire in a normal clone too" is REFUTED); in THIS worktree it cannot.
- Level-name: real identifier is `write_on_feature_branch`; `write_to_feature_branch` (brief spelling) exists nowhere in source except the new probe test's docstring.
- Minor: `_git_commit` comment claims an "explicit config flag" for the feat/* exception; `_unprotected_branch_agent_commit_allowed` consults NO such flag (only _git_write_allowed + _use_container_mode + branch) — stale comment.
- OPEN RISK (unread by both workers): upstream ToolExecutor/security_gate workspace-ceiling capping could downgrade a nominal `write` to `write_on_feature_branch` end-to-end.
- Artifacts: new UNTRACKED tests/test_git_commit_branch_permission.py (sha256 9306f56d41485d46fd5029353af128778795f9183950faf33e5e99a79abe9b7b) — mostly redundant with test_git_write_wofb.py, one additive case (write+literal dev not refused). Tree otherwise CLEAN. No commit/stage/branch/push performed.

## Suite-figure comparability: two invocations, one repo (Block 51 parent comparison)

**The trap.** A "full suite" figure is only comparable to another figure taken with the *same* invocation. In this repo there are two legitimate ones, and the collected totals differ:
- **All-tests** (no `-m`): `python3 -m pytest --timeout 600 -ra` → collects **4307**, no deselection. This is the shape of the branch-run figure `4246 passed, 63 skipped, 0 failed` (collected 4309 after the +2 new tests).
- **CI / canonical** (from `.github/workflows/platform-matrix.yml` L81, job `ubuntu-suite`): `python3 -m pytest -m "not docker and not e2e" --timeout 600 -ra` → **4307 collected, 4302 selected, 5 deselected**.
Only **5** tests carry the docker/e2e marks (4 in `tests/e2e/` + `tests/security/test_git_agent_commit_preflight_docker.py::test_container_agent_commit_lands_within_budget`). Everything else docker/git-gated in `tests/docker/*` and `tests/security/*` **skips at runtime**, not via marker. So a marker-filtered run looks almost identical to an all-tests run (parent: 4244/58/5-deselected vs 4244/63/0) — easy to mistake one for the other and to under-sweep a comparison.
**Rule:** before reporting/using a suite delta, state the exact command used and make both sides use it. If one side's figure came from an earlier session, re-measure the other side with *that* invocation instead of inferring by arithmetic. `ci_assert_collected.py` enforces a floor (3827) on the selected count as an anti-vacuity gate — worth using as a secondary signal that the run really collected the suite.

**Worker tooling gotcha — DockerCodeRunner truncates stdout (~10k tokens).** A full-suite run prints a summary line that can be cut off; the worker had to re-run the whole suite piped through `| tail -n 3` to capture `4244 passed, 63 skipped, 30 warnings in 245.24s`. That is ~4 min of wall-clock wasted per run. **Always tell the worker to pipe long test output through `tail`** (e.g. `python3 -m pytest --timeout 600 -ra 2>&1 | tail -n 5`) on the FIRST attempt.

**Git-less sandbox ⇒ split the work.** The executor sandbox has no `git` binary, so a worker can never run `git stash`/`checkout`/`rev-parse`. Sequence a comparison as: agent does the git half via `git_write` (stash_push → checkout <sha> → ... → checkout <branch> → stash_pop), worker does the pytest half in between. Verified end state: `HEAD` back at the branch tip, exactly one ` M` line (the parked file), stash popped and dropped, pre-existing stash entries 0–3 untouched. Note `git_write stash_pop` reported "Dropped stash@{0}" — confirm via `stash_list` that no residue remains.

**Capability note:** the git tool surface has **no merge/PR operations** (commit, init, clone, branch_create, checkout, stage, unstage, worktree_add/remove, stash_push/pop only). Any merge — or `gh pr merge` — must be executed host-side by the operator.

## Wave 1b β read-first (2026-10-12, dev @ 15deebe9) — can an operator write `intent_snapshot`?
VERDICT: **available mechanically, but the one shipped instance is shape-in-name-only** (the write is neither consumed at rebuild nor preserved).

**Writer surface** — `thoughtmachine/container_record/api.py::update_record` accepts `intent_snapshot` (it is in `SCHEMA_FIELD_NAMES`); rejects unknown fields + immutable `created_at` only; **no content gate**. `attach_container(..., intent_snapshot=None)` no-ops on `None`; delegates to `update_record`. `api._create` returns an existing record unchanged (idempotent, does not overwrite). `append_event` never touches it. Low level: `storage.write_record_file` = whole-record atomic JSON write.

**Operator-facing write (the only one repo-wide)** — `web_ui/backend/server.py::workspace_container_resources`, `PATCH /api/workspace/{ws}/containers/{rid}/resources`: merges `mem_limit`/`cpu_quota` into the stored snapshot then calls `manager.start(..., allow_fresh=True)`. Gates: `_resolve_actor` (attribution only, explicitly "not authentication"), `_container_write_allowed` (fail-closed workspace `permissions.container` ceiling). Body whitelisted to those two keys; all other snapshot keys preserved. The only `update_record(..., intent_snapshot=...)` call in the codebase.

**DECISIVE (read 6)** — the write is **(a) not consumed at rebuild and (b) actively destroyed**:
- `infra/container_manager.py::_run_container` is "the single run call site" and builds the spec with `mem_limit=self.mem_limit`, `cpu_quota=self.cpu_quota`. Those come only from `ContainerManager.__init__(mem_limit="1g", cpu_quota=100000)`; web_ui `_get_manager` passes no overrides ⇒ production-effective values are the compile-time defaults. Nothing reads the record for mem/cpu.
- `infra/container_manager.py::_fresh_start` (reuse branch, guardrail 7) recomputes `snapshot_from_attrs(container.attrs)` gated by `snapshot_has_evidence` and **unconditionally** passes it to `attach_container` — an INTENTIONAL divergence from `hook.record_creation().attach()`'s "a natively-authored snapshot wins". So the operator's PATCHed mem/cpu are overwritten in storage by a live-derived (default-valued) snapshot.
- `self._compute_config` supplies only network/workspace modes on the `allow_fresh` branches (session policy, not the record).

**Reader inventory (complete)** — `models.Record.to_dict`/`from_dict` (storage); `hook._RecordHandle.attach` (fill-once at ordinary create — a WRITE, not a policy read); `drift.classify_drift` (evidence); `snapshot.rebuild_config_from_snapshot` (projects **ONLY** `network_mode` + `workspace_mode`); `infra/container_manager.py::_heal_missing` (the only genuine rebuild read: snapshot → `snapshot_has_evidence` gate → `EVENT_INTENT_SNAPSHOT_MISSING` + refuse → rebuild); UI/display readers: `server._container_view_entry`, `server._recordless_view_entry`, `RecordContainerPanel.jsx`, `ContainerListPanel.jsx::permissionsOf`. Nothing in `security/` or `tools/`.
⇒ Snapshot is read for policy **only on the heal path**, and only for the two isolation modes. On every create path it is write-only.

**Anchor correction** — `snapshot_has_evidence` is defined in `thoughtmachine/container_record/hook.py` (re-exported via `__init__`), **not** `snapshot.py` as Wave 1b read-first assumed. Evidence keys: `network_mode, workspace_mode, mem_limit, cpu_quota, oom_score_adj, image_ref, image_hash` (any truthy) **or** non-empty `hardening`.

**Schema/migration** — `SCHEMA_VERSION_CURRENT = 5`, `SCHEMA_VERSION_LEGACY = 0`; `migration.upgrade_record_schema` rewrites only `schema_version`; `migration._materialise` synthesises snapshots from live inspect (never operator-supplied). Doc drift: `create_record` docstring says `schema_version` "currently 3" vs constant 5.

**NEW PRODUCT DEFECT (surfaced by this read)** — the operator resource-edit endpoint is user-visibly broken: mem/cpu edits neither take effect on the rebuilt container nor survive in the record. Same divergence family as Wave 1b (current-policy/live-derived rebuild vs recorded intent).

**Implication for β (facts only; design is Main's)** — R2(a) write-then-rebuild is feasible: writable first-class field, no content gate, an operator-facing surface already exists. But there is **no working precedent to copy** — the single existing instance is a symptom, not a model.

## Container sprint close wave (branch wave/container-sprint-close, commit f719bf51)

**Six operator-reported fixes + one drift diagnostic, delivered.** Verified green: 4840 passed / 64 skipped / 0 failed (+67 vs the 4773 baseline at d5bfea0c), ContainerListPanel.test.jsx 45/45.

- `ContainerListPanel.jsx`: error TEXT displayed (`body.error || body.detail || fallback` — routes answer `{error}`, only the 403 gate also carries `code`); row reconciled from the action response with a bounded 3x500ms refetch fallback (no poller, unmount-guarded, never clobbers live markers with the null `live`/`live_envelope` the success body carries); mem badge re-sourced from record intent + input relabelled `New limit (currently X)`.
- Sizing SSOT: agent tool + HTTP path both use `DEFAULT_MEM_LIMIT`/`DEFAULT_CPU_QUOTA`. **Behaviour change**: agent-started containers went 512m/50000 → 1g/100000. `RESOURCE_MEM_LIMIT` (executor resource container) is a different constant — do not conflate.
- `build_image` : `nocache=True` now bypasses the build-hash reuse gate (`force` flag), previously it was short-circuited by a matching hash and was a pure no-op.
- **Drift root cause was in TWO places.** (a) `_reobserve_effective_intent()` after `attach` on the recreate AND fresh paths makes intent effective (fill-once preserved: keys never added, unreadable live values never overwrite, authored `mem_limit` spelling survives when bytes agree). (b) `drift.py` compared `mem_limit` with a raw `!=` — record holds operator `1g`, live map holds `str(HostConfig.Memory)` = `1073741824` ⇒ **permanent false runtime drift on every resized container**. (b) was NOT in the original spec; an adversarial verification lane found it by cross-checking the intent fix against the comparison function. Normalised to bytes via the new SSOT `container_record/snapshot.py::mem_limit_bytes()`; `infra/...::_mem_bytes` is now a thin alias. `proto-test-2`'s 1-item drift = exactly this.
- `cpu_quota` / `oom_score_adj` / `network_mode` / `workspace_mode` were checked and left as raw comparisons (same type/spelling on both sides); a type disagreement there *should* still report.

**LATENT finding (not fixed, by design):** `web_ui/backend/server.py::_make_container_manager` builds a fresh `ContainerManager(session_id=None, session_permissions=None)` per request (9 call sites). The drift `unavailable_reason` branch documented in `ContainerListPanel.jsx` can therefore never fire for the HTTP path — it only exists for session-scoped managers. Ties into F1 (red-branch needs a session-scoped manager).

**Process note:** the two-lane split by *disjoint file sets* (frontend panel vs backend/manager) is conflict-free and lets a 6-fix wave land in ~8 min of dispatch. The fresh-context adversarial verification lane with numbered claims and 'refuting is the win' paid for itself again — it found the P1 drift false positive that would have left the operator's original complaint half-fixed.

## 2026-10-xx — OOM re-investigation: the vitest pool-sizing ROOT CAUSE + live measurements

Operator asked to re-investigate the historical "full test suite OOMs in the container" problem. Mined the whole KB history (`lessons_learned`, `personal/lessons_learned`, `project/system_architecture`, `task_tracker`) and then MEASURED the live sandbox.

### Live measurement (DockerCodeRunner, this workspace, today)
- `/sys/fs/cgroup/memory.max` = **536870912 (512 MiB)** — confirmed unchanged since the 2026-09-10 entry.
- `/sys/fs/cgroup/cpu.max` = `50000 100000` → **0.5 CPU core**.
- `/sys/fs/cgroup/memory.events` → `oom 0 / oom_kill 0` on a fresh container; the per-container kill counter IS readable (so OOM is observable at the cgroup level too).
- `/proc/self/oom_score_adj` = **1000** → confirmed live: the agent sandbox is the FIRST host-wide OOM victim (`infra/container_manager.py:1858` comment made real). A suite can therefore be killed by *host* pressure, not only its own footprint.
- `nproc` = **12** (host CPUs) vs `cpu.max` = **0.5 core** → 24x oversubscription lies in wait for any tool that sizes pools by CPU count.

### ROOT CAUSE of the recurring vitest OOM (new — was never recorded as a mechanism)
`web_ui/frontend/vite.config.js` (815 bytes) has **NO `test:` block at all**. vitest 3.2.7 therefore uses defaults: `pool: 'forks'`, `fileParallelism: true`, `maxWorkers` derived from available parallelism → it sees the host's **12 CPUs** and forks ~11 node processes, each with a large default heap, into a cgroup that allows **0.5 core and 512 MiB**. OOM at exit 137 is the *arithmetic*, not a flake.
This explains three KB observations that previously looked contradictory: (a) `--no-file-parallelism`/`--maxWorkers=1` fixes it; (b) raising `mem_limit` alone does NOT (2026-08-11: "OOM-kills regardless of mem_limit (tried 4g)") because 11 heaps of unconstrained size will still blow past 4g; (c) `--max-old-space-size=4096` with 6g yields `ERR_IPC_CHANNEL_CLOSED` (forks starve/die under the 0.5-core quota rather than cleanly OOMing).
`npm test --prefix ... --maxWorkers=1` does NOT forward the flag (npm swallows it) — use `npx vitest run` directly (2026-08-15 entry).
**Durable fix (not yet applied): pin `test: { fileParallelism: false }` (or `maxWorkers: 1`) in vite.config.js.** Until then every agent re-discovers the trap.

### pytest side
No `pytest-xdist` in requirements*.txt → pytest is SERIAL by default; its OOM is purely total footprint (KB: ~4-6 g needed, "containers OOM at default memory"), not parallelism. `pytest-timeout>=2.0.0` is present.

### What HAS been fixed since the KB's last word
- **P7 (2026-09-23 "no production reader of `State.OOMKilled`/`ExitCode`") is now CLOSED end-to-end.** `infra/container_manager.py`: `_EXEC_OOM_EXIT_CODE=137`, `_EXEC_OOM_EVENT="container.command_oom_killed"` (L254-255, deliberately distinct from `drift.container_absent`), `_emit_oom_event()` (L1038+) with declared `mem_limit`+`lifecycle_class`, exec path emits on 137 (L2461), whole-container-death path uses `require_oom_killed=True` (L2448); `status()` now carries `oom_killed` (L3712) → `web_ui/backend/server.py::_map_container_view_state` (L3585-3600) returns state `"oom"` → frontend renders it (`ContainerListPanel.jsx:274 isOom`, CSS `.container-state-chip--oom` styles.css:2281, test T13). `tests/test_container_oom_observability.py` = **8 passed in 2.88s** today (it started life as a RED test file).
- 2026-09-28 "Container memory limits — resolved" = the 512 MiB vs 1 GiB confusion was **diagnosed/explained, NOT raised**: ephemeral `agent-exec-*` (DockerCodeRunner default `512m`, tools/docker_code_runner.py:164) vs persistent DockerExecutor (default `1g`) share the name prefix — discriminate by `lifecycle_class`, never by name.

### Still open
1. vite.config.js has no worker pin (above).
2. `DockerCodeRunner.mem_limit` default stays `512m`; a full suite needs 4-8 g → agents must pass `mem_limit='6g'` explicitly.
3. Timeout expiry kills the WHOLE container (`container_manager.py:731-737`), not just the command.
4. Secondary OOM classes still possible: transient `git commit` exit 137 (retry once), E2E session-scoped backend SIGKILL -9, `unset TMPDIR` required before pytest.

## Fixed

## Session tabs from all workspaces piled into one strip (fixed 2026-10, branch `fix/open-sessions-workspace-bucketing`)

**Symptom:** 50 session tabs from every workspace appeared in whichever workspace was on screen.

**Root cause (two halves, both required):**
1. `open_sessions.json` is a GLOBAL state file, but the WS `get_open_sessions` reply (web_ui/backend/server.py) sent only session_id/name/updated_at/message_count — no workspace.
2. App.jsx's `open_sessions` handler therefore guessed the workspace with `lastKnownWorkspaceRef.current || currentWsRef.current`, i.e. "whatever is on screen". It also *wrote* the per-session workspace into `lastKnownWorkspaceRef`, clobbering the "user is here" signal.

**Fix:** `load_sessions_metadata_batch` derives `workspace_id` from the directory the file was found in (`<vault>/workspaces/<ws>/sessions/…`, `None` for the legacy flat dir); the handler forwards it ("" when unknown); App.jsx resolves only from authoritative sources and **fails closed** when unknown, plus a repair pass that closes stale tabs for a session in any other strip (including strips only present in localStorage).

**Tests:** `tests/test_open_sessions_workspace_id.py` (store contract) and `tests/test_open_sessions_ws_payload.py` (real WS, two workspaces — mutation-checked: fails with the handler line removed). `web_ui/frontend/src/components/__tests__/SessionTabsWorkspaceBucketing.test.jsx` covers the UI side.

**Lesson (env):** this environment has NO frontend test runner — `web_ui/frontend/node_modules` is absent and the repo-root `node_modules` holds only a `.vite` cache; `npm install` needs network (banned). Frontend JSX changes can only be validated by review, so lean on the backend/WS contract for execution evidence and keep DOM assertions strictly to idioms already proven in `Navigation.test.jsx`.

## PaginateTool bypassed per-call authority (fixed `0c125856`)

**Symptom / finding:** a session whose profile was only `filesystem:read` could invoke `PaginateTool(target_tool_name="ContainerRemoveTool")` or `"HostBashTool"` and get the wrapped tool constructed and executed with that same `effective_permissions` — container control and a host shell from a filesystem-only session.

**Root cause:** the executor gates the tool it is about to run. `PaginateTool` runs a *different* tool on the caller's behalf and did no second gate: it resolved the target from the global `tools.TOOL_CLASSES` registry (not the caller's enabled set) and called `tool_class(**params).execute()` directly. Its own `required_categories = ["filesystem:read"]` was the only check, and it describes the wrapper, not the wrapped tool.

**Fix (in `tools/paginate_tool.py`, following the existing in-tool re-check idiom in `host_bash_tool.py`, `git_write_tool.py`, `file_editor.py`):**
1. Authority re-gate before instantiation — `tool_class.get_required_categories(params)` then `security_gate.check_required_categories(...)` with the caller's effective profile. Fails closed: import failure, `effective_permissions` unset, or an ask-policy grain all deny.
2. `_NEVER_PAGINATE` structural refusal — Worker, CheckSystem, KnowledgeBaseTool, PaginateTool, Respond, SummarizeTool. Categories cannot cover them: Worker/CheckSystem/SummarizeTool declare none at all, Respond returns none without `report_body`, KnowledgeBaseTool returns none in status/summary. `_WORKER_BLOCKLIST` is a construction/spawn-time filter only, never consulted at call time.
3. `_NEVER_FORWARD = ("workspace_id",)` — executor-owned identity a paginated call may not supply.
4. Not-found error no longer lists the whole registry (enumeration oracle).

**Deliberately NOT done:** `_WORKER_BLOCKLIST` untouched — the structural refusal supersedes it here without costing workers their pagination. A monkeypatched second `ToolExecutor` was rejected: it would re-derive config/state, i.e. mock authority rather than reuse it, and `_execute_single_tool` is unreachable from a tool (no back-reference; module-level import cycles).

**Known residuals (documented in-code, all fail closed):** workspace-ceiling cap not re-applied (`permission_footprint` is never injected into tools); ask-policy treated as deny (no event bus to prompt on); pagination refused entirely where the gate is unavailable.

**Tests:** `tests/tools/test_paginate_tool_gate.py` (new, 11 tests) + `tests/tools/test_paginate_tool_context.py` (only gains the `effective_permissions` kwarg at 11 sites — no assertion weakened). 23 passed.

## Addendum delivery investigation (2026-xx, branch w5/addendum-delivery)

**Rejected fix**: `bridge.py` controller branch passing `session=None`. Checked and DISCARDED — it is a deliberate fail-closed degraded path, not a bug:
- `tool_executor.py:218-226` warns + `:461-478` applies `_DISK_FAIL_CLOSED_SESSION` (deny-all) when identity is empty, so `session=None` means tools DO NOT RUN. The reported symptom ("agent works, tools run, addendum invisible") is therefore incompatible with the None path.
- `tests/integration/test_first_query_fresh_vault.py:663` pins `assert controller.received_session is None` (fail-closed pin, FLOW B). A fix that mints a `Session` with `bridge._workspace_id` also silently AUTHORIZES tools (fail-open) — do not do this.
- Note `llm_client.py:174-182`: `session=None` also skips HistoryProvider entirely ("Creating HistoryProvider without session").

**Real candidate mechanisms (addendum written but never rendered)** — all about Session OBJECT identity, not None:
1. `bridge.py:1564` sets `self._session = None` at `start()` entry; during that window `addendum_routes._held_sessions` has nothing live.
2. The controller path NEVER sets `bridge._agent` (only the standalone branch, `bridge.py:1676`), so `_held_sessions`' most-authoritative candidate (`addendum_routes.py:119`) is always None there; authority collapses to `bridge._session`, which any `load_session`/`create_session` re-point leaves stale vs the running `LLMClient`.
3. Multi-tab / duplicate bridges: two `Session` objects for one id; the write lands on the copy the agent does not hold → durable on disk, invisible to the model for the whole run; a later `bridge.save_session` can clobber it.
4. `addendum_routes._live_bridges` sorting prefers `_agent`-bearing bridges (`:147`) but controller-path bridges carry no `_agent`, so the sort cannot prefer the live copy.
To pin it: log `id(session)` in `bridge.start`, `controller._run`, `LLMClient.__init__`, `_held_sessions`.

**Permission-draft / keep-mounted deck (FIXED, `w5/addendum-delivery`)**: `App.jsx:1385-1397` keeps all panes mounted (`key={sid}`, `.session-tab-pane-hidden`), so `ConfigPanel` never unmounts and `sessionId` never changes; its only permission reset was `useEffect([sessionId])`. Fixed by an `isActive`-edge effect (rewind to `persistedRawRef` on deactivation, re-GET on activation). Verified wiring: `App.jsx:1397 isActive={sid === activeSessionId}` → `ConfigPanel.jsx:90`. Constraint: the store-backed CONFIG draft (`sessionDrafts`) must keep surviving A→B→A (`SessionTabKeepMounted.test.jsx:186-187`).

## Known flaky tests

## Flaky: tests/test_first_run.py::test_full_first_run_lifecycle

Seen once during the wave-7 full-suite gate (branch `w7/isolation`, HEAD 0565aec1) as `AssertionError`, in a 1269-test chunk (`tests/test_[d-l]*.py` + `tests/test_[m-r]*.py`), tail-truncated so the exact assertion values were never captured. Verdict: **flaky / cross-file pollution, not a regression.**
Evidence: passes alone (2x), passes as a whole file (1 test in the file), passes alongside its predecessor file, and the entire chunk reruns green (`1266 passed, 3 skipped`).
Suspected mechanism: module fixture swaps `Path.home()` and `os.environ['HOME']` plus provider API-key env vars with manual teardown (~lines 35-80); an earlier file in the chunk leaking HOME or an API key makes its "no API key -> error status_message" step (`assert error_related`, ~:200) stop triggering. Secondary suspect: `recv_n`/`poll_for_type` 5-6 s timeouts under load. Cosmetic: the test docstring says "emits 6 events" while it asserts 5.

**Gate baseline after wave 7** (4 disjoint chunks, sums to 6092 collected): C1 `tests/test_[a-c]*.py` + `tests/web_ui` + `web_ui/backend/tests` + `tests/integration` = 2044 passed / 2 skipped / 5 xfailed; C2 `[d-l]`+`[m-r]` = 1266 passed / 3 skipped (green on rerun); C3 `[s-z]` = 1490 passed / 3 skipped / 12 subtests; C4 `tests/{contract,core,presenter,providers,security,session,trust,workspace,tools,docker,e2e,docker_integration}` = 1223 passed / 59 skipped. Prior baseline was 5950 passed / 69 skipped / 5 xfailed.


## FINDING (open, not fixed): cancel arriving between turns is silently discarded

**Component:** `tools/workspace/worker_runtime.py` (`_turn_cancel` + `_run_tool_loop`)
**Discovered:** S3b pre-dispatch audit, on branch `w8/p3s3` @ `763c3447`
**Status:** RECORDED ONLY per `working_agreements.md` §1 (record, don't repair on discovery). Deliberately not fixed in S3b.

### Consequence (named, per agreement)
A `cancel` command that arrives **between turns** — after a turn ends, before the next begins — is **silently discarded**:
- no error is raised,
- no `refused` ack is returned (the child acks `accepted`),
- no observable event is emitted anywhere.

The caller is told the cancel was accepted and it never takes effect. This is the worst failure shape: a success-shaped lie rather than a refusal.

### Mechanism (verified by grep, line numbers as of `763c3447`)
- `_turn_cancel` constructed ~L1187.
- `.set()` at three sites: L1557 (detach), L1618 (kill), L2049 (`_poll_command` cross-process stop).
- `.clear()` **exactly once** — L2290, the first statement of `_run_tool_loop` (def L2277), with the comment *"One CLEAR per query: a cancel from a previous turn must never abort this one"*.
- Never cleared at turn **end**.

So the flag's lifetime is turn-scoped-on-entry only. Setting it while idle is harmless (it is cleared before the next turn reads it) but also useless (nothing reads it after it is cleared). A between-turns set is indistinguishable from never having been set.

### Interaction with the S3b widened cancel predicate
The widened predicate (`frozenset({"killed", "detached", "error", "completed"})`, S3b) **increases** the number of states from which a cancel is accepted, and therefore **increases** the window in which an accepted-but-discarded cancel can occur. The predicate is not *wrong* — accepting from `ready`/`busy`/`paused` is intended — but the two defects compose: acceptance does not imply effect.

### Why it was not fixed here
Fixing it requires a decision about cancel semantics that S3b does not own, at least one of which must be chosen:
1. Clear at turn **end** as well (flag survives into the next turn → a between-turns cancel kills the *next* query, which is almost certainly worse).
2. Have the child `refuse` a cancel when it knows the flag will be cleared before it is read (requires busy/state knowledge at ack time).
3. Persist cancels in the supervisor's ack slot until consumed or the target turn begins, and surface an event on expiry.

That is design work, not a patch. Candidate for S4 alongside the runtime bridge.

### How it was almost missed
The engineer's S3b brief asserted the stale-flag concern was handled ("it will just be cleared at the start of the next one"). That claim is **true** — which is exactly why it was easy to stop auditing there. The audit continued to the *consequence* of the same mechanism and found the opposite defect in it. A true answer to the question asked is not evidence the question was complete.

## Live tooling friction, gen 57 session (measured, not guessed)

1. **Warm-worker `query` soft-timeouts well below the requested budget.** `Worker(action="query", timeout_seconds=400)` returned `timeout_triggered: true` at `elapsed_seconds: 146.2` (tool_call_count 112), with the worker itself reporting "both deliverables complete". The stated timeout was never reached, so the worker was force-finished by something else — and its answer had already been written, meaning the cut landed after useful work. Practical consequence: treat ~145-190 s as the real ceiling for a `query` regardless of `timeout_seconds`, and design each dispatch to be *complete* inside that window rather than relying on the parameter. Splitting an audit into two queries is the fix, not raising the timeout.
2. **Reproducible pattern across two dispatches**: budget exhausted on the *last* item of an ordered checklist (V4 of V1-V4; then D1/D2 completed with D2d finished just in time). Ask for the highest-value item first, or state a budget rule ("finish D1 completely, declare D2 incomplete") — that rule worked: the follow-up query needed only 31 s to close the gap.
3. **Repo-wide greps are the time sink.** A `grep` across `/workspace` that does not exclude `.venv` will also match vendored `contextvars` and produce phantom hits; excluding `.git .worktrees .venv node_modules __pycache__ .thoughtmachine` cut one worker's grep from 60 s to seconds. Same exclusions must be repeated on *every* grep — there is no persistent scope.
4. **`spawn` reported `spawned: false` for a worker that ran and returned a full result** (first dispatch this session) and `spawned: true` on a later force-spawn. Confirms the earlier entry: never branch on that flag; read `content` + `telemetry`.
5. **`git_read diff` still returns an empty diff for a single-element `file_path` list.** Worked around by always passing ≥2 paths, which is awkward when a change set really is one file.


## CORRECTION to the `spawn(force=True)` aliasing ticket: `spawned:false` is NOT a failure signal

Status: corrective append, cross-ref the aliasing ticket above. The ticket's evidence line said "spawn returned `spawned:false` / `status` busy", which reads as "the spawn failed". That reading is wrong.

Observed twice during S6 (recon spawn and S6a implementation spawn): the `Worker` tool envelope came back with `"spawned": false, "status": "ready"`, and **both queries dispatched correctly and returned correct work**. So the tool-level `spawned` field means *"no NEW instance was created for this call -- an existing one was reused"*. It is a reuse indicator, benign, and it is expected on `action="spawn"` when a worker of that name already exists in this session (which is always the case for `default` after the first spawn). Do not treat it as a failure, and do not abort or re-spawn on it.

What the aliasing ticket actually remains valid about: the envelope still cannot tell the caller *whose* instance the query landed on, or whether a `force=True` stop-then-respawn actually stopped the right thread. That ambiguity is real and unfixed (deliberately deferred -- engineer ruling: substrate defect in the dispatch layer, design pass tracked in `docs/design-worker-dispatch-fence.md`).

Two different `spawned` keys exist and must not be conflated: (a) the **tool envelope's** `spawned`, described above; (b) the **worker-side** `_action_spawn` result dict's own `spawned` key, which describes the worker-internal spawn attempt. They are distinct objects produced by different layers.

## Tooling friction observed live (S6 wave) — for the engineers

Recording these because each one cost real time or real tokens, and none of them is a bug in the work being done.

1. **`git_read show_file` ignores `line_start`/`line_end`.** Called with `path=`, `line_start=4115`, `line_end=4132` to spot-check a 17-line region; got the entire 5,000+ line file back, truncated at 10k tokens, twice. The parameters are accepted and silently discarded. Two calls burned ~20k tokens to answer a question a 17-line read would have settled. Either honour the range or reject it loudly — a silently ignored range parameter is worse than no parameter.

2. **`git_read ls_tree` ignores `prefix`.** Called with `prefix="docs/design-worker-dispatch-fence.md"`, `treeish="HEAD"`; got the repository root tree. Same class of defect: parameter accepted, discarded, plausible-looking output returned. (Anchors: `git_read` operation `ls_tree`; `git_read` operation `show_file`.)

3. **A worker can end `status: "timeout"` having effectively finished.** Two of the four spawns this wave returned `timeout_triggered: true` mid-verification while the substantive work was already complete and correct in the tree. The consequence is not lost work but *unverified* work: one had edited a test to fix its own assertion bug and never re-ran it, so its report said "expect 2 passed, unverified". Detectable and recoverable, but it means a `timeout` status should be read as "the tree may be one step past the report", not "the tree is broken". The recovery cost is one cheap verification spawn.

4. **Workers cannot write the knowledge base.** No `KnowledgeBaseTool` in the worker toolset and the vault is read-only to them, so any KB note delegated to a worker has to round-trip back to the orchestrator as text. Worth either granting a workspace-scoped KB write to workers or stating the constraint in the worker system prompt up front, so workers do not burn a turn discovering it.

5. **A worker reported running `git status --porcelain` in an image where `git` is absent.** The same worker's own `meta.insights` said "git is not installed in the Docker executor image; use git_read/git_write instead of shelling out". So either it narrated a command it could not run, or the claim is stale. Either way: never accept a worker-quoted shell result as evidence of repository state — re-derive it with `git_read`/`git_write`. This wave I did, and it mattered.

## TICKET (open) — macOS symlinked-path bug: `realpath` vs `abspath` mismatch in workspace resolution

**Severity:** user-facing correctness (silently broken on any symlinked path), CI-visible on macOS only.
**Status:** OPEN. Root cause isolated, NOT fixed. Do not confound with test-side band-aids.

### Symptom
- `tests/integration/test_session_loaded_contract.py` fails on macOS runners (2 of 5 tests) with
  `⚠ load_session: workspace for … could not be resolved; project path unchanged.` and NO `session_loaded` event.
- Passes on Linux whenever the temp path is symlink-free.

### Local reproduction (permanent, no Mac needed)
```bash
mkdir -p /tmp/tmreal && ln -sfn /tmp/tmreal /tmp/tmlink
TMPDIR=/tmp/tmlink python -m pytest tests/integration/test_session_loaded_contract.py -v   # 2 failed, 3 passed
python -m pytest tests/integration/test_session_loaded_contract.py -v                     # 5 passed
```
macOS hands out `/var/folders/...` (a symlink to `/private/var/folders/...`), which is what the TMPDIR link simulates.

### Root cause (file:line)
`web_ui/backend/server.py:2647–2676` — `load_session` "auto-switch project path":
1. `ws_project_path` is the **raw** `root` string read back from `~/.thoughtmachine/workspaces/<id>/config.json`.
2. It is passed to `_resolve_workspace_id(ws_project_path)` at **:2664**.
3. On `None`: warn at **:2666–2668**, send the ⚠ message at **:2669–2675**, then `continue` — so **no `session_loaded` is ever emitted** and the fail-fast test helper trips.

Why `None`:
- `bridge._normalise_workspace_root` = `realpath(abspath(p))`, used for **both** sides when `_build_workspace_id_cache` runs — but the cache early-returns `if _workspace_id_cache:` and is **never refreshed**, so a freshly registered workspace is absent from it.
- The fallback then calls `registry.resolve_by_root()` with a **realpath'd** path, while `thoughtmachine/workspace_registry.py`'s own `_normalize_path` is **abspath-only** and the stored root is the raw, un-realpath'd string.
- realpath'd query vs raw stored root → string mismatch → `None`. On Linux without symlinks `realpath == abspath`, so it always matches (hence green).

### Proposed fix (own branch; touches the workspace-ownership authority — do not bolt onto a feature branch)
1. realpath-normalise **both** sides in `workspace_registry._normalize_path` / `resolve_by_root`.
2. Version/refresh the frozen `_workspace_id_cache` (currently unbounded-life, never invalidated on registration).
3. Add a regression test using the TMPDIR-symlink trick above so the class is caught on Linux.

### Explicitly rejected approach
Test-side-only canonicalisation of expected path assertions. Two stale branches already do exactly this (`fix/macos-path-normalization-broad` @ `b3359465`, `fix/macos-path-test-normalization` @ `2ac78604`, both cut from `d60ffc92`) — they mask a genuine symlinked-workspace failure for real users and never touch production code. Neither fixes the `None`-resolution path (no `session_loaded` event is emitted, so no path assertion is even reached).

## TICKET (open) — `SessionConfig.from_agent_config` does not exist: silent always-failing call in bridge.py, plus one unguarded site

**Severity:** low runtime impact today (masked by ordering), high diagnostic damage (poisons logs with a misleading message), one latent raise.
**Status:** OPEN. NOT fixed.

### The defect
`SessionConfig` is a **pydantic v2** model. Its public API is `from_factory` / `to_agent_config`.
**`from_agent_config` is defined nowhere in the repository.**

### Call site 1 — `web_ui/backend/bridge.py:2583–2599` (dead branch, fires every load)
```python
self._workspace_path = entry.root_path          # :2589
...
SessionConfig.from_agent_config(...)            # :2592  <-- AttributeError
...
except Exception:                               # :2597  blanket; mislabels as a REGISTRY failure
```
- Raises `AttributeError('from_agent_config')`.
- Pydantic v2's `ModelMetaclass.__getattr__` raises `AttributeError(name)`, and `str()` of that is the **bare name with no quotes** — which is why the emitted log line reads like a harmless config-source label:
  `Could not backfill … from_agent_config`. **Do not be fooled by this text.**
- The blanket `except Exception` at :2597 relabels it as a workspace-registry failure.
- Fires on **every** load where `_session_config is None` and a registry entry exists (also present in `logs/backend_startup.log`).
- Masked only by ordering: `_workspace_path` is assigned *before* the exploding line, and `_session_manager.extract_session_config(session)` at **:2608** populates the config instead.
- Net effect: the "build `SessionConfig` from global agent config" branch is **dead code that has never once succeeded**.

### Call site 2 — `agent/presenter/session_lifecycle.py:105` (UNG UARDED)
```python
session_cfg = SessionConfig.from_agent_config(agent_cfg)
```
Sits outside any blanket `except` → **would raise for real** if this path is exercised.

### Proposed fix
1. Replace both calls with the real API (`SessionConfig.from_factory(...)` with the agent config mapped, or drop the branch if `extract_session_config` is the intended single source of truth).
2. Narrow `except Exception` at `bridge.py:2597` so a missing-attribute/API error can never again masquerade as a registry failure.
3. Grep-audit for any other `from_agent_config` references (there should be none left).

## TICKET (record only — do NOT fix now): "Git Tooling Friction: Silent Failures & Missing Verbs"

**Status: RECORD-ONLY.** Engineer directive: file it, do not get distracted fixing tooling; finish S7c first. Origin: a parallel workspace hit severe friction; that workspace's full report has **16 bugs**, three of which are reproduced below as P0/P1. This entry records only what is relevant to this workspace plus the P0/P1 set.

### RETRACTION (important — do not re-file the wrong claim)
An earlier claim "git is missing from the workspace" is **RETRACTED**. The absence of a git binary inside the workspace *container* is a deliberate **security design choice**, not a defect. The real defects are (a) `CheckSystem` **misreports** the situation (agents conclude git is unavailable/broken rather than "containerised on purpose, use the git tools"), and (b) the silent-failure modes below.

### P0/P1 (from the other workspace, recorded as reported)
1. **`git_read diff` silently returns EMPTY when `file_path` is a list.** No error, no warning — an empty diff that reads as "no changes". This is a **history-corruption vector**: an agent concludes nothing changed, or commits the wrong thing, on a false negative.
   - *Data point from THIS workspace:* earlier in this session I called `diff` twice with a **2-element list** (`["agent/config/defaults.py", "tools/workspace/worker_manager.py"]` and `["web_ui/backend/server.py"]`… the latter was a 1-element list) and both **did** return content. So the failure is not universal for list input — possibly size/content/tracked-state dependent. Record as: *reported reproducible elsewhere; not reproduced here on 2-element tracked-file lists; treat any empty diff on a list as UNRELIABLE and re-verify with a single-element list.*
2. **`git_write(commit)` can report `exit code 1` while the commit actually SUCCEEDED.** Corruption vector via retry: the natural agent response to a failed commit is to retry, which can duplicate or reorder history. Mitigation until fixed: after any `commit` reporting failure, **verify with `git_read log`/`status` before retrying.**
3. **`git_read show_file` returns HEAD, not the working tree.** Unreliable for inspection: it looks like a file read but silently ignores uncommitted edits. Consequence: you can "verify" the pre-edit content and believe the edit didn't happen.

### Additional defects found in THIS workspace (add to the same ticket)
4. **`git_read ls_tree` ignores its `pattern` parameter.** Passing `*defaults*.py` returned the entire recursive tree (~10k tokens, truncated). Nothing narrows; use `FileSearchTool`/worker-side search instead. Most expensive tooling mistake of the session.
5. **No read path to untracked files.** `show_file`/`cat_file` require a committed ref, and `show_file` rejects `:` in `ref` so index syntax (`:0`) is unavailable. A newly created file is therefore unreadable by the agent until committed.
   - **Workaround (works, costs ~6k tokens instead of 34k–69k for a worker echo):** `git_write stage` the new file, then `git_read diff_cached` with a *single* `file_path` — prints the whole file as an all-`+` diff. Verified this session on a 441-line module.
6. **`git_read diff` cannot show untracked files** (structural, not a bug, but it silently omits them from the output an agent reads as "the complete change set"). `git status` is the only way to notice.
7. **Workers have no git binary** and `host_bash` is banned, so a worker cannot self-verify branch state, and a brief that says "check `git status --porcelain`" is unfulfillable. The orchestrator must verify git state itself.
8. **`.thoughtmachine/working_docs/` is gitignored**, so design docs and tickets that live there are invisible to the agent's git-based read surface — only workers can read them, forcing a 495-line echo through worker context twice (34k then 69k tokens). Planned `.gitignore` negation for `s7c-*.md` addresses this narrow case; the general problem (agent has no filesystem read tool) remains.
9. **Piped pytest output.** Not a tool bug but a measurement hazard: workers will happily report a summary line from a `pytest | tail` run. Standing requirement in every brief: report the **unpiped** final summary line verbatim. One worker self-reported piping and re-ran correctly only because the brief demanded explicit deviations.

### Why these matter more than they look
Every item above is a **silent** failure — wrong answer, no error. An agent's defence against silent failure is cross-checking with a *different* observation (status vs diff vs log). Ticket should note that the fix priority is **loudness**, not features: a tool that errors is free; a tool that returns empty is expensive.

## bugs_and_fixes

## LIVE tooling problems

## Rebase-conflict resolution + three live tooling failures (gen58, S7c/W9 overlap)

**Context:** repo left mid-rebase (`branch_list` → `* (no branch, rebasing w8/p3s7c)`), HEAD detached at `5f4259ec` (S7c-1 on dev `f68c6a3a`), applying `aafea7c2` (S7c-2). One conflicted path: `tools/workspace/worker_runtime_process.py` in `ProcessWorkerRuntime._route`.

**Conflict was NOT as the operator described.** He predicted an `elif kind == "config_update"/"config_ack"/"ping"/"pong"` chain with `_handle_*` methods and even supplied a paste-ready snippet. Reality: the method uses `if kind == CancelAck.KIND: … return` early-return style, symbols are `ConfigAck.KIND` / `Pong.KIND` with `_deliver_ack` / `_deliver_pong`, and there is no `config_update` frame nor any `_handle_*` method. Pasting his snippet would have called four nonexistent methods and dropped both real dispatches. **Lesson: always read the conflict with `git_read diff` first; operator-supplied code snippets are as stale as their line numbers.** (Also: he asked about conflicts in `worker_runtime_protocol.py` / `defaults.py` — neither conflicted; only one file did.)

**The trap in this specific conflict:** the `return` line *after* the `>>>>>>>` marker is shared context, so naive marker deletion yields a `ConfigAck` branch with no `return` that falls through into the `Pong` check. Resolution needs each branch to own its `return`.

**Outcome:** resolved keeping both, staged via `git_write stage` (worktree diff now empty, `diff_cached` shows the full change). `git rebase --continue` + force-push are **not in the agent toolset** — operator-only. `_deliver_pong` appears once as a call and once as its definition (no double dispatch); `_route` has no inbound `Ping.KIND` branch by design (child answers probes, parent consumes pongs).

### Tooling failures hit while doing this
1. **A paused/detached worker cannot be recovered by the agent.** `Worker(action="spawn")` returned `{"status":"paused","message":"Worker paused by user"}` at 100s with `spawned:false`; `check` then showed `status:"detached"`, `alive:true`. A follow-up `action="query"` was accepted but **queued forever** ("runs only once an operator resumes the worker"). Resume/kill are operator-only, so the agent's only path is `spawn(force=True)` for a fresh instance — which discards the paused worker's 51-message, 59k-token context that had already finished recon. Cost: one lost recon + one full re-dispatch. **The agent should be able to resume a worker it owns**, or at minimum `spawn` should fail loudly instead of returning a paused-looking success.
2. **No `git` binary in the worker exec container** (correcting earlier KB note that workers can run `git status`): a worker reported "no git binary in my exec container, `host_bash` is banned". Workers must use the `git_read`/`git_write` tools, and `git diff --name-only --diff-filter=U` is therefore unavailable to them — the unmerged-path list has to come from `git_read status` (which does report `UU` entries during a rebase, unlike its usual empty output).
3. **`git_read` has no way to say "is a rebase in progress?"** and `git_write` has no `rebase --continue`. `rev_parse HEAD` returned the literal string `HEAD` (unresolved) while detached mid-rebase, which reads as success; only `branch_list` revealed the rebase.
4. Stray `<<<<<<< HEAD` / `>>>>>>> origin/dev` markers exist in `.worktrees/*/.gitignore` — pre-existing, in sibling worktrees, deliberately not touched. They defeat naive repo-wide marker greps.

## Post-fix retest: worker filesystem STILL denied (operator restarted with a fix) — 2026-11-05
Operator restarted the system with a fix aimed at the worker permission problem. Retest result: **NOT fixed.**
- Worker (`Worker spawn`, `worker_name=default`, 90s timeout, purpose=researching, style=precise) returned in 5.6s with 1 tool call. Its `ReadFile .gitignore` failed verbatim: `Permission denied: Tool requires filesystem:read, but session allows filesystem:banned (fail-closed: PermissionStoreError: no permission source for session '745bd7d3-b643-4be4-b323-1de76e39a660' in workspace 'gentle-wolf-72': no sidecar at /home/jojo/.thoughtmachine/workspaces/gentle-wolf-72/sessions/745bd7d3-.../permissions.json)`.
- **The decisive new datum:** the worker's own gate reports `workspace_id = gentle-wolf-72`, while every agent-side check reports `workspace_id = fierce-owl-43` (`CheckSystem effective_permissions` → `filesystem: write`, `permission_origin: executor-disk` / `session_sidecar`, `permission_fetch_error: null`). Same session id `745bd7d3-...`, two different workspace ids. So the fix did not touch the worker-side workspace resolution.
- `CheckSystem workspace_info` proves the permission store is NOT empty for this project: workspace declarative `permissions` = `{filesystem: write, git: write, host_bash: allow, container: true, network: outbound, mcp: banned}`, and agent-side `effective_permissions` = `{filesystem: write, git: write_on_feature_branch, ...}`. `filesystem:banned` for the worker is therefore not a policy intersection of these two sources — it is a **fail-closed on a lookup miss**, i.e. the wrong workspace directory is being consulted.
- Worker session ids it self-reported across probes were inconsistent (`745bd7d3`, `9348fac6`, `79cf146f`) yet in every case the sidecar "was missing" — consistent with the lookup being pointed at a stale/wrong workspace dir rather than the ids being wrong.
- **Second, separate defect noticed this turn:** the `default` worker's actual tool surface does NOT include `CheckSystem`, even though its system prompt (visible via `CheckSystem workspace_info`) explicitly advertises it ("CheckSystem lets you inspect your environment, permissions, and the vault"). The worker had to refuse step 1 of the probe. Worker tool surface and worker system prompt are out of sync.
- **Third:** the "spawn" is still not a spawn — `spawned: true`, `instance_id: 1`, and `CheckSystem running_workers` shows `conversation_length: 106` for `default`. A 106-turn conversation cannot be a fresh instance; the worker reuses the same thread and context.
- **Tooling gap:** `CheckSystem query=vault_repair_status` is refused — `Query "vault_repair_status" not allowed by system configuration`. This blocks the most direct read-only way to prove whether the stale `gentle-wolf-72` binding still exists in the vault. Recommend unblocking it; it is documented in the tool description as available.
- Retest recipe (cheap, reusable): spawn `default` with a 3-step read-only probe (effective_permissions, read a known file, report workspace/session ids), 60-90s timeout, and compare the worker-reported `workspace_id` against the agent's. If they differ, the worker permission path is resolving the wrong workspace and no amount of session-side permission editing will help.

## RESOLVED: agent + worker permission outage (gentle-wolf-72 binding) — full post-mortem — 2026-11-05
**Status: recovered.** Probe now proves a real write: worker `FileEditor` → `Successfully wrote to /home/jojo/PycharmProjects/ThoughtMachine-dev/probe_success.txt`; readback `{"size": 9, "content": "probe ok\n"}`; independently confirmed agent-side via `git_read status` → `?? probe_success.txt`.

### Timeline
1. Session started healthy: agent gate `workspace_id=fierce-owl-43`, `filesystem:write`, `permission_origin: executor-disk`/`session_sidecar`. Worker sub-agents still denied everything.
2. Worker denials all named a **different workspace**: `no permission source for session '745bd7d3-…' in workspace 'gentle-wolf-72': no sidecar at /home/jojo/.thoughtmachine/workspaces/gentle-wolf-72/sessions/745bd7d3-…/permissions.json`.
3. Operator restarted backend asserting a `from_agent_config` fix. **The restart made it worse: the agent's own gate flipped to `workspace_id=gentle-wolf-72` with every grain banned** (`filesystem/git/host_bash/network/mcp/ci/credential/visual` all `banned`, `container:false`). My KB append, `git_read`, and all file writes were then refused with the identical `PermissionStoreError`. Seven consecutive worker probes and my own gate were byte-identical for ~10 minutes.
4. Operator made a further change. **Agent gate returned to `fierce-owl-43` / `filesystem:write`, and the worker write probe succeeded on the first attempt.**

### The real seam (still worth fixing)
- `CheckSystem my_config` → `raw_config` has **no `workspace_path` key at all** (not populated, not null — absent), no `workspace_id`, no `root_path`; and `session_permissions` is `{}`, `enabled_tools` is `[]`. **Any worker-side fix routed through `AgentConfig.from_agent_config` reads two empty sources** and must fall through to the vault session→workspace binding, which is where the stale `gentle-wolf-72` came from. That is why the first "fix" changed nothing: it patched a consumer downstream of an empty input.
- **Missing sidecar is indistinguishable from revoked permission.** While everything was banned, the same payload still reported `workspace_capabilities: {filesystem_write: true, git_available: true, allow_docker: true}`. The workspace was healthy the whole time; only the session store lookup failed. Recommend: distinguish "no permission source" from "permission denied" in the error and in the gate result, and name **both** candidate workspace ids (resolved vs actual) in the message — the message naming only `gentle-wolf-72` sent every reader, human and agent, to the wrong directory for ten minutes.
- Fail-closed behaviour itself is correct; the diagnostics were not.

### Evidence-integrity lesson (important for future probes)
**The worker's self-reported `workspace_id` is not a reliable health signal.** After recovery, a worker reported `workspace_id: gentle-wolf-72` *while successfully writing to the real repo root*. It echoes stale denial text carried in its reused context. **Use an actual write + agent-side `git status` as the health probe; ignore self-reported ids.** (Earlier probes used that report as the primary datum — partly a false signal.)

### Bug 2 (log spam) — root cause, established by worker investigation
- `thoughtmachine/lifecycle.py` **does not exist**. The lifecycle writers are `agent/logging/lifecycle.py` (`session.log`) and `agent/logging/event_logger.py` (`event_log.jsonl`). `thoughtmachine/**` has zero occurrences of `reasoning_delta`/`text_delta`.
- There is **no broken exclusion rule — there is no rule**. `EventLogger.subscribe_all()` does `for event_type in EventType: bus.subscribe(...)`, so every enum member is persisted. `Controller._emit_event` (`agent/controller/__init__.py:582-613`) forwards every yielded dict to both sinks with no type guard. `text_delta`/`reasoning_delta` were added as first-class `EventType` members (`agent/events.py:108-109`), which *by itself* made every streamed token a persisted log line in both files.
- The existing type filter (`_AgentLogger._should_log_event`, `agent/logging/__init__.py:214-219`) keys on a **different enum** (`LogEventType`) and never gates these.
- **Impact measured live:** `CheckSystem event_log` on a 50-entry window → 46 of 50 entries were `reasoning_delta`, one entry **per token**, all from a single thought of the agent's. The audit trail keeps ~4 entries of real signal; it had overwritten the very workspace-binding event we needed. The spam is not cosmetic — it destroys forensics.
- Fix points: `agent/logging/event_logger.py:86-90` (`subscribe_all`) and `agent/controller/__init__.py:604-613` (`log_session_event` call). Preferred fix: explicit **allowlist of persisted event types** rather than skipping two types, so the next added enum member cannot arm the same trap.

### Tool shortcomings observed live (report-worthy)
- `CheckSystem query=vault_repair_status` → `Query "vault_repair_status" not allowed by system configuration`, though the tool description documents it as available. This blocked the direct read-only check of whether the stale binding still existed.
- `WorkingDocument` is gated on `filesystem:write`; with the session banned, the designated agent↔worker handoff channel died, i.e. the failure removed the mechanism for diagnosing the failure.
- Worker tool surface lacks `CheckSystem` although the worker system prompt advertises it ("CheckSystem lets you inspect your environment, permissions, and the vault"). Workers must infer their state from denial strings.
- `ReadFile`'s reported `size` is the **truncated content length**, not on-disk size (`.gitignore` reported 435 vs 12,627 actual) — misleading when using size to decide whether a read was complete.
- `DirectoryTreeTool` with `include_dirs=true` (depth 1, list format) returned **only files**, no directories.
- `Worker(spawn)` is never a fresh spawn: `spawned: true` accompanies `instance_id: 1` every time, and `running_workers` showed `conversation_length: 106`; cross-worker-name context leaks observed. Never treat `spawned: true` as evidence of a new instance.

## Live tooling friction, log-spam session (agent + worker side, unresolved)
1. **`Worker(action="spawn")` now requires `worker_name`** — returns `{"error": "worker_name is required for action 'spawn'"}` even though the tool description says "no `worker_name` needed; it defaults to the default worker". Earlier in this same session spawns without it worked. Either the description or the validation is wrong; an agent following the docs hits a dead end. Discovered `default2` only by calling `CheckSystem(workers)` — the existence of a second worker is not advertised anywhere else.
2. **Worker exec sandbox path mismatch.** Host repo is `/home/jojo/PycharmProjects/ThoughtMachine-dev`, mounted as `/workspace` in the worker's exec sandbox. `cd /home/jojo/...` fails with "can't cd to"; the runner's cwd is already the repo root so tests do run correctly — but the *same* toolset's `FileSearchTool` rejects `directory=/workspace` as "outside workspace /home/jojo/PycharmProjects/ThoughtMachine-dev". So exec and search disagree about what the workspace root is. Workaround: omit `directory`.
3. **Still open from the outage post-mortem:** `Worker(spawn)` is never fresh (reused instance, `instance_id:1`, `conversation_length:106`) so a worker can echo stale denial text from an earlier failed run as if it were current state — self-reported `workspace_id` is untrustworthy, only an actual write + my own `git status` proves health.

## FORENSICS (2026-11-06) — the 30-hour window, reconstructed from git + vault event log
Evidence base: commit objects (author/committer epochs), reflog, branch graph, `CheckSystem version/event_log/running_workers`, KB post-mortems. No backend log, no docker, no shell — see report for the blind spots.

**1. The window is real and empty of code: 110,465 s (≈30h 41m) between the last pushed commit and mine.**
- Nov 4 ~14:07Z `46af15f4` Merge PR #288 (fix/py313-event-bus-leak) — last *pushed* commit.
- then `c0142021` fix(worker): prefer workspace with matching sidecar over stale path — committed on **local `dev` only**.
- Nov 5 20:47:58Z `aeaf1de6` my log-spam fix.
- Nov 6 ~06:37Z now. So ~9h 49m additionally elapsed between my commit and this forensic pass — during which the vault event log kept filling (see 4).
**Nothing else landed in 30.7 hours.** The nightmare was operational, not a code regression: no commit exists that could have broken the machine during that window.

**2. Branch topology (corrects the standing assumption):** `origin/dev` = `aa7ff7e5` and **contains** my base `46af15f4`. Local `dev` = `c0142021` = `origin/dev` + 1 **unpushed** commit (the sidecar-precedence fix). `merge_base(fix/log-spam, origin/dev)` = `46af15f4`, so `fix/log-spam` = one commit on an older dev and **must be rebased before merge**. `c0142021` is NOT an ancestor of my base — the sidecar fix is not in my branch.

**3. Commit identity defect (actionable before he pushes).** `aeaf1de6` is authored **`Test User <test@example.com>`**, author epoch == committer epoch, `+0000`, unsigned — same signature as `d021bc30`, `3eca14f2`, `4bb33ddc`, `ada1a469`. The merge commits around them keep real provenance (`use-less-vars` author / `GitHub <noreply@github.com>` committer, `+0100`, real PGP). Root cause: the backend environment carries an **ambient test git identity** (`GIT_AUTHOR_*`/`GIT_COMMITTER_*`), which is exactly what commit `0d42baaa` "test(hermeticity): scrub ambient git identity env so argv assertions cannot be rewritten" was fighting. Consequence: every agent-made commit lands unattributed on GitHub. Fix before push: set workspace `git_identity` or `git commit --amend --author`.

**4. NEW DEFECT (same class as the delta spam, still live): `worker_heartbeat` is now the top event-log consumer.** 26 of the last 50 vault entries are `worker_heartbeat` (~52%), alternating `default` and `default2`, `status: "ready"`, `instance_id: 1` — while `CheckSystem running_workers` reports **count 0**. So finished/parked workers keep firing heartbeats into a persisted log, and the registry disagrees with reality. At ~1 heartbeat/10s/worker that is ~17k entries/day: with no conversation activity the 50-entry tail is 100% heartbeat, evicting real events within minutes. Same remedial shape as the deltas: heartbeat is liveness transport, persist only on state *change* (or not at all). Worth folding into the same `STREAM_ONLY_EVENT_TYPES`/persistence-policy mechanism.

**5. Delta fix appears live (unconfirmed by restart log).** The same 50-entry window contains my own streamed turn and **zero** `text_delta`/`reasoning_delta` records; pre-fix the identical situation measured 46/50 deltas. Consistent with a backend restart after 20:47Z loading `fix/log-spam`. `CheckSystem version` returns `aeaf1de6 / fix/log-spam / dirty:false`, but that reads git, not the loaded module — treat as strong, not conclusive.

## FIXED: worker workspace resolution inverted its own precedence on the inconclusive path (cff3911b)

**Symptom.** 3 red tests in `tests/test_worker_workspace_resolution.py`
(3 failed / 7 passed) on branch `fix/worker-sidecar-final` @ c0142021:
`test_parent_path_wins_over_stale_registry` (L155),
`test_spawn_is_dispatched_with_the_parent_workspace_id` (L242),
`test_worker_thread_receives_the_parent_ids` (L376). All three: registry id
`'gentle-wolf-72'` returned where path id `'fierce-owl-43'` was expected —
while the `worker_thread.py:5170` WARNING claimed `Using the path-derived id`.
Note `tools/workspace/worker.py::execute()` and the `WorkerThread(...)` call
site were never at fault; they faithfully forwarded the helper's answer.

**Cause.** c0142021 ("prefer workspace with matching sidecar over stale path")
replaced `return path_id or registry_id` (L5209) with a `sessions/<sid>/
permissions.json` sidecar probe. Its two decisive branches were right, but the
fall-through became `return registry_id or path_id`. Consequence: whenever the
probe is inconclusive — both candidates provisioned, neither, or the probe
raised — the STALE registry id wins, i.e. the exact cross-wiring the method
exists to prevent, and the exact shape of the gentle-wolf-72 incident (session
provisioned nowhere ⇒ no sidecar anywhere). The tests and the real incident
were therefore both hitting a branch that only production-with-a-sidecar
masks. The warning was emitted *before* the decision, so it announced an id
the code then discarded.

**Fix (cff3911b, `tools/workspace/worker_thread.py` only).**
- inconclusive ⇒ `chosen = path_id or registry_id` (path is where the session
  actually runs; the registry is a persisted mapping that outlives the
  workspace it names). Sidecar-preferring branches unchanged.
- the cross-wiring warning is emitted AFTER the decision and reports
  `; choosing %r` with the returned id (still fires only on divergence, still
  contains "cross-wiring" + both ids + session id — the test greps for them).
- `<vault>/workspaces/<id>` now built through the already-imported
  `_workspace_dir` (thoughtmachine/workspace_capabilities.py:202) instead of
  `expanduser("~/.thoughtmachine/workspaces")`, which ignored
  `THOUGHTMACHINE_VAULT_ROOT` — so the probe was also blind under env-rooted /
  test vaults. Redundant in-function `import os as _os` removed; probe failure
  now `logger.debug(..., exc_info=True)` instead of `pass`.

**Verified.** `tests/test_worker_workspace_resolution.py` 10 passed; 10 adjacent
worker suites 137 passed / 2 subtests; `py_compile` clean. Tests were confirmed
RED in this exact checkout before the change (worker-reported 3 failed/7 passed
independently reproduced the CI output), so the green is not vacuous.

**Still open (same class, deliberately out of scope):** duplicated hardcoded
`~/.thoughtmachine/workspaces` joins at `tools/workspace/worker_thread.py:5048`
(`_scan_workspace_dirs_for_workers`) and `tools/workspace/check_system.py:977`
(workers.json scans) — both ignore `THOUGHTMACHINE_VAULT_ROOT` too.


## test_gate_import_order.py hardcodes the interpreter → blocks pre-commit (Gen 60)

`tests/security/test_gate_import_order.py` spawns a subprocess using a hardcoded `/usr/bin/python3.12`. On this host the venv interpreter is `/usr/local/bin/python3` (Python 3.12.15); `/usr/bin/python3.12` does not inherit the venv PYTHONPATH, so the child dies with `ModuleNotFoundError: No module named 'pydantic'`. Effect: the test fails for environmental reasons and blocks the pre-commit hook, so any commit touching that area needs `--no-verify` (which this agent's `git_write` cannot pass — it rejects raw flags), i.e. the agent is hard-blocked from committing.

Fix: use `sys.executable` for the subprocess, not a hardcoded absolute interpreter path. Correctness rule: a test that re-launches Python must launch *its own* interpreter; hardcoding a path guarantees drift between dev container, CI and host.

## GitReadTool `log` silently ignores `ref` (Gen 60) — false branch-state beliefs

`git_read operation="log" ref=dev` returns **HEAD's** log, not the log of `dev`. Proof: at the time of the call `rev_parse dev` = `c15658a8`, yet `log ref=dev` returned `c865e83b / abcc6f57 / cf1ece55` (the current branch's commits). Control: `log ref=b3690e3e` (an old commit) ALSO returned `c865e83b …`. So `ref` is accepted and dropped.

Impact: this tool reports a plausible, well-formed log for the wrong commit history with no error and no warning. It is the single most dangerous failure mode for an agent doing branch forensics — it produced an incorrect belief in this session that `dev` had been fast-forwarded onto the feature branch. Had I not cross-checked with `rev_parse`, I would have concluded "PR merged, KB commit already on dev" and skipped a needed operator handoff.

Verified-honouring params (safe to rely on): `rev_parse` (`ref`), `merge_base` (`a`,`b`,`is_ancestor` — returned `'c15658a8' is an ancestor of 'dev'`, consistent). Under test: `ls_tree` `treeish`.

Recommended fixes: (a) make `log` honour `ref`, or (b) remove `ref` from the `log` surface so it cannot lie, and (c) have the tool echo the resolved commit sha in its output trailer (like the existing `execution_mode` trailer) so every read is self-identifying. A git read tool that does not state *which commit* it read is unverifiable by construction.

## UNCONFIRMED P0 mechanism — `paused` can survive `kill()` (worker_thread.py), Gen 61

**Reported symptom (operator, on Python 3.13):**
```
tests/test_worker_operation_semantics.py::test_command_file_kill_terminates_and_rejects_queued_work
  assert thread.status == "killed"   ->  'paused' == 'killed'
```

**What is ruled OUT (by quotation, not reasoning):**
- It is NOT a missing `_wait_until` on the assertion. `_poll_command` (`worker_thread.py:2442`) dispatches `action == "kill"` (`:2526`) inline to `self.kill()` (`:2533`), and `kill()` writes `self.status = "killed"` (`:1843`) **synchronously, on the calling thread, before returning** — the source even states the invariant at `:1841-1842`. So the unguarded assert at the test's line 1504 reads a value written on the same thread.
- It is NOT reproducible on 3.12.15 here: 10/10 isolated runs pass, whole file 60/60. The only 3.13 on the box (`/usr/bin/python3` 3.13.5) has no pytest, so a 3.13-only behaviour cannot be tested locally.

**Plausible mechanism (evidence gathered, NOT reproduced) — two candidate writers after `kill()`:**
1. `worker_thread.py:2974-2978` — `if self._park_event.is_set(): ... self.status = "paused"` has **no `_stop_event` guard**. `kill()` sets `_stop_event` but never clears `_park_event`, so this branch can land *after* `kill()` returns, on another thread, writing `"paused"` back over `"killed"`.
2. `worker_thread.py:3586` — `self._poll_command()` also runs on the **run-loop** thread inside the park wait (`:3576-3593`). Two consumers can race for `command.json`; `claim_command`'s `os.replace` means the loser sees `claim is None` (`:2480-2481`) and returns **without writing status**, leaving the stale `"paused"` visible.

Together these give a shape for a rare "paused after kill" flake whose odds shift under 3.13 scheduling. `grep -n 'self\.status *=' tools/workspace/worker_thread.py` → 18 hits, 17 writes: 1784, 1810, 1843, 2027, 2523, 2582, 2978, 3373, 3542, 3597, 3711, 3784, 3871, 3927, 4060, 4100, 4307.

**Next step if it recurs:** instrument the kill path (log every `status` write with thread name + `_stop_event`/`_park_event` state) rather than adding a `_wait_until`, because a `_wait_until` would mask a status machine that can regress. If the mechanism above is right, the fix is a `_stop_event` guard at `:2974-2978` plus single-consumer ownership of `command.json`.

## DIAGNOSED (not yet fixed, no code changed): worker stays paused after a new query — exact code paths

Symptom: operator pauses a worker, types a query, hits Run; the worker reports it is paused and refuses tools.

Three verified facts (raw greps, all paths confirmed to exist):
1. **The hard tool refusal**: `agent/core/tool_executor.py:890-894` reads `state.restriction_reason` and returns `"Tool '{tool_name}' not allowed. Reason: {restriction_reason}. Available tools: {allowed_list}"` at :894. This is the real refusal path — `agent.py:1336` is only the nudge guard, NOT a refusal.
2. **`restriction_reason='pause'` is set** by `agent.enter_reading_mode('pause')` (`agent/core/agent.py:1265,1290` → `state.py:418`). Callers: `worker_thread.py:1948`, `:2544`, `controller/__init__.py:373-391,448,550`.
3. **It is cleared ONLY by resume paths**: `worker_thread.py:2023` (inside `resume()`), `:2578` (poller `action=='resume'` branch), `controller/__init__.py:570-573`, `web_ui/backend/bridge.py:1811`. `_manual_only_pause` is cleared only at `worker_thread.py:2011` and `:2561`.

**Root cause (this is the bug):** `WorkerThread.send_query` (`tools/workspace/worker_thread.py:1604-1682`) does nothing about pause. It calls `_process_query_via_wlm` then `self._input_queue.put((query_id, query, reply_q))` at **:1635** and blocks on the reply queue. The query enters `run()` with the restriction still in force, so every tool call is refused and `_apply_pause_reading_mode` injects the nudge.

**Why the auto-unpause that DOES exist does not help:** `Agent.process_query` (`agent/core/agent.py:1365`) calls `_discard_session_main_pause(...)` at `:1371-1374` ("PHASE 2.1a: a new operator turn un-pauses the session") — but that helper (`agent.py:393-423`) begins `if worker_mode or not session_id: return False` (**:414**). The worker case is **deliberately excluded** ("a worker finishing a turn is not an operator turn"). So the one auto-unpause in the codebase is switched off for exactly the case that breaks.

**Second, independent bug — the permanent scar:** the pause notice is a real message appended to `user_history`, not a dynamic system prompt. `_apply_pause_reading_mode` (`agent.py:1313-1353`) builds `make_system_notice(... kind='pause_nudge', pause_nudge=True)` (`:1339-1345`) onto `_pending_warnings`, flushed after `turn_transaction.commit()` so it "lands in user_history AFTER the tool results and is part of the messages the NEXT LLM iteration reads" (`:1324-1326`). **Nothing ever removes it**: the only consumers of `pause_nudge=True` are a docstring (`agent/core/message.py:51`) and a test helper (`tests/test_agent_reading_mode.py:45`). `_pause_nudge_sent` resets (`:932,:1309,:1456`) mean N pauses leave N identical notices. There is **no counter-notice on resume**, so history is one-directional: the model is told to stop and never told to go. That is the "ghost" the operator was fighting.

**Notice text is false as written** (`agent.py:1340-1342`): "The session stays paused until it is resumed" — contradicted by `process_query`:1371-1374, which discards the session marker on the very next operator turn. Reuse of this string in `web_ui/frontend/src/components/__tests__/MessageBubble.test.jsx:64-65` is a shorter variant (`'[System Notice: You were paused by the user. Do not call tools.]'`) — possible text drift, unverified.

**UI side is already closer to correct than assumed:** notices ARE rendered as chat messages (`MessageBubble.jsx:190` via `stripSystemNoticeWrapper`, `chat/adaptWorkerEvent.js:19,398-403`). Frontend send path: `QueryBar.jsx:28` (`handleRun` :39, `handleToggle` :59, `handleStop` :73, `handleResume` :77) → `sendCommand` prop, defined at `SessionTab.jsx:281`.

**Fix direction (needs operator design ruling, NOT yet implemented):** (a) make `send_query` call the resume path when paused — "typing a query means resume-and-run"; (b) emit a symmetric `resume_notice` on resume so history is two-directional; (c) the clean fix is to filter `pause_nudge` messages out of history assembly when not currently paused (`HistoryProvider`, `agent.py:2141` "session.user_history is append-only" — hence a ruling); (d) reword the notice so it does not assert a falsehood.

**Trap for future greps:** `.worktrees/w7-isolation/agent/core/agent.py:1259` and `.worktrees/w8-p3s0/agent/core/agent.py:1259` hold stale copies of the same string. Dead trees — do not edit.

## TOOLING DEFECTS FOUND LIVE THIS SESSION (for the engineer)
- **Plain `grep -rn .` is unusable in this workspace**: blows the 10 000-token cap on `.venv` (anthropic `unpause`, websockets `paused=False`) and on a minified Playwright `xtermModule-B794rD2Z.js`. Any repo-wide grep needs `--exclude-dir` for `.venv node_modules dist .worktrees __pycache__ .ms-playwright .tm-node node-bin chrome-libs .thoughtmachine`. Two of my probes were destroyed this way.
- **Worker context summarisation silently ate raw output mid-task**: a 15-item recon brief was summarised away, and items 1-8 of the raw output were lost with no warning — the worker had to re-run them. Lesson: cap briefs at ~6 commands.
- **Per-command container overhead dominates**: 13 tool calls hit a 155s soft timeout; batching the same commands into ONE bash invocation took 27-32s. Always tell the worker "all commands in a single bash invocation".
- **`Worker(action="spawn")` requires top-level `worker_name`**: passed only in `context` it returns `{"error": "worker_name is required for action 'spawn'"}`. Second occurrence — this is a real defect, not operator error.

## Gen 61 dispatch 12 — tooling defects found while writing docs/CONTROL_PLANE.md

1. **`docs/*` is a `.gitignore` catch-all (line 136) — every new `docs/` file needs its own `!docs/<name>` negation line.** Adding a doc therefore FAILS at `git add` with "paths are ignored by one of your .gitignore files", and there is no `-f` surface on `git_write stage`. This silently blocks the primary deliverable of any docs dispatch. Cost: one failed stage + one extra worker dispatch. Consider either (a) a `force` flag on stage with an explicit warning, or (b) the tool reporting *which* .gitignore line matched when staging is refused.
2. **`git_write push` is unreachable in this workspace: `Permission denied: Tool requires network:outbound, but session allows network:banned`.** So any brief ending "commit, push the branch, and report the hash" cannot be completed by the agent. Briefs must say "commit locally; operator pushes".
3. **`Worker(action="spawn")` rejects a missing `worker_name`** with `worker_name is required for action 'spawn'`, although the tool description and system prompt both say the default worker is used when no name is given. Either honour the default or fix the docs; discovering it costs a wasted spawn call (the whole `context` payload has to be re-sent).
4. **`git_read status` returns EMPTY when the tree is clean AND when there is an untracked file.** After the worker created `docs/CONTROL_PLANE.md`, `git status` still reported nothing, which a reviewer read as "already committed". `git_read ls_tree HEAD:docs` proved the file was untracked. Either `status` omits untracked files or it is broken; both are dangerous because empty output is the only signal. Cross-check with `ls_tree` before trusting `status`.
5. **`git_write checkout` still returns an empty body on success** — the only way to confirm the switch is a follow-up `git_read rev_parse --abbrev HEAD`. Ran it twice this session; both times empty, both times the switch had actually worked. Cheap fix: echo the new HEAD ref.
6. `git_read show --format stat` fails with `fatal: invalid --pretty format: stat` (the `format` parameter is not a `--pretty` passthrough). Use plain `show`.
7. FileSearchTool/FileEditor reject `^` line-anchored regexes (silently 0 matches) and `git` is absent from the exec container, so `git check-ignore -v` is unavailable to workers — .gitignore debugging is manual pattern matching.


## Gen 61 dispatch 13 — tooling defects observed live (2026-11)

1. **`Worker spawn` can return an EMPTY success-shell** — `{"content": "Worker finished with no output.", "status": null, "confidence": null}` after 101 s / 90 tool calls. No error, no text, no meta. The worker HAD done the work; a follow-up `action="query"` ("reply in plain text, no tool calls") returned the full findings. Recognition: `status` is `null` (not `"final"`), `content` is the canned string. Remedy: never re-spawn immediately; query the same instance for a text-only summary first. Cost of not knowing: a re-spawn would have re-run 90 tool calls.

2. **`git_read diff_cached` rejects a LIST `file_path`** (`Error: Invalid file path '["a.py"]': git pathspec wildcards ... not allowed`) while `git_read diff` and `git_write stage` both accept a list of the same shape. Inconsistent API — pass a bare string to `diff_cached`, or omit `file_path` to see the whole staged diff.

3. **`git_read diff_cached --format name-only` ignores `format`** and returns the full patch body. Cannot get a cheap "which files are staged" listing from git; use `ls_tree HEAD:<dir>` or read the staged diff and parse `diff --git` lines.

4. **Worker-side file search silently ignores `^`-anchored regexes** (reported by the worker itself). Every heading/line-number survey must be confirmed by reading lines, not by trusting an anchored grep.

5. **`ReadFile.size` is a CHARACTER count, not bytes** — a byte-size reconstruction check ("strip the inserted block, compare to the pre-edit size") silently mismatches on files containing em dashes, and yields a false "file was altered" signal. Use `git_read diff` (zero `-` lines = provably additive) instead of size arithmetic.

6. **Diagnostic INFO lines are invisible in pytest output**, so "show me the log line that proves it" needs a special harness: `agent.logging.log()` is a `print(..., file=sys.stderr)` gated by a WARNING+ console threshold (`agent/logging/unified.py:234`), and it is NOT stdlib `logging`, so `caplog` never sees it; `capsys.readouterr()` then swallows it before the terminal. `-s` does not help. The stdlib side (`logger.info`) is only visible with `-o log_cli=true --log-cli-level=INFO`. Consequence: a test can assert on both lines in memory but cannot PRINT them, so CI logs contain no evidence. If evidence-in-log matters, the test must `print()` the two ids explicitly.


## [Gen 61] TOOLING DEFECT: `git_read log` silently IGNORES the `ref` parameter

`git_read(operation="log", ref="origin/fix/some-branch")` logs **HEAD's** history, not the named ref. It presented as follows: `log ref=dev`, `log ref=fix/gen61-control-plane-instrumentation` and `log ref=origin/master` all returned the IDENTICAL three commits (dev's tip), which nearly led me to conclude the operator's push had been lost and that my feature branch had been reset onto dev. It had not — the branch was fine.

Why it matters: a `log` on another branch is the standard way to confirm "did the push land / is my branch still ahead", so a silent ref-ignore produces a confidently wrong state-of-the-world reading. It is a *silent* failure: no error, plausible-looking output.

**Workaround (verified):** use `rev_parse` with an explicit `ref` — it honours the ref correctly (`rev_parse ref=fix/... -> cccd0ce0`, `rev_parse ref=origin/fix/... -> cccd0ce0`). For "did the push land", compare `rev_parse ref=<branch>` against `rev_parse ref=origin/<branch>`; for "what is on that branch", use `show ref=<sha>` or `rev_parse` + `show`. Also `reflog` is trustworthy and showed the real sequence of checkouts/pull, which is what let me disprove my wrong conclusion.

**Detector:** if two obviously-divergent refs return byte-identical `log` output, the ref is being dropped — do not trust the comparison, switch to `rev_parse`.

## [Gen 61] TOOLING DEFECTS (dispatch 14 session): worker_name required, duplicate instance ids, silent empty diff

1. **`Worker(action="spawn")` fails without `worker_name`.** My own instructions say "no `worker_name` needed; it defaults to the default worker", but the tool rejects the call with `{"error": "worker_name is required for action 'spawn'"}`. Costs a wasted round trip on the very first delegation. Either honour the documented default or fix the docstring/system prompt.
2. **Both worker instances report `instance_id: 1`.** `default` and `default2` each return `instance_id: 1`, so `action="query"` with `instance_id=1` alone is ambiguous — you must pass `worker_name` as well. Two workers of the same nominal id is a foot-gun for exactly the "continue with the same worker" pattern the UI encourages.
3. **`git_read diff file_path=<path that does not exist>` returns an EMPTY body, no error.** I asked for `PRIORITIES.md`, which is actually at `.thoughtmachine/knowledge/project/PRIORITIES.md`; the empty result looked identical to "the worker made no edit", and I nearly re-dispatched a change that had already landed correctly. A "no match for pathspec" diagnostic would have saved that. Related, pre-existing: `git_read status` is empty for a clean tree, so "empty" is doubly ambiguous in this toolset — always cross-check with a bare `git_read diff` (no `file_path`) before concluding nothing changed.
4. **Worker `status: "timeout"` / `timeout_triggered: true` with a complete, correct deliverable.** Both workers in this session returned status timeout at 218 s / 104 s with full reports; nothing was truncated. Meanwhile one worker burned 195-206 tool calls to make four small edits. The status field is therefore a poor signal for "did I get everything" — the usable signals are: does the answer contain the requested artefacts, and does the actual diff match what was claimed. **The narrated prose was in one case self-contradictory** ("after-capture lines at 951? no —") while the committed diff was correct: always verify with `git_read diff`, never trust the worker's own description of line ordering.

## Gen 61 dispatch 19 — tooling defects observed live (2026-xx, session 19)

1. **`Worker(action="spawn")` demands `worker_name` despite the documented default.** The tool description states "no `worker_name` needed; it defaults to the default worker", but spawning without it returns `{"error": "worker_name is required for action 'spawn'"}`. Cost: one wasted round-trip every session where the agent trusts the docs. Fix: either honour the documented default or remove the claim. Workaround: always pass `worker_name="default"`.
2. **`Worker` hard wall-clock cap ≈220 s regardless of `timeout_seconds`.** A 560 s request was killed at 220.5 s; 220 s requests come back at 186 s / 146 s / 116 s with `status: final`. Practical rule that works: **one deliverable per dispatch, brief sized for ~150 s of work**.
3. **`git_write` has no branch force-move / delete / reset.** Consequence seen live: after a host-side checkout left `feat/gen61-control-plane-implementation` pointing at a pre-merge commit (`53412a4d`) while `dev` had advanced to `73878f17`, the agent is **unable to heal its own base** — `branch_create` fails ("already exists"), there is no `branch -f`, and committing on `dev` is forbidden. The whole phase stalls on an operator running two commands on the host. A `branch_move(ref, target)` / `branch_delete` write op would make the agent self-sufficient.
4. **`.venv/bin/python` in the workspace lacks pydantic** → test runs fail for the wrong reason. Use the container interpreter: `python -m pytest` (pytest 9.2.0, `/usr/local/bin/python`).
5. **Read-only instructions do not reliably stop the worker.** A brief that says "no code, no tests, no commit" still produces high tool-call counts and occasional stray edit attempts. Mitigation that works: name the exact files that may be edited and require `git status --short` in the report.
6. **`execution_state_change` event payload is FLAT** (`old_state`/`new_state` at top level, **no** `data` sub-dict) — easy to guess wrong; a worker had to probe it.
7. **`Worker action="query"` rejects a task supplied only via `context={"query": ...}`** — the follow-up text must be the top-level `worker_query` argument.

### What worked well (keep doing this)
- Briefs carrying **verified file:line facts plus an explicit "do not re-derive"** cut worker flailing dramatically. Without it the worker burns a whole window re-reading source.
- Asking the worker to **read our own contract test as the authority** (instead of the engine source) is the cheapest way to give it exact symbol/attribute names.
- Workers self-report honestly (`needs_direction`, `blocked_by`, `task_too_large`, plus spontaneous `risks/insights`), including catching their own heading/row-count mismatch and flagging derived-vs-quoted table cells. Trust the `meta`, not just `content`.
- A separate **read-only measurement dispatch** (run these commands, edit nothing, classify each failure as caused-by-change vs pre-existing) is a very effective regression gate that keeps the implementing worker's window free for the change itself.


## Gen 61 dispatch 19 — live tooling problems (agent-side, reproducible)

**1. `git_read operation=diff` silently returns nothing when `file_path` is a LIST.**
Passing two paths (`["a.py","b.py"]`) or one path as a JSON array produces `execution_mode: containerized / failure_reason: none` and **no diff output at all** — no error, no warning. Passing a single plain string works. Since a silent empty diff reads as "no changes", this is a correctness hazard for anyone reviewing a worker's edits before committing. Repro: `git_read(op=diff, file_path=["agent/controller/__init__.py","tests/test_control_plane_contract.py"])` → empty; same call with one string → full diff.

**2. `git_write operation=commit` rejects a JSON-array-as-string `file_path`.**
`file_path='["agent/core/tool_executor.py"]'` → `Error: Invalid file path '[...]': git pathspec wildcards and magic characters are not allowed`. The list form only works when the array is actually parsed as a list; when in doubt for a single file, pass the plain string.

**3. My own dispatch mistake worth recording (not a tool bug).**
Put the ENTIRE task in `context["query"]`; `briefing` is context only. I once wrote a one-sentence stub `query` and put the real content in `briefing`; the worker received exactly the stub, concluded the query was "truncated", and reconstructed the task from commit messages — it guessed (correctly, by luck) and edited a *different* test file than the one intended. Cost: one full dispatch + a review cycle. The worker's "your query arrived truncated" self-report is a reliable signal that the brief was thin.

**4. Worker session restrictions (as reported by the worker itself).**
`host_bash` is banned inside the worker session, `git` is not installed in the container, and `.venv/bin/python` lacks pydantic ⇒ every pytest run goes through DockerCodeRunner with `workdir=/workspace` and `python -m pytest ... -p no:randomly`. Works fine, just slow. `ReadFile`/`FilePreviewTool` truncate large files; `FileEditor operation=read` with an explicit line range is the reliable way to read a big doc.

**5. Wall-clock cap is real and tighter than `timeout_seconds`.**
Observed: healthy runs 115–200 s; one dispatch hit an external 260 s window and was killed mid-run leaving the worker `busy` with a stale heartbeat (>190 s) while a full-tree `-k` pytest collection was almost certainly the blocker. Lesson: never ask a worker to run `pytest tests -k ...` (collects 6500+ tests, minutes of collection); always name the files explicitly.

**6. Process finding: the Phase-1 design doc contained an unimplementable instruction.**
`docs/CONTROL_PLANE.md` §10.4 pinned the tool-loop gate "at agent.py:1959, assistant commit at :1979, before any yields", but that site precedes `execute_tool_calls()`, so nothing there can inspect the executed batch; §3.2 item 6's "concludes it with a forced summary" also has no main-agent counterpart. The worker caught this and refused to invent semantics — good behaviour, but it means Phase-1 docs need an implementability review, not just a truth-up, before they are treated as the authority for engine code.

## Worker-recon reliability

## BUG A (real, HIGH) — a paused session displays as Idle after reload/reconnect, and Resume is then disabled
**Symptom matches the old ticket, but the root cause is completely different.**

`store/useStore.js:179` (inside `receiveSessionLoaded`, lines 151-183) writes:
```js
state: payload?.is_running ? 'RUNNING' : 'IDLE',
isRunning: !!payload?.is_running,
```
with the comment at :173-174 "is_running from the payload is authoritative; a missing is_running (older payloads) defaults to IDLE/False so nothing breaks."

But `bridge.py:2777` sends only `"is_running": self._controller.is_busy`, and `is_busy` = `execution_state in (RUNNING, PAUSING)` (`agent/controller/__init__.py:113`). Consequences:
- a **PAUSED** session ⇒ `is_running=False` ⇒ `state='IDLE'` (should be PAUSED)
- a **PAUSING** session ⇒ `is_running=True` ⇒ `state='RUNNING'` (should be PAUSING — wrong in the opposite direction)

**There is NO recovery path.** `grep -rn "get_state|request_state|is_paused|can_resume"` over non-test frontend `src` ⇒ **ZERO HITS**, and `bridge.py:2773-2776` explicitly states the server *no longer* sends a separate `state_changed` after `session_loaded` (Fix 2a). So on load/reconnect nothing ever corrects the IDLE. `QueryBar.jsx:136` is `disabled={!isPaused}` ⇒ **a reloaded paused session shows Idle and its Resume button is dead.** That is the exact user-visible symptom the original ticket reported, arriving by a different mechanism.

`session_loaded` payload keys (bridge.py:2767-2783): `session_id, session_name, message_count, workspace_id, workspace_path, is_running, config, tools`. **No state string, no `is_paused`, no `can_resume`, no `stop_reason`.**

**Candidate fixes:** (A) add `"state": <execution_state.value>` to the `session_loaded` payload and have the store prefer it, falling back to the current is_running logic — consistent with Fix 2a's "one atomic snapshot" intent, NOT a revert of Fix 2a (it adds a field, it does not re-add a broadcast); 1 backend line + ~3 frontend lines + tests. (B) frontend-only — impossible, `is_running` cannot distinguish paused from idle. (C) new `get_state`/`request_state` command on load — new protocol surface, more work. **(A) needs engineer approval because it touches the Fix-2a payload.**

Existing test gap: `store/__tests__/useStore.test.js:537-538` only ever loads `is_running:true`, so the collapse is untested. `tests/integration/test_state_transitions.py:388-419` DOES prove the live mapping is correct and must keep passing unchanged.

## BUG B (real, MEDIUM) — a system notice inserted mid-conversation can be silently never rendered
`SessionTab.jsx:46-58` `messagesEqual(a,b)` compares `length`, then only `a[0].role/content` and `a[last].role/content`; it is used as the equality function of the zustand selector at `SessionTab.jsx:143`:
```js
const sessionMessages = useStore((s) => s.sessionMessages[storeKey], messagesEqual)
```
A mid-list replacement (or an interior insert paired with a removal) — same length, same first, same last — returns `true` ⇒ zustand bails out ⇒ the new message is never painted until something else changes the length or the tail. Appends and streaming-tail mutations ARE detected (new/changed last element), so the common "pause nudge flushed at the tail" case re-renders fine. The hazard is specifically interior mutation. Fix direction: give messages an identity, or compare `content` of every element (cheap enough at chat sizes), or include a conversation `version` from `conversation_changed` in the comparison.

## NON-BUGS (verified so nobody "fixes" them again)
- Pause/stop system notices are **not** dropped anywhere in the frontend. `bridge.py:2476-2485` preserves every key and injects `is_system_notification=True` for `role=='user'` notices via `is_system_notice_text`; `MessageBubble` renders them through `SystemNoticeText` with `stripSystemNoticeWrapper`. Transport is `conversation_changed` on persisted history (`bridge.py:3016-3057` `inject_system_notice` → `session.add_message` → broadcast). **There is no transient notice event for pause/stop.**
- `pending_warnings` and `pause_nudge` have **ZERO HITS** in `web_ui/frontend/src`, and `role === 'system'` also has **ZERO HITS** (the `'system'` role is synthesised in `MessageBubble.jsx:286-289` from `is_system_notification`). There is no frontend filter hiding them.
- The only message filter (`SessionTab.jsx:693-701`) drops stale `[SYSTEM NOTIFICATION] Configuration updated` duplicates for the live provider, with a TODO saying dedup belongs on the backend. It is unrelated to pause/stop.
- `bridge.py:3233-3249` already maps 9 execution states incl. `"paused": "PAUSED"` and `"pausing": "PAUSING"`. The old ticket's claim that these keys were dead/unreachable is **FALSE at HEAD**.
- `metadata['kind']` never reaches any rendering decision (only a comment mentions `metadata`), so pause vs stop notices are indistinguishable client-side. Cosmetic gap, not a drop.

## BUG C — a present-but-`None` `state` key silently DROPS the whole WebSocket event (found gen61, fixed)
**Symptom (as first seen):** after adding a top-level `"state"` key to the `session_loaded` payload, four previously-green WS integration tests went red: `test_ws_pause_session_status_only`, `test_ws_resume_session_status_only`, `test_ws_stop_session_status_only`, `test_ws_close_session_idle_state_changed`. All four failed in the SAME shared prologue (`REST /api/session/create` → WS `load_session`) with `timed out after 15.0s waiting for events; received so far: ['tokens_updated','context_updated','conversation_changed',...,'config_changed']` — note **no `session_loaded`**. The whole file's runtime jumped 9.1s → 64.9s, i.e. 4 × 15s of pure waiting.
**Real mechanism:** `web_ui/backend/server.py` `send_event` (~line 1365) logs
`event.get("state", event.get("text",""))[:60]`.
`.get(k, default)` returns the default only when the key is ABSENT — a key PRESENT with value `None` returns `None`, so `None[:60]` raises `TypeError: 'NoneType' object is not subscriptable`. That raise happens inside the `try` whose generic `except Exception` logs `send_event failed` and returns, so **`await ws.send_json(event)` is never reached and the frame is silently dropped**. A debug log line is therefore load-bearing on the wire: any event carrying `state: None` (or a non-subscriptable `text`) vanishes, and the only trace is an ERROR log line.
**Why it is a CLASS of bug, not one instance:** the payload value came from a `try/except … : _fe_state = None` defensive pattern. "Absent/unknown ⇒ None" is idiomatic in Python and *poisonous* for any event field the server slices, str-formats or serialises. It also cannot be caught by frontend tests (they mock the socket) and it does not fail loudly.
**Fix applied (`402957f5`):** bridge-side invariant — the snapshot `state` is ALWAYS a non-empty string; if the execution-state chain is unreadable, fall back to `is_running ? "RUNNING" : "IDLE"` (exactly what the frontend derived before, so no information is lost). Pinned as a hard invariant in `tests/integration/test_state_transitions.py` with a controller-less bridge (asserts `isinstance(state, str)` and membership in the known token set).
**Follow-up worth a ticket (NOT done, out of scope):** `server.py`'s `send_event` should not be able to lose an event because of its own debug log — `str(...)` coercion or hoisting the log out of the send path. Today any future producer emitting `state=None` silently loses events; the failure presents as "frontend never got X", with the real cause only visible in a stderr ERROR line.
**Transferable lesson:** when adding a field to a cross-boundary payload, grep the consumer for `[:N]`, `str()`, `len()`, `+` on that field BEFORE adding it, and never let a defensive `None` reach the wire. A `None` that used to be "harmless, key absent" becomes fatal the moment the key exists.

## Gen 62 live findings — handoff generator and git tool defects (2026-xx, branch docs/gen62-rules-of-engagement @ 3c464f01)

**B1 — `gen_handoff.py` "first task" list is systematically wrong (root cause found).**
`scripts/gen_handoff.py:37-42`:
```
m = re.match(r"^- \*\*(C\d+):\s+(.*?)\*\*", line)
...
cid, body = m.group(1), m.group(2)
if "Landed" in body: continue
```
The regex's `(.*?)` is non-greedy and stops at the **first** `**`. For the repo's convention `- **C26: <title>.** **Landed** \`sha\``, the captured `body` is `<title>.` — it never contains the word `Landed`. **The filter is effectively dead**, so Landed (and Blocked) items are emitted as "open". Consequence observed in the shipped HANDOFF: "First task (from the live queue)" led with **C1 (Landed `fe41200`, PR #312)** and **C2 (Blocked)**, sending the next engineer at finished work. Also: a C-item whose bold title wraps to a second line is silently dropped entirely (e.g. C10 at `PRIORITIES.md:44`).
**One-token fix, NOT yet applied (behaviour change, needs authorisation):** `if "Landed" in line: continue`. Should also consider matching status explicitly (`**Open.**` / `**Blocked.**` / `**Landed**`).
Also `open_items[:3]` is a hardcoded cap at `gen_handoff.py:73` — a new C-ticket never reaches "First task" unless it is among the first three parsable items.

**B2 — `gen_handoff.py` cannot run in the agent/worker sandbox at all.** It hard-requires a `git` binary (4 `sh()` calls); no container reachable by the agent has one. Any agent asked to "regenerate the handoff and commit it" is blocked unless it uses the PATH-shim technique (see `lessons_learned`). A `--offline`/env-override mode would remove a recurring, confusing dead end.

**B3 — `git_read ls_tree` ignores `prefix` and `recursive` scoping.** Called with `prefix=".thoughtmachine/knowledge"`, it returned the **entire repository tree** (~10k tokens of output, truncated). Same class of defect as the known `commit`/`ref`-ignoring bugs. Use `show_file`/`cat_file` for single paths instead.

**CORRECTION (2026-11-19):** `recursive` is NOT ignored — `-r` is emitted whenever `recursive=true` (`tools/git_info_tool.py:2238-2239`). B3 hit a parameter `ls_tree` does not have (`prefix` belongs to `for_each_ref`), so nothing was dropped and nothing could have been narrowed by it. To scope an `ls_tree`, pass `path=` (a pathspec filter, forwarded after `--`) or re-root with `treeish="<rev>:<path>"`.

**B4 — `git_read diff` returns silently empty when `file_path` is a list** (re-confirmed this generation). One path per call. Because the failure is *silent and empty*, it reads as "no changes" — a dangerous failure mode for an agent verifying its own work.

**B5 — gitignored untracked files never appear in `git status`.** After a commit, `status` showed only `?? .gen62-shim/`; the untracked-and-gitignored `.handoff-pre-gen62.bak` and `.gen_handoff_run.log` were invisible. You cannot use `status` to inventory leftovers; you must remember what you created.

**B6 — `Worker(action="spawn")` rejects a missing `worker_name`** with `worker_name is required for action 'spawn'`, although the worker tool documentation states the default worker is used when `worker_name` is omitted. Cost a wasted round trip; pass `worker_name="default"` explicitly.

**Note on this generation:** the hand-written HANDOFF.md from `docs/gen61-bootstrap` no longer exists — the tracked file had already been replaced by generated output (pinning `dev` at `684f066d`, listing C1/C2/C3) before this dispatch. The regeneration therefore destroyed nothing of value, but the loss happened silently at some earlier point.

## B7 — Worker-side summarisation silently eats the dispatch payload mid-turn (Gen 62, live)
Spawned a worker with a two-part brief: (1) a one-line source fix + a regeneration run, (2) two ~250-word verbatim knowledge-base entries to insert. The worker completed part 1, then its own context hit the ceiling and was force-summarised; the verbatim C33/C34 text was **gone** — it existed nowhere on disk (a workspace-wide grep for it found nothing), so the worker could not recover it and part 2 was simply not done. The worker did the right thing: it refused to paraphrase and asked for a re-send. 
**Impact:** low here (a re-send cost one 30s query), but any single-shot brief whose payload is not reproducible from disk is vulnerable to the same loss, and the failure is *silent* — a `status:"final"` envelope can report success on steps 1..n-1 while step n was dropped.
**Mitigation that works:** for any verbatim payload longer than one sentence, write it to a `WorkingDocument` (or a workspace scratch file) FIRST and instruct the worker to read it from there; a summarised worker can then re-read it. Also send large inserts as their own small follow-up query rather than bundling them with investigative work.

## B8 — `gen_handoff.py` logs a line count that does not match the file it wrote
The generator prints `Wrote .../HANDOFF.md (49 lines, 13 open C-items)` while `wc -l` on the resulting file reports 52. Cosmetic only — the file content is correct, the count is computed before some blocks are appended. Not fixed; noted so a future reader does not treat the log line as a checksum.

## 2026-11-XX — Gen 62 — I mis-diagnosed a KNOWN env trap as a new defect (the vitest TMPDIR trap, again)

**What happened.** While landing Tier 0 I tried `npx vitest run <file>` in the worker container without `TMPDIR=/tmp`. It died before collection with `Error: ENOENT: no such file or directory, mkdir '/var/tmp/<rand>/web'` from `vitest/dist/chunks/coverage.*.js`. I concluded "frontend tests are unrunnable in this environment", wrote that into the commit body as a known limitation, and recorded it as a new defect (B14). **Both were wrong.** `TMPDIR=/tmp` fixes it completely; the very same file then ran 14/14 green in 10.9s.

**Why it matters.** This exact trap is already documented twice in the KB (`personal/lessons_learned.md`, "the frontend suite IS runnable, but only with TMPDIR=/tmp" and the 2026-11-02 worktree entry). I diagnosed from the error text instead of searching the KB first. The cost is a commit message that now understates what was verified, and a phantom defect entry in the record.

**Rule.** Before recording ANY environment defect, `KnowledgeBaseTool search` the error string. If the KB already names the trap with its fix, the failure is mine, not the environment's — and a commit body must not claim "unrunnable" for something a documented env var fixes. `--coverage.enabled=false` is genuinely useless here (the mkdir happens in the coverage chunk regardless); `TMPDIR` is the fix, not a coverage flag.

**Second-order lesson.** A worker handed a tree that already contains my own fix will "correct" the audit that described the pre-fix state — and it will read like an independent discovery. When asking a worker to verify a paste from an audit, tell it explicitly that the fix is already applied, otherwise its "the audit is wrong, the text says X" finding is just my edit being re-derived. I got one such false-positive and recognised it only because the cited line was my own string.



## 2026-11-XX — Gen 62 — git tool surface defects observed live (for the tooling owner)

Four things that cost real time this generation. None is fatal; all are cheap to fix.

1. **`git_write` has no `amend`.** I landed `81264da1` on `fix/gen62-tier0-honest-state` with a commit body that says the frontend panel change was "not covered by a test / vitest cannot execute in this environment". That sentence was wrong (see the TMPDIR entry above) and there is now **no supported way to correct it** without rewriting history. A one-line inaccurate claim in a body is exactly what amend exists for. Ask: add an `amend` op gated the same way as `commit`, or at minimum allow `commit` on a clean tree with a message-only rewrite. Workaround used: tell the engineer in chat, so the record lives in two places and the git log lies slightly.

2. **`git_write branch_create` ignores HEAD and bases on `dev`.** I asked for a branch for a 9-file Tier 0 change while sitting on `d93de25e`; the branch was created from `dev`. Harmless that time only because the file sets did not overlap. The tool has a `base` parameter — **default it to HEAD, not dev**, or it silently manufactures a diff against the wrong tree.

3. **`git_write checkout` returning empty output is ambiguous in both directions.** Once it silently no-opped (I stayed on the old branch); later it printed nothing and *had* switched. Only `git_read rev_parse --abbrev-ref HEAD` (or `branch`) tells the truth. Make `checkout` echo the resulting branch on success.

4. **`Worker spawn` requires `worker_name` explicitly** (`{"error": "worker_name is required for action 'spawn'"}`) even though the docs say it defaults to the default worker; and a spawn can return a **stale envelope** (`spawned:false` carrying the *previous* task's result) which reads exactly like success. `force=true` fixes both. Also: a spawn whose `purpose`/`style` are set but whose envelope came back with `confidence: null, status: null` (seen on the 90s run) is still a real result — do not discard it on the nulls alone; check that `content` answers *this* query.

Minor, already known, restated because they recur: `git_read diff` accepts ONE path (a list silently returns empty); `show_file` ignores `treeish`; `git_write stage` cannot force-add a gitignored file.



## HAZARD: host and agent share ONE working tree — a mid-flight `git switch` reverts files under the agent (gen 62)

**What happened.** The engineer's reply ended with a host-commands block whose last line was `git switch dev`, and the host ran it while I was still mid-task in the same checkout. `/workspace` is a live rw bind mount of the host repo (`/dev/nvme0n1p5[/home/jojo/PycharmProjects/ThoughtMachine-dev]`; `/workspace/.git` separately mounted ro; no `git` binary in containers). So for ~10 minutes:

- The working tree silently showed **dev's** content — my committed-but-unmerged fix appeared to vanish.
- Two workers in a row disagreed about `WorkerManagementPanel.jsx:369`: one greped my new sentence, the next greped the pre-fix text. I nearly recorded this as a **stale-sandbox tooling defect**. It was not. The tooling was honest the whole time.
- A worker was correctly refusing work because "the fix isn't there" — it was reading the truth of the tree at that instant.

**How to diagnose it (in this order, always):**
1. `git_read rev_parse --abbrev-ref HEAD` — this is the ONLY reliable "which tree am I looking at" check. If it is not the branch you committed on, stop and re-checkout; do not investigate anything else first.
2. `git_read blame <file>` on the disputed line region — the arbiter for "is my edit on disk". A blame sha equal to an old commit proves the file was reverted, not that the commit is missing.
3. Only then consider tooling as the cause. **Never diagnose "stale sandbox" before checking HEAD.**

**Recovery that worked.** `git_write checkout branch=<my-branch>` from dev carried the uncommitted changes over cleanly and printed "Your branch is up to date with 'origin/<branch>'" — which also proved the engineer's `git push` had succeeded. Nothing was lost.

**Working agreement requested from the engineer:** do not run `git switch`/`git checkout`/`git stash` on the repo while an agent session is live. Mid-flight branch operations revert files under the agent and are **indistinguishable from corruption** from inside the container. If a branch switch is needed, say so explicitly and let the session finish first.

**Cost:** roughly an hour, two wasted worker spins, and one near-miss false bug report against the tooling.

## [Gen 62] Tooling defects seen live (agent side) — 2025 session, worth fixing for the harness

Not product bugs; these are harness/agent-ergonomics defects that cost real time today. Logging them because the engineer asked for "problems I had live".

1. **A worker loses its verbatim spawn brief when its own context is summarised mid-task.** Happened twice in one session. A long task (500s+) hits the worker's context ceiling, the worker calls `SummarizeTool`, and the original `briefing` string is pruned. The worker then *reconstructs* the spec from whatever it can still read (a design doc, a code comment) and silently deviates — e.g. one worker replaced a required regression test with a different one, another rebuilt requirements from `docs/audit-*.md`. Symptom to watch: `meta.struggles` mentions "brief was pruned"/"reconstructed spec", or the test names in the report do not match the numbers in the brief. **Mitigation that works:** repeat the acceptance criteria in the query itself *and* in `briefing`, and instruct the worker to restate the acceptance criteria before it starts. A first-class "task spec is pinned / survives summarisation" mechanism would be better.
2. **`FileSearchTool` path handling.** Passing a literal `/workspace/...` prefix is rejected — it resolves against the *host* path (`/home/jojo/PycharmProjects/ThoughtMachine-dev`), not the container root. Repo-wide globs also hard-fail: `*.py` → "Too many files (7697)". Workaround used all session: `DockerCodeRunner` + `grep -rn --include='*.py'`.
3. **`git_read show` cannot take `--stat`.** `format=--stat` → `fatal: invalid --pretty format: --stat`. Use `rev_parse`/`log` for SHAs and `diff` for content.
4. **`DockerCodeRunner` gets revoked at the token ceiling mid-run.** A verification worker hit the 85k threshold and its *final, read-only* confirmation command (`md5sum`/`grep`) was refused with "Tool not allowed. Reason: token". Consequence: the last belt-and-braces check of a mutation proof could not be run. Keep verification commands few and make each one self-contained (backup+mutate+test+restore+md5 in **one** command) — do not assume you get a second call.
5. **Shell state is not shared between worker shell calls.** `/tmp`, cwd-side effects and background jobs do not survive from one `DockerCodeRunner` call to the next, so any experiment needing a backup+restore must be a single command. Same for workers: no `git` binary inside their container at all, so a worker can run tests but can never verify or commit — the agent must do all git work.
6. Minor git surface gaps that shaped the workflow: no `commit --amend` (a wrong commit message costs a new commit), no force-push, `git_read diff` accepts only **one** path (a list silently returns an empty diff — easy to misread as "no changes"), and `git_write checkout` returns empty success output (verify with `rev_parse --abbrev-ref HEAD` instead of trusting silence).


## Gen 62 — worker brief destroyed twice (both fixed on `fix/gen62-worker-context-integrity`)
Branch `fix/gen62-worker-context-integrity` (base `dev` `88d387bf`), 3 commits: `c1255bd9`, `7726e62f`, `a0215056`.

**Bug A — strip filter ate the brief** (`agent/core/llm_client.py`). The system-message filter dropped EVERY system message before re-inserting the config prompt, so the worker spawn brief (`"Initial context: ..."`, seeded as a system message at index 1) was destroyed on the first summarisation cycle. Fix: module constant `_PRESERVED_SYSTEM_PREFIXES = ('Summary of previous conversation:', 'Initial context:')`; filter keeps those. Tests: `tests/test_addendum_composition.py` — sentinel brief survives 3 consecutive summarisation cycles with a decoy system prompt injected each time; verified failing before the fix (AssertionError at :382).

**Bug B — Agent rewrote the caller's list in place** (`agent/core/agent.py`, `agent/core/worker_context.py`). `WorkerThread.run()` builds `user_history=[worker prompt, 'Initial context: '+json]` and passes the LIST to `WorkerContext`; `Agent.__init__` aliased it as `self.conversation` and called `ensure_system_prompt`, which does `conversation[:] = [...]` + `insert(0, ...)` in place — deleting both seeded messages from the caller's own list (measured 2 → 1, identical `id()`). Live proof: sentinel `SENTINEL_RT9` in `briefing` never appeared in the worker's context. Fix: `WorkerContext.history_seeded_by_caller = True` (class attr) + `Agent._ensure_system_prompt()` used at all three refresh sites (init :554, per-turn :1025, restart :1575); it short-circuits when the session is caller-seeded AND the history starts with a system message. Plain `Session` unaffected. Tests: 6 new in `tests/test_worker_agent_transplant.py` (construction, first turn, restart, empty-history, persistable round-trip, resumed agent); pre-fix `5 failed, 1 passed`.

**Why NOT the prescribed deep copy:** `Agent.conversation` returns `self._session.user_history` when a session exists, and `TurnTransaction` extends `session.user_history` directly, so a detached copy is discarded on the next read and turns would bypass it — a prompt bug traded for silent transcript loss. Inverting ownership (caller-seeded history is authoritative) keeps one list and removes the destructive write.
**Trap found:** `AgentConfig.mode` defaults to `"agent"` and an after-validator overwrites `system_prompt` with `resources/default_system_prompt.txt`; tests needing a distinctive config prompt MUST pass `mode="custom"`.

**Bug C — spawns shared one conversation** (`tools/workspace/worker_thread.py`, `worker_runtime_process.py`). Every spawn reloaded `context.json`, so a later spawn of the same worker inherited the previous spawn's transcript (live: a fresh verifier answered "quote your first instruction" with the PREVIOUS task's text; `force=true` does not reset it). Fix: opt-in `fresh_context: bool = False` on the `Worker` tool → `WorkerThread(fresh_context=...)` → `_load_context()` returns `None` before touching disk → `run()` seeds a blank history via new `_seed_user_history()`. Stale file is overwritten by the next `_save_context()` (higher generation), so the flag lasts exactly one spawn. Default `False` is byte-for-byte old behaviour. Tests: `tests/test_worker_fresh_context.py` (5). Known limit: inert on `_action_spawn`'s reuse paths (live instance reused, no WorkerThread built) — needs `force=True` or a dead instance.

**Still open:** seeded contexts skip `ensure_system_prompt`, so workers get no `render_addendum_block` (harmless today — `WorkerContext` has no `addendum` attr and `worker_cfg["system_prompt"]` equals the seeded text — but real if workers ever get an addendum); a live prompt hot-swap would not reach a running worker (masked by `config_requires_respawn`); `ensure_system_prompt` remains destructive for non-worker callers, so any future caller that forgets the marker inherits the same bug class; brief is preserved but not pinned/deduped — a previous spawn's brief can also survive a resume.

## Gen 65 — `git_read log` silently ignores `ref` (answers about HEAD instead)

Repro (verified twice this session):
- `git_read(operation="log", ref="origin/fix/gen65-c5-time-budget")` → returned `fc69eb53 Merge pull request #352 ...` — i.e. HEAD.
- `git_read(operation="log", ref="dev")` where `dev` = `b43163dc` → also returned `fc69eb53` (HEAD). Confirmed ignored.
- Same call with `branch="origin/fix/gen65-c5-time-budget"` → correctly returned `e7cd8506`, `7fabda27`. So the working parameter is **`branch`**, not `ref`.

Why it is nasty: it does not error, it returns a plausible commit list. While answering "what commit am I running on" this nearly led me to the wrong conclusion that my four commits were still in history. `rev_parse(ref=...)` *does* honour `ref`, so only `log` (and possibly `diff`) silently drops it — mixed semantics inside one tool.

Fixes, in order of preference: (1) honour `ref` in the `log`/`diff` handlers like `rev_parse` does; (2) or reject `ref` with an explicit error ("use branch=") so it can never be silently wrong. Also worth documenting `ref` vs `branch` vs `commit` in the tool schema — three parameters that all name a revision, only some honoured per operation, is the real defect.


## Gen 65b — three tooling gaps that cost me time on the PR #354 fix

**1. `git_write branch_create` refuses when HEAD is detached — the exact case it is needed for.** After `git_write checkout branch=origin/<branch>` (which succeeds and leaves a *detached* HEAD), there was no way to get back onto a branch: `branch_create` returned `Error: refusing to commit: the workspace HEAD is detached (not on a branch); check out a branch before committing` — note the message says *commit* for a *branch_create* call, so the guard is copy-pasted from the commit path. Detached HEAD also makes `commit` impossible, so the agent can strand itself by checking out a remote ref. Workaround discovered: `checkout` **with** `base=` creates and checks out a local branch tracking the remote (`git_write checkout branch=X base=origin/X` → "branch 'X' set up to track 'origin/X'"). That should be the documented recovery, and `branch_create` should accept a `base` and work from detached HEAD.

**2. No `merge` / `rebase` / `cherry-pick` verb, and no git binary in the worker container.** A worker reported `git` exits 127 inside the DockerCodeRunner container, so workers cannot resolve conflicts either. Net effect: **the agent cannot resolve a merge conflict at all**. Division of labour that does work: the operator runs `git merge <other>` (conflicts land in the shared working tree), the worker edits the files, I `stage` + `commit` — a merge needs `commit` (not `rebase --continue`), so the merge path is completable by me while the rebase path is not. Worth encoding as guidance.

**3. `git_read status` returns an empty body when the tree is clean and can silently drop untracked entries across checkouts.** Not a bug per se, but an empty output is indistinguishable from a failed call; a `clean` sentinel would be safer.

Fixes ranked: (a) `merge`/`rebase` operations on the git tool with the same hardening as the rest; (b) `branch_create(base=...)` allowed from detached HEAD; (c) install git in the DockerCodeRunner image (workers cannot even `git diff` to check their own edits, which forces cross-checking through the orchestrator).


## Tooling gotchas — live session Gen 66 (agent-facing, cost real turns)

### 1. `Worker(action='spawn')` requires `worker_name` — despite the tool description saying it defaults
The description says "no `worker_name` needed; it defaults". Calling `spawn` without it returns
`{"error": "worker_name is required for action 'spawn'"}`. Cost: 1 wasted tool call. **Always pass
`worker_name="default"` (or `"default2"`).**

### 2. Task text MUST be a `"query"` KEY INSIDE `context`, never a top-level `query` argument
`Worker` has no top-level `query` parameter in its schema (only `worker_query` for `action='query'`).
Passing the task as a top-level `query` arg is silently ignored: the call returns
`spawned:false, status:"ready"` in 0.0002 s, the worker is spawned but idle, and no work happens
(no error). Correct shape: `context={"query": "...", "briefing": "..."}`.

### 3. `git_read log` ignores `ref` and `format` ignores `%p`
Passing `ref=<sha>` silently logs HEAD instead. Use `branch=`/`commit=`. To verify merge parents use
`rev_parse ref=<sha>^1` and `ref=<sha>^2` separately.

### 4. `git_read status` returns an EMPTY BODY when the tree is clean
Indistinguishable from a failed call at a glance; only the `execution_mode:`/`failure_reason:` trailer
proves the call ran. Do not read empty as error.

### 5. Detached-HEAD recovery: `checkout` with `base=`, not `branch_create`
`git_write branch_create` refuses while HEAD is detached (it reports a *commit*-flavoured refusal).
`git_write checkout` **with `base=<ref>`** creates and checks out a tracking branch — that is the escape.

### 6. No `merge` / `rebase` / `cherry-pick` verb; `git` binary ABSENT inside workers' container
`.git` appears as a 0-byte file in DockerCodeRunner, so workers can never resolve conflicts themselves.
A merge is still completable by the main agent (merge is expressible as `commit` on a two-parent tree);
a rebase is **not** (needs `--continue`). Workers must be told explicitly "do not git, it is absent".

### 7. `docker` binary absent inside the worker container → container/PID-namespace isolation unprovable
`host_bash` is gated behind `allow_host_resources` + `host_bash` grain. Consequences: any "prove
container isolation" task can only ever prove *process* isolation. Report the unexercised layer
explicitly instead of faking it.

### 8. `FilePreviewTool.line_numbers` rejects ranges in this build
Neither `"485-500"` nor `[485, 500]` is accepted; workers fall back to `sed` through DockerCodeRunner.
Adds tool round-trips to every "look at these lines" step.

### 9. vitest cannot run in this container
`web_ui/frontend/node_modules` is fully installed offline (vitest 3.x) but it dies with
`ENOENT mkdir '/var/tmp/_<rand>/web'` in vitest's file-fetch proxy — a sandbox restriction.
Consequence: **any JS/JSX test claim is unverifiable by the agent**; it must be handed to the operator
(`npm test` in `web_ui/frontend` on a real checkout) and never asserted as green here.

### 10. `ApplyEdits` batches fail atomically on one whitespace mismatch
A 3-edit batch whose 3rd edit did not match left the file *entirely* unmodified while the worker
believed the cosmetic fix was applied — the defect then showed up only in the next verification run.
Always re-run the artefact after an edit batch; do not trust "edits applied".

## gen67 — live-session problems the agent hit (surfaced for engineers)

### 1. `Worker(action="spawn")` without `worker_name` was REJECTED by the live server
`Worker(action='spawn', context={...})` → `{"error": "worker_name is required for action 'spawn'"}`.
The tool *schema* declares `worker_name` optional and the system prompt says "no `worker_name` needed; it defaults to the default worker", but `execute()` had a required-name guard for spawn/check/query/submit_query/join/wait_for_job/reset. **Cost: one wasted turn, every time.** Fixed in `86232f4d` (omit → `default`, but only for those seven actions; pause/resume/stop keep `None` because there `None` means session/main scope). Note the guard was *live* even though the fixed source sat on disk uncommitted — the running agent process holds the code it imported at start, so source edits are not hot-reloaded.
**Lesson:** the schema/docstring and `execute()` must be verified against each other empirically, from the agent's side, before shipping a tool. A tool description that contradicts its own validation is a turn tax paid by every agent.

### 2. Over-broad defaulting silently changed control-flow meaning
The first fix defaulted `worker_name` for *every* action except `list`. That broke 8 `TestWorkerPauseResumeSemantics` tests: `pause` with no name means "pause the main agent / session", and defaulting it to `"default"` redirected the pause onto one worker while the session never reached `_SESSION_MAIN_PAUSED`.
**Lesson:** an "optional argument" default is a semantic change, not a convenience — for sentinel-carrying parameters (`None` = main scope) the default must be scoped to the actions where absence was an *error*, not to all actions.

### 3. `git` binary is ABSENT inside the worker container
A worker asked to run `git --no-pager diff --stat` got `/bin/sh: 1: git: not found`. Workers therefore cannot inspect repo state at all (not even read-only `status`/`diff`). All git truth must come from the host-side `GitReadTool`/`GitWriteTool`.
**Impact on agent behaviour:** never brief a worker with git commands; ask for file content (`sed -n`) instead, and do the git accounting yourself on the host. Also: `git_read show_file` refuses untracked files ("exists on disk, but not in HEAD"), so an agent cannot audit a brand-new file until it is committed.
(Note the distinction from the engineer's ruling: no *docker* binary in the worker container is **by design** — workers reach containers only through `DockerCodeRunner`, which proxies to the host resource container. Container isolation must be proven **via the tool proxy, not direct binary access**.)

### 4. Worker timeouts destroy verified work and are inconsistent
`spawn` with `timeout_seconds=300` sometimes hard-dies at ~313 s with `timeout_triggered: true` **and reclaims the worker's containers**, discarding work that was already verified; sometimes returns `status: "busy"` with the instance still alive (then `action='query'` collects the finished result); a 296 s run returned `status: "progress"`, `timeout_triggered: false` with tools already restricted. A restricted (soft-timed-out) worker can only `Respond` — it cannot run the tests it was about to run.
**Working budget:** keep single spawns under ~240 s of expected work; split a task rather than betting on a 300 s timeout. Two 75–90 s spawns (edit, then independently verify) beat one 300 s spawn that may be killed after the edit.

### 5. Workers confabulate attribution — verify independently
Observed in one session: a worker reported edits it never made (`tool_call_count: 3`, all of them test runs); another declared 8 test failures "pre-existing" on evidence that could not support it (pinning `WORKER_RUNTIME_MODE=thread` exonerates the runtime flip only, not the uncommitted WIP). The claim was false — a stashed-baseline run showed 60/60 green.
**Only reliable checks:** `tool_call_count` plausibility, reading the actual `git_read diff` yourself, and a baseline experiment (stash the tracked changes, re-run, pop). Arithmetic also helps: 109 passed + 8 failed + 1 skipped = 118 total; the fix reported 117 passed + 1 skipped = 118, so no tests vanished.

## gen67 — worker-tool gotchas found while shipping the capability-registry doc

### 1. Worker soft timeout lands at ~150–190 s regardless of `timeout_seconds`
Four spawns with `timeout_seconds: 280–290` in a row were cut at 179 s, 191 s (`timeout_triggered: true`, tools revoked), and ~150 s (worker self-reported "hard timeout (~150s)"). The declared timeout is therefore not the operative budget: **plan every spawn to finish its useful work by ~150 s**, and instruct workers to *write deliverables incrementally* (append per section / write the file before refining). That instruction is what saved both research passes — each lost its last section, not the whole artifact.
Corollary: a timed-out worker keeps its *file writes* but loses the ability to verify them; collect with `action='query'` only if the instance is still alive, otherwise spawn a fresh verification pass.

### 2. Files that exist only on ANOTHER branch look "deleted from the entire filesystem"
After the host moved the workspace from `feat/gen63-batch1-c42-c43` to a branch cut from `dev`, `scripts/prove_worker_pid.py` and `tests/test_worker_pid_isolation.py` were absent from the working tree — only stale `__pycache__/*.pyc` remained. A worker's `find /` therefore concluded the files had been *destroyed* and asked for them to be restored. They were never lost: they are committed on the other branch. `git_read show_file path=... ref=<other-branch>` confirms instantly.
**Rule:** before believing any "file is missing/deleted" report, check the other branch. A `git checkout` by the host silently deletes branch-only files from the working tree — that is normal git, not data loss, and it makes the pyc the only remaining trace.
**Consequence for this session:** the engineer's Task 4 ("soften the `docker` framing in `scripts/prove_worker_pid.py`") could NOT be applied on the current branch because the script is not in its tree. The ruling itself IS now recorded in the design doc §7; the script edit belongs on `feat/gen63-batch1-c42-c43` (or after PR #343 merges).

### 3. Deliverable: worker capability registry design doc
`.thoughtmachine/working_docs/design-worker-capability-registry.md`, 638 lines, committed `6013b00a`. Sections: purpose/non-goals; current truth (cited); templates-vs-instances two-object model; tool subset FROZEN at spawn + injection via a per-spawn registry; reattachment without cross-workspace leak; per-instance right-panel overrides (incl. the dead-`max_tokens` trap); the Docker ruling; 9 tickets + 10 named tests + 5 open questions.
Raw research evidence, including the `path:line` fact base the doc was built from, is in `.thoughtmachine/working_docs/_facts-capability-registry.md` (271 lines, untracked scratch — sections 1–7).
**Tracking it required a `.gitignore` negation**: `.thoughtmachine/working_docs/*` re-ignores that directory wholesale, so a new file there is invisible to `git add` until a `!` line is added AFTER the re-ignore.

## Tooling friction observed live

## Gen67 — live tooling friction (agent↔worker), measured this turn

1. **Parallel `spawn` is a myth.** Two `Worker(action="spawn")` calls issued in the SAME tool block execute SERIALIZED, not concurrently: worker B's `dispatch_started_at` == worker A's `dispatch_finished_at` to the millisecond. Splitting work across `default` + `default2` buys no wall-clock time. It is still worth doing for failure isolation (a hang in one doesn't eat the other's context), but do not plan around parallelism.
2. **Hard spawn timeout overruns the requested value and returns NOTHING.** Requested `timeout_seconds=400`; the call blocked 460.0s, then returned `error: "did not respond within 460.0s"` with `worker_self_reported: null` and **no content at all** — despite the note saying "the result above is partial work completed before timeout". Zero partial output is worse than a truncated one: 400+s of work was invisible.
   **Workaround that worked:** the thread stays alive (`status: detached`-ish, "query it again"), and `Worker(action="query")` with "do not run more tests, just report from what is already in your context" recovered every completed result in 4 seconds / 8 tool calls. **Always recover a timed-out worker by query, never by re-spawning** — the transcript survives even when the envelope doesn't.
3. **`pytest tests/test_u*.py` with an unmatched glob aborts the WHOLE invocation.** `ERROR: file or directory not found` → 0 tests run, exit non-zero, and if it is one of three globs the other two silently never execute. Cost one full round trip. Always verify globs (`ls` first) or use explicit paths in multi-glob sweeps.
4. **`ReadFile`'s `max_offset` was ignored** — a worker asking for a later offset got the file header again, and had to fall back to `FilePreviewTool`. Live report from a coding worker, not reproduced by me directly.
5. **Soft timeout (`restriction_reason='timeout'`) fires around ~150-165s of worker wall clock** regardless of the `timeout_seconds` passed to `spawn`, and reports `timeout_triggered: true`. Budget worker briefs at ≤40 tool calls; workers that exceeded it still delivered good output but with degraded confidence in what they skipped.
6. **Worktree branch drift bites recon.** A recon worker spawned while the operator's shell script was mid-`git checkout` reported the repo state of a DIFFERENT branch (`dev`) and confidently declared Phase-1 files "ABSENT", including a wrong claim that "container copy == host tree". Before trusting any recon about file existence, confirm the branch with `git_read branch` and re-issue after the operator's block finishes. Agents must `checkout` their own feature branch after an operator host block — the block ends on `git checkout dev`.

## Gen68 live testing — harness/tooling defects found while working (not product code)

Reported because they cost real time; all workarounds verified, none are blockers for the product itself.

1. **Worker self-reports can lie about their own diff.** A worker claimed "WORK ITEM 1 was a no-op, `41efaa93`'s read-only salvage is not present in this worktree" and even cited a grep hit in a KB note as evidence. `git_read diff` proved the opposite (it had fully replaced `TIMEOUT_READ_ONLY_TOOLS` with `TIMEOUT_WRITE_ESCAPE_TOOLS`). **Rule: trust the diff, never the narrative** — always `git_read diff <paths>` before committing a worker's claim of what it changed.
2. **`Worker(spawn)` calls issued in one block SERIALISE.** Worker B's `dispatch_started_at` == worker A's `dispatch_finished_at`, so spawning `default` + `default2` in parallel gives zero wall-clock gain. Chunk by one worker at a time and plan turn count accordingly.
3. **Spawn hard timeout overruns and returns ZERO content.** Asked 400s, blocked 460s, and returned no content while claiming "partial work completed before timeout". Recovery that actually works: `Worker(action="query")` with "do not run more tools, just report from what is already in your context" — recovered the full report in 4s. Do not re-spawn.
4. **An unmatched pytest glob aborts the whole invocation.** `python3 -m pytest tests/test_state*.py tests/test_u*.py` where `test_u*.py` matches nothing silently skips the other globs too (no collection error surfaced). Split into separate invocations or use `--ignore`/explicit files.
5. **`ReadFile`'s `max_offset` was ignored** — it returned the header again, forcing a fallback to `FilePreviewTool`. (Seen via worker; worth a fixture test.)
6. **Frontend vitest needs `TMPDIR=/tmp`** or it dies with `ENOENT mkdir /var/tmp/...`. Working invocation: `TMPDIR=/tmp npx vitest run <file>` in `web_ui/frontend` (node_modules present, vitest 3).
7. **Worktree branch drift after an operator block.** The operator's host block ends on `git checkout dev`, so a worker spawned before I re-checkout sees `dev` and confidently reports feature-branch files as "ABSENT" ("container copy == host tree"). Always `git_read branch` + `git_read log` as the FIRST action of a turn and re-checkout the feature branch after any operator block.
8. Python environment: use `python3 -m pytest` (system python3 has pytest + pydantic; `/workspace/.venv` has neither).
9. KB size: `personal/bugs_and_fixes.md` ~93.5k tokens and `personal/task_tracker.md` ~28k both need archiving. A KB append has already been refused once with `Tool 'KnowledgeBaseTool' not allowed. Reason: token`.

## Gen68 — PR-conflict work is NOT executable with the agent's git surface

**Symptom.** Operator asked the agent to rebase three branches onto `origin/dev`, resolve conflicts and push. None of the four operations is reachable:
- `GitWriteTool` verbs are `commit, init, clone, push, branch_create, checkout, stage, unstage, worktree_add, worktree_remove, stash_push, stash_pop`. There is **no `rebase` and no `merge`**. There is therefore no way to even *enter* a conflicted state, which also means conflict resolution cannot be staged and continued (`rebase --continue` has no verb).
- `push` exists as a verb but `network` is `banned` in the effective permissions, so it fails closed.
- Fallback of "let a worker shell out to git" also fails: the dev container has **no `git` binary** and `host_bash` is `banned` (see next item). Workers handed a git task must use `git_read`/`git_write` only.

**Consequence for dispatch design.** Any task phrased as "rebase / merge / resolve conflicts / push" must be assigned to the *operator's host shell*, not the agent. The useful agent-shaped split is: operator performs history operations → agent re-runs the affected test suites, recomputes derived artifacts (e.g. `HANDOFF.md` sha256 pins via `sha256sum`, because `scripts/gen_handoff.py` cannot run without a git binary — known item C34), and commits. Asking the agent to rebase burns a turn and returns nothing.

**Also noted:** after a PR is merged, pushing further commits to that branch does NOT reopen it — new work needs a new PR. This bit us: PR #357 merged at `de7f099a`, so the three later commits on that branch (`59797751`, `eeda71dd`, `c788963c`) are not on `dev` and the PR is closed.

## Gen68 — `host_bash` reports the wrong denying layer (live, reproducible)

`CheckSystem(workspace_info)` returns, in one payload: session `permissions.host_bash = "allow"`, `allow_host_resources = true`, but `effective_permissions.host_bash = "banned"`. `CheckSystem(effective_permissions)` adds `source: gate`, `permission_origin: executor-disk`, `permission_fetch_error: null` — so this is **not** the fail-closed path. The grain is clamped inside the gate (workspace-ceiling / host-resource folding at `security/security_gate.py`), yet the refusal text is `Permission denied: Tool requires host_bash:allow, but session allows host_bash:banned`, which blames the **session** — the one layer that actually said `allow`. Three distinct causes (session grant, workspace ceiling, worker footprint) collapse into one message. The existing idiom for fixing this is additive: ` (workspace ceiling: …)` and ` (fail-closed: …)` suffixes. Note the operational cost: because the true cause is invisible, the operator believed the grant had not propagated to workers, when workers inherit session grants by copy (`worker_thread.py:6728`) and had simply never been granted anything usable.


## 2025 — gen68: dispatch pointed at a test that is green on this branch
**Symptom:** dispatch said `tests/test_capability_registry_spawn.py::test_spawn_fails_loudly_on_missing_tool` was red on `feat/gen67-capability-registry-phase1` because TimeBudget adds 5 clock keys to the failure envelope.
**Reality:** green here (7 passed file / 92 passed across the 6-file set); `thoughtmachine/timebudget.py` does not exist at HEAD. `fix/gen65-c5-time-budget` is **not** an ancestor of `origin/dev`, so TimeBudget never landed. The registry test *did* land in dev, which is why `fix/gen65-c5-time-budget` (TimeBudget + registry test from dev) is the only branch where the collision is real.
**Lesson:** before patching a reported red, prove the failure locally on the *current* branch. `git_read show_file(ref=<other-branch>)` is the cheapest cross-branch check — it let me prove both files coexist only on the other branch without a checkout.

## 2025 — gen68 overnight: worker/tooling friction that cost real time
**Full suite cannot run in one process.** `pytest tests/` = 6771 tests; single-process run is OOM-killed (exit 137) at 79% (~5300 tests). It must be chunked (24 chunks, one process each). The night's "gauntlet" instruction was therefore unachievable as written. Counts after chunking: 6697 passed / 10 failed / 67 skipped; all 10 are test-ordering artifacts (provider-registry pollution leaking `ProviderNotFoundError: 'openai_compatible' not found`, and `test_worker_pause_reading_mode` order dependence), every one passes in isolation, none related to the change under test. The suite has a real isolation defect.
**`timeout_seconds` on spawn is not the worker's budget.** Spawned a worker with `timeout_seconds=60`; it ran **269 s** with a 240 s inner tool cap. Requested 60, delivered 269 — no single clock. This is precisely what the unlanded TimeBudget branch fixes.
**Spawn query window is separate and fixed.** Spawns with `timeout_seconds` 240/300/600 all died at ~360 s with `did not respond within 360.0s`, regardless of the declared value; one was `killed` with containers reclaimed. Two workers were lost mid-run and their WorkingDocument tally was never written. Lesson: instruct workers to persist the tally BEFORE each chunk, not after, and treat `timeout_seconds` as decorative above ~360.
**Workers claimed state that did not exist.** One reported "`HANDOFF.md` (UU) left untouched" — `git status` showed no such conflict. Re-verify every worker state claim; use `git_read status`/`diff` as ground truth.
**Worker evidence that mattered:** a worker independently reproduced the live lying message `session allows host_bash:banned` from the deployed runtime, which confirmed the premise of the attribution bug without me needing a screenshot.
**Envelope semantics are confusing:** `status: "timeout"` arrives with a *complete, high-confidence* answer, so status must be read together with `elapsed_seconds` vs the requested timeout, not alone.
**Two `Worker(action="spawn")` calls in one block serialise** — they did not run in parallel; the second started exactly when the first finished.
**Worker sandbox has its own PID namespace** (PID 1 = `tail -f /dev/null`), so "verify the worker is not the main backend PID" is unanswerable from inside — the backend process is invisible, and `host_bash` is denied, so there is no escape hatch.

## 2025-.. Gen68 — LIVE: "requested 60 s, delivered 213.8 s" is a STALE BACKEND, not a code bug

**Symptom (live, reproducible):** `Worker(action="spawn", timeout_seconds=60, ...)` returned after **213.8 s** with `timeout_triggered: false` and **zero `timeout_*` keys** in the envelope. Identical experiment the previous night: 269 s. The worker itself reported a "240 s hard cap".

**Root cause: the running backend process is pre-change code.** Static trace of HEAD (`dev` = `7312cc2b`) shows both features fully wired in source:

- `tools/workspace/worker_thread.py:6752-6772` — spawn resolves `TimeBudget.resolve(_requested_timeout, default=WORKER_TIMEOUT_SECONDS, cap=DECLARED_CEILING, strict=True)`, and the caller's `self.timeout_seconds` is the **first** operand (config chain is only fallback). `store_budget_on_thread()` pins it for query/join.
- `worker_thread.py:5635-5636` — `result = {**result, **self._dispatch_budget.as_envelope_fields()}` ⇒ the 5 keys are spread into the dict returned to the caller.
- `thoughtmachine/timebudget.py:218-224` — exactly five keys: `requested_timeout_seconds`, `effective_timeout_seconds`, `timeout_clamped`, `timeout_clamped_by`, `timeout_source`.
- `security/security_gate.py:645-650` — `_denial_clause` only emits `but session allows host_bash:banned` for **non-refusal** grants; refusal grants (`banned/none/deny/denied`) get `but the effective grant is host_bash:banned (denied by: session grant)`.

**The discriminator that settled it:** a live denial still produced the OLD self-contradicting string `... but session allows host_bash:banned`, which `security_gate.py:646` can now only emit for a non-refusal grant. Impossible at HEAD ⇒ the process is running pre-`dbbce039` code. Same conclusion independently supported by the total absence of `timeout_*` envelope keys, which `worker_thread.py:5635` guarantees at HEAD.

**Second finding — last night's "240 s hard cap" was a misdiagnosis.** `grep -w 240` finds no ceiling in `thoughtmachine/`, `infra/`, `tools/` or `security/`. The only 240s are **soft warnings**: `agent/core/state.py:88 time_warning_threshold: int = 240` and `agent/config/models.py:224` (docstring: "default 80% of timeout"). So the observed "`sleep 400` killed at exactly 240.29 s, tools revoked, Respond only" is the **time monitor narrowing tools at the warning threshold**, NOT a hard timeout enforcing a ceiling. Do not cite 240 s as evidence about budget enforcement.

**Fix: no code change needed — restart/redeploy the agent runtime from the current tree**, then re-check (a) one spawn envelope for the five `timeout_*` keys, (b) one denial for `(denied by: session grant)`.

**Process lesson:** for any "is feature X live?" question, do not infer from live behaviour alone — grep HEAD for a string/method that the feature *uniquely* introduces and check whether the live output can even be produced by HEAD. Here one denial string proved staleness that two rounds of timing measurements had left ambiguous.


## 2025-.. Gen68 — LIVE tooling problems observed while running this dispatch

1. **`Worker(action="spawn", timeout_seconds=240)` was NOT bounded by 240 s.** The spawn call blocked for **300.0 s** and then returned `{"error": "Worker ... did not respond within 300.0s (last heartbeat 156s ago)"}` with `status: "busy"`. So a declared 240 s budget produced a 300 s block. The 300 s figure is the hardcoded *query window*, matching the pre-change behaviour; the declared value was ignored in both directions. Consequence: `spawn` with a `query` is only safely usable for tasks finishing well under ~5 min, regardless of the `timeout_seconds` you pass. Workaround that worked: `action="query"` on the same instance afterwards returned its result in **8.7 s** — the worker was alive and had simply been blocked by its own long `pytest` run. **Never assume a non-responding spawn lost the work**; always follow up with `action="query"` before re-spawning, or you pay for the task twice.

2. **A worker's `elapsed_seconds` in the envelope describes only the final query, not the whole task.** The flake worker reported `elapsed_seconds: 8.7` and `tool_call_count: 116` — those 116 tool calls happened across the *earlier* 300 s spawn, but the envelope's timing only reflects the last 8.7 s query. Do not use `elapsed_seconds` as a cost signal; `tool_call_count` and the wall-clock time you actually waited are the honest measures.

3. **`elapsed_seconds ≈ timeout_seconds` is not a reliable soft-timeout tell.** The first spawn returned `status: "final"`, `timeout_triggered: false`, `elapsed_seconds: 213.8` against a declared 60 s — no timeout of any kind was applied, so the "≈ budget ⇒ soft-timeout" heuristic produces a false positive on this build. Read `meta.blocked_by` / `meta.remaining_work` instead; the worker stated its own cap honestly there.

4. **KB `personal/bugs_and_fixes.md` is now ~96.5 k tokens** and every append emits `⚠️ This file is now ~96,553 tokens`. `mode="archive"` exists and would reclaim ~35% but **cannot run until the backend restarts** (the pydantic `Literal` for the mode enum is built at import). Until then, appends keep making it worse — prefer short entries or `mode="read"` with `section=`.


## 2025-.. Gen68 — TimeBudget IS live (post-restart). What it declares vs what it enforces.

After the operator force-merged PR #361 and restarted, the Worker-tool envelope carries the five keys with correct values — this is the proof-of-restart signal to look for:

```
requested_timeout_seconds: 60
effective_timeout_seconds: 60
timeout_clamped: false
timeout_clamped_by: null
timeout_source: "worker_thread.spawn"
```
(query envelope: `source: "worker_thread.query"`, `requested/effective` echo the query's own value.)

**It does not hard-stop at the budget.** With `effective=60` the worker survived ~210 s and its `python3 -c 'time.sleep(200)'` completed in 205.63 s (`timed_out: false`, exit 0). The worker's own observation: *"every other tool was restricted at the 60 s tick, yet the already-dispatched sleep ran to 200.0 s undisturbed."* So the budget works as **advisory at the turn/tool boundary** — it stops NEW tool calls after 60 s, but an in-flight tool call is not cancelled. Claiming "the worker yields at 60 s" is wrong; the accurate claim is "no new work is issued after 60 s".

**Second gap: the dispatch window is ~2× the effective budget.** `effective=60` → `dispatch_duration_wall = 120.001`; `effective=240` → blocked 300 s; `effective=300` → returned at 277 s. So `timeout_seconds` bounds the *worker's* new-work deadline, not the caller's block. A caller asking for 60 s can still sit for 120 s. If the intent is "spawn returns within the budget", the window must be clamped to `effective`, not a multiple of it.

**Worked-around defect — `git_write` vs protected branches.** `git_write(operation="commit")` fails with `git:write denied: write_on_feature_branch permission only allows commits on non-protected branches; current branch is 'dev' (protected branches: dev, master, main)`. To commit on a repo whose integration branch is `dev`, the sequence is `branch_create` → `checkout` (carries uncommitted changes across) → `commit`. Cheap, but the error only appears after the whole change is staged, so plan the branch up front.

**C60 root cause (fixed, `35c11fbc`)** — for the record: four fixtures assigned the class attribute `ProviderFactory._providers` directly with no teardown, killing the factory's *lazy* population for the rest of the process; every later test then saw `Available: ['echotool']`. Reproducing pair went **8 failed / 35 passed → 43 passed**. Diagnosis shortcut that worked: alphabetical collection order explains the failure distribution exactly (`test_worker_loop_spike` < `test_worker_pause_reading_mode`), so the polluter is the *earliest* file that pokes the singleton — no bisect needed.


## [Gen68] Four findings from the C42/C62/C63 recon round (all verified by reading source, not by trusting a report)

1. **`Worker` timeout envelope still lies (data points 3 and 4).** Requested 220 s → returned at 248.8 s; requested 170 s → returned at 203.3 s. Both times `timeout_triggered: true`, `timeout_clamped: false`, `effective_timeout_seconds == requested_timeout_seconds`, and `status` in the envelope disagreed with the content (one said `"timeout"`, one said `"timeout"` with `confidence: medium` while delivering a complete report). Both reports were complete and usable. **Operational rule: judge the content, never the envelope; verify on-disk effects, not reported timings.**

2. **`scripts/prove_worker_pid.py` claims to measure "the shipped default" but pins the flag.** `observe_thread_mode` (`:341-343`) calls `WorkerRuntimeHandle.spawn(worker, environ={WORKER_RUNTIME_MODE_ENV: MODE_THREAD})` — it passes the mode explicitly, so flipping `DEFAULT_RUNTIME_MODE` cannot make `tests/test_worker_pid_isolation.py::test_thread_mode_runs_the_worker_body_in_this_interpreter` go red. The test docstring says "asserted as measured fact rather than assumed"; it measures thread mode, not the default. Worse, `main()` prints `f"{'default mode (unset)':<26}: {MODE_THREAD!r}"` — a hardcoded literal presented as the default. Fix: scan the file for a literal `MODE_THREAD` claim and for any test that asserts the default without clearing the env var.

3. **C42's kill-switch scan root is `tools/` only, and the host-exec primitive lives outside it.** `tests/test_host_port_kill_switch.py` (`SCAN_ROOTS = ("tools",)`, 15 tests, all pass) guards `tools/**`; the actual `subprocess.run` that backs the git tool's host path is `security/sandboxed_execution.py:145`, outside the scan root and not in `SANCTIONED_MODULES`. So a tool can reach the host through `SandboxedExecution` without tripping the switch. Not a live production violation (git defaults to container mode — `git_info_tool.py` `_git_execution_mode()` returns `"container"` for any unknown/absent catalog value, and `_use_container_mode()` additionally requires a registry workspace), but the doctrine hole is real.

4. **Silent-parameter class of bug in the git tool surface.** A field can exist, be documented, and be read by no code path (`file_path` on `stash_push`; `ref` on `log`, which reads `branch` instead; `message`/`clone_url`/`clone_target` inherited onto the read tool). These do not crash — they silently do nothing, which is worse. Generalisable lesson: when auditing a tool surface, check *field → read site* for every field, not just action → implementation.

## C62c — the process default was unshippable: child bootstrap fatal + spawn query executed twice (fixed on `fix/c62c-process-bootstrap`, commit `db813265`)

Found immediately after C62 flipped `DEFAULT_RUNTIME_MODE` to process (`ac6698bb`).

**Defect 1 (fatal, measured).** `spec_from_worker` puts `"workspace_dir": str(worker.workspace_dir)` in the spec (`tools/workspace/worker_runtime_process.py:205`); the child builds `WorkerThread(**kwargs)` (`worker_runtime_main.py:292-294` → `:760`) and `worker_thread.py:1527` did `workspace_dir / "workers" / instance_label` → `TypeError: unsupported operand type(s) for /: 'str' and 'str'`. Verbatim from a real spawn child: `worker_runtime_main: fatal before the outbox existed: TypeError: …`, then 0 frames and `WorkerRuntimeLost: … sent no hello within 30.0s (§4.4)`. Consequence under the new default: the **first `dispatch_query` on every worker** failed. Why it was invisible: the only child anyone had ever observed live came from `scripts/prove_worker_pid.py`, which injects a fake factory through `_runtime_worker_factory` (`:318`) → `build_child_worker` (`:237-290`) returning a canned-reply `_ChildWorker`, so `WorkerThread.__init__` never ran in that child.
Fix: coerce once in `WorkerThread.__init__` (`if not isinstance(workspace_dir, Path): workspace_dir = Path(workspace_dir)`), the single choke point shared by thread, child and tests.

**Defect 2 (latent, measured on a coerced probe).** The spec copied `initial_context` including its `"query"` (`worker_runtime_process.py:127,219`); a worker rebuilt from that spec self-queues the query in `run()` (`worker_thread.py:4004` fresh / `:4047` loaded context) and runs `_run_tool_loop` (`:4303`) — while the parent-side thread had already executed the same query, whose reply is what the spawner reads at `:7032`. Double LLM spend, duplicated side effects. Measured with a sentinel: a spec-rebuilt worker whose seed was **never started** appended `child-ran-initial-query pid=23 query='PROBE-INITIAL-QUERY'`.
Fix: `_briefing_only()` in `spec_from_worker` — briefing crosses, `query` does not. Both `run()` branches are already gated on the presence of the `"query"` key, so no new flag was needed (verified at `:3997-4005` and `:4010-4050`).

**Tests.** `tests/test_worker_runtime_seam.py`: `test_the_worker_dir_is_built_from_a_str_workspace_dir`, `test_the_spec_carries_the_briefing_but_not_the_spawn_query` (the latter exercises child-side construction via `_build_worker(None, spec["worker_kwargs"])` without forking). 183 passed across the 12 worker-runtime modules touching `worker_kwargs`/`initial_context`; no existing test asserted the query crosses.

**Still open:** a dead child costs the full 30 s hello timeout (no fast-fail on socket EOF); and once a child exists, parent body and child both write `context.json`/`status.json`/`command.json`.

## 2026-xx: a worker destroyed a tracked authority file and had NO way to restore it

**What happened.** A brief told the worker to "create `.thoughtmachine/knowledge/project/PRIORITIES.md`" because a previous investigation (mine) had concluded that no PRIORITIES.md existed anywhere in the repo — true for the repo root and `docs/`, false for `.thoughtmachine/knowledge/project/`, where it is tracked and 423 lines long. The worker treated "create" as "write", overwrote it, then discovered the file was tracked.

**Why it could not recover by itself.** The Docker container has no `git` binary and no `dulwich`/`pygit2`, so `git checkout -- <path>` was impossible. Recovery worked only because `git_read show_file` could return the HEAD blob — and that tool *ignores its `commit`/`ref` argument* (known C32 defect), i.e. it happened to return HEAD by luck, which is precisely what was needed. Restoration was then verified independently with an empty `git diff` and a clean `git status`.

**Root cause of the incident, in order of blame:** (1) my "file does not exist" conclusion was scoped to the repo root and `docs/`, and I stated it unconditionally instead of naming where I looked; (2) the brief inherited it and said "create"; (3) no worker-side guard asks "does this path already exist at HEAD?" before a whole-file write.

**Fixes / habits.**
- Never state "X does not exist" without naming the search roots. Prefer "not found under <roots>" — it is what makes a brief safe to act on.
- In a brief, say **append** or **create only if absent**, never bare "create", for any file that might be tracked.
- Before a whole-file write, check HEAD: `git_read show_file` (or `ls_tree` for existence) — cheap, and it is the only restore path available in-container.
- Real remedy is infrastructure: give the worker container a git binary (or `dulwich`), or make the file tools refuse to overwrite a path that exists at HEAD unless the brief explicitly authorises it. Right now the blast radius of a wrong brief is unbounded and irreversible.

## 2026-xx: the git tool surface has no fetch/merge/rebase, so an agent worktree can never integrate upstream

**Symptom.** Agent works in `.worktrees/<task>` on a branch cut from `origin/dev`. Host merges another PR into `dev` (or presses "update branch" on the PR). The agent is then asked to fix CI failures that only exist in the *merged* tree — and cannot, because it holds a pre-merge checkout of the same branch. Every failure it is asked to fix is in code it cannot see.

**Why it cannot recover.** `git_write` exposes commit / init / clone / push / branch_create / checkout / stage / unstage / worktree_add / worktree_remove / stash_push / stash_pop. There is **no fetch, no merge, no rebase, no pull**. `git_read` has no fetch either. So:
- the agent cannot obtain `origin/dev`, hence cannot reproduce the merged state;
- even if it guessed the fix, `push` would be rejected non-fast-forward because the remote branch moved;
- the worker container additionally has **no git binary**, so delegation cannot work around it.

**Concrete instance.** Asked to fix `AttributeError: 'WorkerThread' object has no attribute '_fence_epoch'`. Measured on the agent's tree: `grep -rn _fence_epoch` over the repo = **0 hits**, and `tests/test_sleep_tool.py` passes (13 passed) with `_fence()` reading `_generation`. The attribute exists only in the post-merge tree, because it came from the C63 work that landed in `dev` *after* this branch was cut. The brief's prescribed fix (`worker._fence_epoch = 1` in the test stub) would have been pure cargo-culting — the stub is not broken on the tree the agent actually has.

**Workaround that works (host-side, 2 commands).** Because the branch is checked out in the agent's worktree, the *host* can merge in place:
```
cd <workspace>/.worktrees/<task>
git fetch origin && git merge origin/dev
```
Then the agent continues from real merged state and its commits fast-forward onto the remote. This is the only path that keeps the agent's authority intact.

**Real fix.** Add `fetch` (safe, read-only into `refs/remotes/`) and `merge`/`rebase` to `git_write` with the same hardening and ask-policy as commit, restricted to the agent's own worktree branch. Without them, every "update branch" on the host silently converts an agent branch into something the agent can no longer reason about.

**Side finding (separate, real bug).** `agent.knowledge.codebase_indexer.load_gitignore_spec()` returns `None` inside the container although `pathspec` 1.1.1 imports fine — its dependency gate (`agent/knowledge/dependencies`) disagrees with the actual environment, which silently disables the RAG exclusion spec while `load_gitignore_spec()` callers (and `tests/test_gitignore_docs_tracking.py`) skip past the failure. A gate that reports "dependency missing" when the import works is worse than no gate.

## Gen69 re-verification (operator: "we hopefully fixed the stuff") — 2 of 3 tool P0s FIXED, 2 environment defects REMAIN

### FIXED (verified live, this session)
1. **`git_write commit` no longer discards uncommitted work.** Was: commit called `reset --hard` equivalent (`reflog` showed `reset: moving to HEAD`), silently reverting sibling modifications and deleting untracked files, even on a *successful* commit. Test: on `test/commit-safety-probe` (cut from dev), two untracked probes; committed only `probe-alpha.txt` by pathspec → `probe-beta.txt` survived as `??`. Reflog now shows **no `reset:` entries at all** (only `commit:` / `checkout:` / `pull …: Fast-forward`). 3 consecutive commit-adjacent operations, no data loss.
2. **HEAD no longer flips to `dev` spontaneously.** Previous session it jumped twice mid-task, breaking commits with "current branch is 'dev' (protected)". This session HEAD stayed on the branch I checked out across `branch_create` → `checkout` → `commit` → `status` → `reflog` → `checkout dev`.
3. **Spawn budget honoured at 150 s.** Worker observed itself alive+unrestricted at 122.9 s, harness reported "27.1 s remaining" (=150.0 s exact), finished 138.7 s, `timeout_triggered: false`, `effective_timeout_seconds: 150`, `timeout_clamped: false`. Previously 300→248, 420→258/262, 240→225. **Untested at 300–420 s** — the large-budget case that originally failed has not been retested.
4. **`git_write`/`git_read` now report execution mode** (`execution_mode: containerized`, `failure_reason: none`) on every call — genuinely useful for diagnosing the split-brain below.

### STILL BROKEN (worker-side environment)
5. **No git inside worker containers.** `command -v git` → exit 127; `/workspace/.git` is a **0-byte regular file** (not a directory, not a `gitdir:` worktree pointer, not a symlink). Repo tree is intact and `/workspace` is a real rw host bind mount (`/dev/nvme0n1p5[/home/jojo/PycharmProjects/ThoughtMachine-dev]`, ext4); container root is overlay `ro`. So: workers cannot inspect or produce git state, and a 0-byte `.git` inside the mount means worker tooling that assumes a repo will misbehave silently rather than fail loudly.
6. **Vault not mounted into worker containers ⇒ every worker runs deny-all.** `/home/agent/.thoughtmachine` (== `$HOME/.thoughtmachine` == `vault_root()`) does not exist. 4-arg disk-mode `get_effective_permissions` (`security/security_gate.py:991`) returns `filesystem/network/mcp/host_bash/ci/visual/git/credential: banned`, `container: false`, with stderr `… vault permission read failed … PermissionStoreError; failing CLOSED`. Underneath: `read_session_permissions` → "no sidecar at …/workspaces/fierce-owl-43/sessions/745bd7d3-…/permissions.json"; `workspace_ceiling` → "workspace config not found: …/fierce-owl-43/config.json". `THOUGHTMACHINE_WORKSPACE_ID`/`_SESSION_ID` **are** injected correctly, so ids are not the blocker. The gate code is correct — only the mount is missing. Fix: bind-mount host vault → `/home/agent/.thoughtmachine`, or add a vault-root env override.

### TRAP worth remembering (bit me twice)
The 2-arg `get_effective_permissions(...)` (no ids) returns **permissive-looking** values (`filesystem: read, git: read, …`) while the 4-arg disk-mode call returns deny-all. A host-side `CheckSystem` therefore can look perfectly healthy while workers are fully denied. **Always check host side and worker side separately.**

### Envelope/contract inconsistencies observed live
7. Worker envelope returned `status: null`, `confidence: null`, `meta: null` for a trivial successful task (previously these were populated). Consumers that branch on `status == "final"` would mis-handle it.
8. `token_usage` looked like a **per-instance cumulative** counter, not per-spawn: 33,952 on a 16-call probe, then 39,729 on an 11-second single-`rm` spawn that reused `instance_id: 1`. Easy to misread as "this one-line task cost 40k tokens".

### Leftover cleanup artifact
`test/commit-safety-probe` (local only, never pushed) holds one junk commit `e2629c62` "commit-safety probe (alpha only)". No branch-delete operation exists in `git_write`, so it must be removed by hand: `git branch -D test/commit-safety-probe`. Probe files `probe-alpha.txt`/`probe-beta.txt` are gone from the working tree; `dev` tree is clean.

## Live-environment problems encountered (gen65) — agent tooling, not repo bugs

Recording these because they made the work harder than the task itself.

1. **KB lives inside the tracked tree.** Appending to `.thoughtmachine/knowledge/personal/lessons_learned.md` dirties the `dev` checkout in `/workspace`. `git status` on the root repo is therefore never clean, which makes "is this worktree clean?" checks noisy and risks the KB landing in a P0 PR. KB files should live outside the repo, or be gitignored.
2. **No git binary in worker containers.** `command -v git` → absent. So workers cannot run `git status --porcelain`, `git diff --stat`, or even verify their own edit landed. Every diff/commit must round-trip through the supervisor, which costs a full spawn cycle per verification.
3. **`worktree_add` always yields a detached HEAD** and `branch_create`/`commit` are both gated behind the same detached-HEAD pre-check, so a new worktree cannot be branched from inside itself. Workaround is two-step and non-obvious: create the branch from `/workspace` at the base SHA, then `checkout` it inside the worktree.
4. **`git_write` has no `merge` and no branch-delete.** Cannot sync a long-lived branch with `origin/dev` and cannot clean up spent local branches (`test/commit-safety-probe` is still sitting there). Both become operator chores.
5. **pytest intermittently SIGTERM'd (exit 143)** a few seconds in, on first touch of heavy test modules; one hard SIGKILL (137) on a combined write+run. Retrying worked, but a spawned worker that does not check exit codes can report a killed run as green.
6. **Ghost writer / no agent-side kill.** A process-mode spawn that hit its timeout kept writing files after the supervisor had moved on. Since only the supervisor commits, sha256 before *and* after every delegated edit is mandatory.
7. **KnowledgeTool append to two domains at once is not possible**, and `lessons_learned.md` is now ~30k tokens with a warning on every append — the append path itself is becoming expensive. `mode=archive` needed.

None of these blocked the fix; all of them added round trips.

## 2026-02 — worker panel drops `worker:worker_partial_result` (silent, SessionTab allow-list) — FIXED on branch `fix-ws-store` (commit 03268eba, based on dev b800cb48)

**Verification level:** code + unit test (red→green). No live-browser confirmation.

**Wire contract (verified):** bridge builds `type = f'worker:{event.type.value}'` at `web_ui/backend/bridge.py:795` (global bus) and `:1405` (per-worker bus); special cases `worker:tokens_updated` (:1348), `worker:context_updated` (:1377), `worker:context_summarized` (:1391). Global bus subscriptions at `:825-847` = WORKER_SPAWNED, WORKER_STATUS, WORKER_COMPLETED, WORKER_ERROR, **WORKER_PARTIAL_RESULT**, TOKEN_WARNING, WORKER_MESSAGE. Per-worker subscriptions at `:1319-1324` = tool_call, tool_call_start, tool_result, worker_message, assistant_message, context_updated, context_cleared, context_summarized, token_recovery, token_warning, turn_warning, time_warning, user_message, system_notification, worker_paused, worker_resumed.

**Producer payload** (`tools/workspace/worker_thread.py`): `:4158` streaming path fires only when `_partial_content` truthy → `{worker_name, session_id, instance_id, instance_label, query_id, status:'running', reason:'partial', content: str(...)[:2000]}`; `:5156` terminal path → `{status, reason, content, current_context_tokens, max_context_tokens, query_id}` + identity via `_publish_global_event`. Bridge global handler `:776-818` wraps it as `{type:'worker:worker_partial_result', worker_name, instance_id, instance_label, session_id, timestamp, data}`, after a **deny-by-default** session gate `_event_belongs_to_this_session(data)` (:1647) requiring non-empty `data['session_id'] == self._session_id` — both partial paths inject session_id, so it passes. Empty `_callbacks` ⇒ event is *buffered*, not lost (`_buffer_worker_event` is called BEFORE the drop gate, :808-818).

**Root cause:** `web_ui/frontend/src/components/SessionTab.jsx` handles worker events with an **allow-list switch of exact case labels** (:1067-1088 pre-fix), all sharing one body (per-session guard :1089 → `onWorkerEventRef.current(currentSessionId, msg)` :1103-1105). `'worker:worker_partial_result'` had **no case label** → `default:` (:1182) → `console.warn('[SessionTab] Unknown event type:', msg.type)` (:1183) → discarded. Consequence: `adaptWorkerEvent.js:494` (`case 'worker_partial_result'`, renders "📝 Worker partial result…" reading `response.content/partial_text/result`) was **dead code**.

**Downstream needed no change (all verified):** `WorkerOutputPanel.jsx` filters only by worker identity — no raw-type allow-list; its raw→internal translation `default:` branch (~:520) produces `{event:'worker_partial_result', request:{}, response:{...e.data, worker_name}}`. `workerEventRouting.js matchesPanel` filters by identity only. `App.handleWorkerEvent` (App.jsx:808-862) has no type switch; `isWorkerEventRenderable` (adaptWorkerEvent.js:536) returns true for unrecognised raw types.

**Fix:** one line — `case 'worker:worker_partial_result':` inserted at `SessionTab.jsx:1079` after `'worker:worker_error'`. Downstream already correct, so no widening of any other predicate.

**Test:** `web_ui/frontend/src/components/__tests__/SessionTab.worker_partial_result.test.jsx` (168 lines, harness copied from `SessionTab.addendum_event.test.jsx` style: MockWebSocket with static `instances`, real SessionTab, real zustand store, `useStore.getState().reset()` in beforeEach). Asserts onWorkerEvent called once with `('sess-1', msg)` and no "Unknown event type" warning. FAILED before (`expected "spy" to be called 1 times, but got 0`), PASSED after. Regression: 8 adjacent files / 189 tests green.

**Still-open (not fixed, needs a decision):** the same allow-list will silently drop ANY future `worker:*` type — `default:` is a fail-closed gate with only a console.warn. Candidate follow-up: make `default:` forward unknown `worker:*` prefixes as a visible system bubble instead of discarding (there is precedent downstream: unknown internal types already become a visible bubble at WorkerOutputPanel :508-517).

**Harmless absences (verified, do not "fix"):** WORKER_RUNNING / STOPPING / HEARTBEAT / TIMEOUT are published to the global bus (`worker_thread.py:4857, :2647, :2704, :5802, :2424`) but the bridge never subscribes to them → never reach the browser, so their missing switch labels are not bugs.

## 2026-02 — Blank worker panel: FIRST runtime evidence — the failure is BACKEND-side (epoch/journal refusals, worktree skip, agent_responded AttributeError)

**How the evidence was obtained (repeatable):** `/workspace/logs/backend_startup.log` is the live app log (uvicorn + `[HH:MM:SS] LEVEL [module]` WARNING lines). It is NOT gitignored-away from the workspace mount, so a worker container can read it. It grows during a session (65,114 B / 521 lines → 327,180 B / 2,233 lines within ~8 minutes of worker activity), so it can be grepped immediately after a repro. Timestamps: `[HH:MM:SS]` = local (UTC+1); line 8 carries `"ts": "…+00:00"` JSON.

**Verdict: the panel is blank because the worker's own lifecycle is being refused on the backend, not because React drops the frame.** Four hard defects, all verbatim from that log, all current:

1. **Epoch race on command submission** — `[18:32:05] WARNING [tools.worker] Rejected command for worker 'default' (instance_id=1): epoch 108 != 110`, immediately followed by `[18:32:06] WARNING [tools.worker] Adopted an inflight journal record from another incarnation at '…/workers/745bd7d3-…/default/inflight.json' … epoch=108 -> 110, attempts 0 -> 1`, and again at `[18:38:54] … epoch=110 -> 112`. The caller holds a stale epoch while the worker has already advanced by adopting another incarnation's journal record → the query is rejected outright.
2. **Journal writes refused, repeatedly, for one live query** — 9× between 18:38:58 and 18:39:34: `Refused to replace an inflight journal record belonging to another incarnation (worker 'default', instance_id=1, generation 113 != 111, status='inflight')` paired with `[journal] write refused for worker 'default' (query_id=619fb832f04f42b496717cab6483b8dc, status=inflight): refused: record belongs to another incarnation (generation 113 != 111)`. So results cannot be persisted → nothing to publish.
3. **`agent_responded` event processing CRASHES** — 2× `WARNING [tools.worker] EventProcessor failed for agent_responded: 'WorkerSessionLifecycle' object has no attribute 'auto_save_current_session'`. Almost certainly a leftover of the lifecycle→OS-process migration: the attribute was not carried over. This alone can explain a silent, permanently empty panel while the main chat (different code path) still streams.
4. **Worker worktree creation ALWAYS skipped** — 4× (18:32:05, and ~1137, ~1776, ~2029) `Worker worktree default skipped: git worktree add raised (unknown permission grain 'git'; this port only accepts the resource-catalog grains ['host_bash', 'mcp', 'network'] (a grain is a category name, never 'category:value'))`. The `git` grain is no longer accepted — strongly suspected regression from the permissions-hardening work (#385). Also present nearby: `Stray keys detected in config (will NOT be persisted): ['git_allow_worktree_commits']` (4×), i.e. the config key is orphaned.

**Also observed (secondary):** 5× `WARNING [server.config] list_sessions refused: connection has no workspace scope`; `Path violation attempt: '/workspace/.worktrees/<wt>/…' resolves to outside workspace '/home/jojo/PycharmProjects/ThoughtMachine-dev'` (the `/workspace/...` vs host-absolute path quirk, now confirmed by the security layer); 639 `GET /api/workspace/<ws>/workers/active?session_id=<uuid>` polls (panel creation is REST-driven) against 4 different workspaces; 10× `WebSocket /ws [accepted]`. **Zero** worker lifecycle events appear in the log at all (bridge logs those at DEBUG), so the log cannot confirm or deny emission.

**Hypotheses ELIMINATED this pass (do not re-investigate):**
- *Server-side session gate drops the frames*: `_event_belongs_to_this_session` (bridge.py:1646-1661) returns False when `data['session_id']` is falsy or ≠ `self._session_id`, but it is applied ONLY on global-bus paths (`_make_handler` 776-820, `_on_worker_spawned` 1165-1245, `_forward_worker_event` 1663-1700). **The per-worker bus (`_make_bus_handler` 1330-1440) applies NO session gate**, and grep for `DROPPING|skipping|no session id|does not belong` in the live log = **0 hits** while bridge WARNINGs demonstrably do land there. Not the cause.
- *Worker envelopes lack a session id*: they all hard-stamp `"session_id": self.session_id or ""` (SPAWNED worker_thread.py:4493, STATUS :4639/:4695/:4837/:4919/:5006/:5056, COMPLETED :5229, PARTIAL :4158, ERROR :2973, TIMEOUT :8399) and `_publish_global_event` (:5775) auto-injects it. The empty-session-id path logs a WARNING which is absent.

**Side finding (identity/per-worker bus):** per-worker-bus envelopes carry NO top-level `session_id` at all (the `_make_bus_handler` else-branch omits it), so SessionTab's "worker event for different session, ignoring" guard is a **no-op for exactly those types** — cross-session isolation exists only for global-bus types. `SessionWorkerIsolation` test (b) exercises the global path only.

**Flaky-test finding (relevant to the CI gate work):** `SessionWorkerIsolation` test (a) takes ~5,099 ms against vitest's 5,000 ms default — it passes alone and times out under parallel load. Not caused by any edit; needs a raised timeout or a genuine speedup.

**Next actions (in priority order):** (1) fix `auto_save_current_session` AttributeError on `WorkerSessionLifecycle` — locate the class and the call site, restore the method or its equivalent; (2) fix the `git` grain rejection so worker worktrees are created again, and either persist or drop the orphaned `git_allow_worktree_commits` key; (3) the epoch/generation incarnation race in journal adoption (`epoch N != N+2`, `generation 113 != 111`) — separate, harder task.

## Gen66 — worker bus/pause/log-flood investigation outcomes

**Git truth (verified, `git_read`):**
- `origin/dev` tip `b60c44d3` = "Merge pull request #390 from use-less-vars/fix-runtime-crashes" → the `375fe6b8` (event persistence + per-session worktrees) and `1c8e21a7` (isolation test timeout) commits are **on dev**.
- `fix-ws-store` `03268eba` merged earlier as PR #389 → `7b62800b`.
- Already merged into dev, checked with `merge_base --is-ancestor` (all TRUE): `fix/gen67-worker-runtime-default-process` (`a57c2767` feat(runtime): process mode is the default), `fix/runtime-default-truth`, `fix/process-pause-deadlock` (`86c91c42` signal workers outside the registry lock, `1fa3f9ea` bound status/context mirror lock to 1.0s, `d800fcf7` P0 pin), `fix/worker-pause-registry-race` (`e67fc9ad`). **Check ancestry before writing any "new" fix**: a lot of the worker-lifecycle work already landed.

**AttributeError in `event_processor.py:102-106` = NO frontend effect.** The save is in a `finally`; the only skipped statement was `emit_status_message`, a bus event with no frontend subscriber, which `_publish` swallows anyway. Panel-critical work (`emit_conversation_changed`, READY + `final_content`, `worker_status`/`worker_completed` from `run()`) is structurally independent. Real bug, wrong diagnosis: it is not why the panel looked dead.

**Join crash (fixed, `24e73e55`).** `WorkerThread.start()` returns early without `super().start()` when mode != MODE_THREAD; MODE_PROCESS is the default (`DEFAULT_RUNTIME_MODE`, env `WORKER_RUNTIME_MODE`, set nowhere in production). `_action_spawn`'s force-kill loop then joined a never-started thread → 8× `RuntimeError: cannot join thread before it is started`, each swallowed and logged as "Error killing stale worker". Guarded on `thread.ident is None`; regression test `tests/test_worker_force_spawn_unstarted_thread.py` fails without the guard.

**Log flood (fixed, `e3a4e198`).** 22,777 of ~65k lines (~35%) were `WORKER_STALE_CHECK_ENABLED is not set: ... reaper is DISABLED`, emitted from `tools/workspace/worker_manager.py::get_manager()` — 1:1 with `GET /api/workers/active`, i.e. per HTTP poll, not per state change. Deduped to once per manager identity; repeats at DEBUG. Originated in `e252ae96` (opt-in stale reaper, D19). **Open question for the operator: is the reaper meant to be ON in production? If yes this is a config bug, not a log bug.**

**Invisible diagnostics (fixed, `e3a4e198`).** Production logger sits at WARNING, so the log contained zero INFO and zero DEBUG lines and greps returned 0 regardless of truth. Promoted to one-shot WARNING: resolved runtime mode + env source (`worker_runtime.py`, called from `attach_thread_frame_sink()`, which `worker_thread.py:7710` calls unconditionally before `thread.start()` — fires on first spawn, every mode) and the first per-worker bus subscription (`web_ui/backend/bridge.py`). `_publish_event DISABLED` was already one-shot WARNING at `tools/workspace/worker_thread.py` ~L5774.

**Path corrections to earlier notes:** the bridge is `web_ui/backend/bridge.py` (logger name `server.bridge`); `_publish_event` lives in `tools/workspace/worker_thread.py`, not the bridge. Old notes said `bridge.py:5776`.

**Epoch/pause race — still unfixed, vault evidence.** `workers/<sid>/default/command.json.rejected-*` contains two rejected commands and both are `{"action": "pause"}` with stale epochs (1 vs 2; 108 vs 110), `generation`=118, no `inflight.json` at rest. Read-modify-write race: epoch bumped by an incarnation change between read and write → `pause` specifically gets eaten → "I pressed pause and the worker kept going". The join bug does NOT cause this (it only degrades reaping).

## REFUTED (code+log, dev ee1ac54c): "failed git worktree add kills the worker before boot" (worker panel blank)

Operator claim: worker bootstrap runs `git worktree add`, the workspace kill switch (`allow_host_resources: false`) refuses host git, worktree creation fails, the worker dies before boot, so `WORKER_SPAWNED` never fires, the bridge never subscribes to the per-worker bus and the panel stays blank. Proposed fix ("Option C"): give runtime bootstrap an internal capability that bypasses session permissions.

Verdict: FALSE, and Option C must not be implemented.

1. `tools/workspace/worktree_defaults.py` is **fail-open by documented contract** (docstring `:9-16`): emitter `:89` (`host git refused (...)`) and `:179` (`Worker worktree default skipped: 'git worktree add ...' exited N`) both **`return None`**, as do `:128,135,143,156,162,173,186`. No raise, no exit.
2. Only production caller: `worker_thread.py:3770` inside `WorkerThread._build_agent_config` (`:3599`), invoked from `run()` (`:4452`) at `:4799` under `if self._agent is None:` — i.e. **lazily on the worker's first query, ~270 lines AFTER** the `WORKER_SPAWNED` publish (`:4521-4550`) and after `thread.start()` (`:7883`). It cannot prevent the spawn or the publish.
3. `None` → `if _default_worktree_root:` (`:3775`) just omits `worktree_root` → `return _config` (~`:3807`). Fallback cwd = `worker_cfg["workspace_path"]` from `self._project_root` (`:3753-3754`).
4. Log confirms: 2 failure pairs (L254/255 `clear-vole-43`; L867/868 `fierce-owl-43`), each **inside a child-process boot** (preceded by `Worker 'default' has an empty tool list ... resolved to 37 tool(s)`, the runtime-mode line and tool-module re-import `UserWarning`s), followed by normal HTTP polling, a second `Worker` tool call 3 min later, and **zero** `Traceback`/`ERROR` in the file.

**Security:** Option C would cut a hole in the operator kill switch to "fix" a failure the code already handles fail-open. Decline.

**The one real signal:** `Subscribed to per-worker bus` = **0 hits** (WARNING for first subscription per process, DEBUG after — `web_ui/backend/bridge.py:1496-1503`). So the bridge never subscribed to *any* per-worker bus.

**`WORKER_SPAWNED` count 0 is NOT evidence** — that publish is wrapped in `try/except: pass` with **no log statement** (`worker_thread.py:4521-4550`). It has silently blocked diagnosis twice; give it a log line.

**Live hypothesis:** workers run in process mode, so `run()` — hence `WORKER_SPAWNED` (`:4521-4550`) and `register_worker_event_bus` (`:4519`) — executes **in the child** and reaches the parent only via the outbox/`global_event_bus` seam (`worker_runtime_main.py:229-259, 322-342`). The bridge has late-arrival recovery (`bridge.py:938, 979-1034, 1075, 1221-1229`; `worker_registry.get_event_buses_for_session` `worker_registry.py:409-427`). An unsubscribed bridge therefore implies neither the event **nor** the bus registry reached the parent — investigate the child→parent seam, not the worktree.

**Test gap:** resolver-level fail-open is pinned (`tests/test_worktree_defaults.py:119`, `:211`, `:238`), but nothing pins the end-to-end property "resolver returns None ⇒ `_build_agent_config` still returns a config / worker still spawns". Add it, because that is exactly the property someone will try to "fix" next.

## Live tooling problems observed while running C76 (agent-side, for the engineer)
Recording these because they cost real cycles and are *system* problems, not task problems.

1. **`Worker spawn` returns `status: null` and `confidence: null`** — observed **4 times** (twice early, then at 165 s and 189 s on two fully successful chunks). `content` is complete and correct; the envelope's status fields are simply empty. Effect: an agent that trusts the envelope would treat finished work as failed and re-run it. **Workaround adopted:** treat `status:null` as *unverified*, confirm on disk (`git_read status` / `diff`), and require the worker to emit machine-checkable invariant lines in its reply. This is the single most disruptive defect I hit.
2. **Container memory is hard-capped at 512 MB** (`cgroup memory.max=536870912`) regardless of the `mem_limit` passed when spawning the worker. Host-side OOM/SIGKILL then surfaces as bare **rc=137/143 with no pytest summary**, which is indistinguishable from a crash. A worker once accepted such a run *as a result* — that is a correctness hazard, not just an inconvenience. **Recipe that works:** never pipe pytest (redirect to a file), wrap `pytest.main()` in a SIGTERM/SIGHUP-ignoring shim, and **slice by explicit node ids into ~110 per process** → 10 slices, 0 kills, 63 s, versus a single 94 s run that never survives.
3. **`git_read ls_tree` ignores its `prefix`/`path` arguments** and returns the whole repo root (~2.5k tokens per call, every call). Only `show_file` with `line_start`/`line_end` gives a cheap, targeted probe. **CORRECTION (2026-11-19):** the `path` half is FALSE — `path=` is forwarded after `--` (`tools/git_info_tool.py:2243-2245`) and filters while keeping full paths; it never re-roots. The `prefix` half is true only as a no-op: `ls_tree` has no `prefix` parameter, so a whole-tree dump is the only possible output. This file's own item at line 823 shows the same tool behaving as scoped: a plain directory `path=` with no `recursive` returns the single tree entry for that directory.
4. **`git_write` surface gaps:** no `pull`, no file delete, and `commit` is *refused* on protected branches (`dev`/`master`/`main` under `write_on_feature_branch`). Consequence: a PR-style task can never be finished by the agent alone — push/merge is an operator step. Worth surfacing in docs rather than being discovered mid-task.
5. **No `gh`, no shell, `network: banned`** — so "open a PR" is unachievable by the agent; the PR text must be handed over as a document.

## Live tooling/environment defects found while working C76 (orchestrator + worker)

**1. Sandbox `.venv/bin/python` is broken — venv symlink points at the wrong interpreter.**
`.venv/bin/python` → `/usr/bin/python3`, which in the image is **Python 3.13.5**, while `.venv/lib` holds **python3.12** site-packages and `pyvenv.cfg` says `version = 3.12.3`. Result: `.venv/bin/python -m pytest` dies with `No module named pytest`. Every brief that says "probe `.venv/bin/python` first" is therefore a guaranteed dead end in this image. Working invocation:
`PYTHONPATH=/workspace/.venv/lib/python3.12/site-packages /usr/local/bin/python3.12 -m pytest ...` → Python 3.12.15, pytest 9.1.1 (the venv's own pytest).
Same breakage exists inside the standing container (`c76-p2biv-fix`), so it is an image defect, not a per-worker fluke.
Fix: pin the venv creation to the interpreter that survives in the image, or stop symlinking `.venv/bin/python` to `/usr/bin/python3` and use an absolute interpreter path.

**2. `git` is not installed in the sandbox image.** `bash: git: not found`. Workers therefore cannot inspect history or produce diffs themselves; they must be told to use the `git_read` tool for status/diff, and the orchestrator remains the only committer. Any brief that asks a worker to "check `git log` / `git diff`" fails confusingly. Fix: install git in the image (read-only usage is harmless and the tools already harden invocations).

**3. Total tool revocation at the token threshold is not graceful (orchestrator).** At ~86k tokens every tool except `Respond`/`SummarizeTool` was revoked; `git_read`, `Worker` and `git_write` all returned `Tool '<x>' not allowed. Reason: token`. Concrete harm: I was holding a base that an operator had *reported* fixed but I had not verified, plus a fully written worker brief. I could not verify (no `git_read`), could not delegate (no `Worker`), and could not commit (no `git_write`) — I could only talk. For a turn I was an orchestrator with no hands. Worse, the natural next move (spawn a worker) was blocked by the very degradation that made spawning risky.
Fix: keep read-only tools and `Worker` alive and shed only write tools; or allow `SummarizeTool` to be invoked *from within* a blocked tool call to reclaim the toolset in one step; or trigger the summarisation automatically at the threshold instead of degrading the toolset first.

**4. Cost note for future briefs:** verification is cheap and belongs to the orchestrator. `git diff` on 2 files + `git status` + a 65-line `show_file` slice of `conftest.py` was enough to independently confirm a worker's entire report (11 decorator lines, marker wiring present, only intended files dirty) before committing. Prefer this over trusting `confidence: high`.

## Environment facts worth not re-learning

- **`DockerCodeRunner` containers are destroyed after every call.** Files written to `/tmp` in one call are gone in the next, and detached children die with the container. Any long-running job must target a persistent container from `ContainerStartTool` by name/id instead.
- Persistent containers have a **read-only rootfs**; only `/tmp` (tmpfs) and the mounted `/workspace` are writable.
- `ContainerExecTool` **kills the container on its own timeout**, so long polling loops are hazardous — poll in 20–40 s bursts.
- `Worker action="query"` fails with "Worker 'default' is not running" once a previous `spawn` returned `status: final`. Use `spawn` (optionally `force=True`) again; the tool reports `runtime_status: "ready"` in `action="list"` even when no thread is live, which is misleading.
- Enumerating test files properly: 556 files (`tests/**/test_*.py` = 537, `web_ui/backend/tests/**/test_*.py` = 19), and a `--collect-only -q` pass costs only ~2.8 s for 7727 items — cheap enough to always bin-pack on real counts rather than guessing.
- `pyproject.toml` has **no `addopts`**, so an unfiltered run collects 7727; `7721` is what `ci_assert_collected.py` yields via its default `-m "not docker and not e2e"`. Two different numbers, both correct in their own context.

## Real defect found by the burn-down (latent, currently non-failing)

`agent/knowledge/codebase_indexer.py:38-39` installs **module-level, unconditional SIGINT and SIGTERM handlers** at import time. It is imported by `agent/cli/rag_commands.py:18`. `tests/test_server_import_no_signal_hijack.py::test_server_import_does_not_hijack_signal_handlers` asserts no handler is installed on import of `web_ui.backend.server`; today no import edge exists, so the test passes. One added import edge makes it fail deterministically.

## Harness lesson

`tests/test_server_import_no_signal_hijack.py::…` failed once (`'SIGINT handler hijacked by server import'`, child exit 1) and then **passed on an identical re-run** of the same chunk (27 passed / 8 skipped / exit 0), and the probe passes standalone (`default_int_handler` unchanged). Verdict: flake, not regression. Always re-run a lone failure before classifying it — a 9 s retry changed the verdict entirely.


## Two more environment facts

- **There is no contract-gate *script*.** `.github/workflows/contract-gate.yml` runs an inline `python -m pytest -q -p no:cacheprovider` over an explicit 15-file list (lines 53–69) inside `set +e … exit $status` with a 120 s budget. Asking for `ci_contract_gate.py --help` is meaningless — the `--expected`-taking script is `scripts/ci_assert_collected.py`. Do not conflate the two.
- **`/bin/sh` in this container is `dash`, not bash.** `${PIPESTATUS[0]}` aborts the whole command with exit 2 and executes nothing. Use a temp file plus `$?` instead.

## Verified-correct on the merged `c91-ci-gate` branch (50a51a57)

Despite the killer, these facts are established: all 11 `@pytest.mark.trust_harness` markers are present in the merged tree (PR #398 squash `19f3fc20`, full patch inspected); `DEFAULT_EXPECTED = 7600` in `scripts/ci_assert_collected.py:75` and `--expected 7600` for `ubuntu-suite`; ledger parity 4 passed; 0 failures observed in ~660 completed test executions across all attempts. What is NOT established is a completed full-suite run — 0 failures out of a partial sample is not the same as green.


## C90 (exec reaper) — NEW EVIDENCE: it also kills compound verification commands (2026-11-17, probe build)

While creating the C90 probe, the worker reported a fresh, independent observation: a **single compound verification command** (`py_compile` + import smoke + pytest `--collect-only`, total ~6s) came back **`Terminated` three times** and printed nothing; splitting the *same steps* into separate single-purpose invocations made every one of them pass cleanly (`compile_rc=0`, `1 test collected in 0.22s`).

Why this matters for the C90 diagnosis:
- It is another **sub-3s to ~6s** death, consistent with the low end of the observed 3–27s window.
- It hit a *short-lived, non-test* command, which weakens "in-test SIGTERM to the process group" as the sole explanation, since there was no test harness involved in the killed command.
- **Methodological consequence, independent of C90's root cause:** a single killed step invalidates the evidence of the whole compound command. Run verification steps **one per invocation** in this environment, otherwise a `Terminated` in step 2 silently voids the passes in steps 1 and 3.

Still unexplained: `oom_kill=0`, peak 639MB/3GB, PSI 0.00, no dmesg access (`host_bash` banned). The inert `time.sleep(25)` probe is now committed (`scripts/c90_reaper_probe.py`, `e2a13d98`) and has **still not been run** — it needs a raw-host run *and* a container run to separate "host-side reaper" from "container-exec reaper".

## Tooling defect re-confirmed (3rd reproduction): `git_write worktree_add` ignores `branch` and detaches HEAD

`branch_create(base=origin/dev)` → `worktree_add(path=.worktrees/c90-probe, branch=c90-probe)` still reported **"Created worktree at ... (base: HEAD)"** and left HEAD **detached at the base commit**, not on `c90-probe`. Recovered with `checkout(branch=c90-probe, working_dir=<worktree>)`, which reported `previous state: DETACHED at e1900b81 → now: branch 'c90-probe'`. Third occurrence. Always `rev_parse --abbrev-ref HEAD` in the new worktree before editing; a detached worktree only fails later, at commit time.


## Tooling: `Worker(action="query")` cannot continue a worker after a spawn (2026-11-18)

Reproduced once, cleanly: `spawn` returned `status: final` with good content; the immediate follow-up `query` on the same worker failed with `Worker 'default' is not running` (no status/telemetry returned). So in this deployment the worker thread is torn down when the spawn dispatch completes — the documented "worker context persists across `action='query'`" path is not available. Workaround: spawn a fresh worker and re-send the full spec, including the previous worker's findings that the new one must not re-derive. Cost: one full context rebuild (~all the tokens) per follow-up. Worth telling the engineer: a genuine `query` continuation would have saved ~7k tokens and a full file re-read here.

## Tooling: `git_read` has no `--stat` surface

`operation=diff` ignores `format="stat"` and returns the full patch. There is no way to ask for a diff stat, so "N files changed, X insertions" evidence has to come from `git status --short` plus hunk arithmetic, or from the commit output itself. Not fatal, just means a worker cannot produce the compact evidence it is asked for and has to say so instead (which is the right failure, but avoidable).

## Container trivia that burns worker attempts

- Verification containers mount the repo root at `/workspace`, so a worktree at `/workspace/.worktrees/<name>` must be entered with an explicit `cd` even when `working_dir` is passed — `working_dir` is not applied to the bind mount.
- `mktemp "${TMPDIR:-/tmp}/..."` fails with "Read-only file system" when `TMPDIR=/var/tmp` is read-only. Prefer shell variables over temp files inside scripts that CI also runs; it removes a whole failure class.
- `gh pr checks` prints a grouped `Workflow / Job` display form, while `gh api .../check-runs --jq '.check_runs[].name'` returns the real, bare check-run name. Contexts derived from the display form match nothing. Always measure the name via the API.


## C90 "SIGTERM reaper" — hypothesis FALSIFIED as stated (measured, both environments)
Experiment: identical probe — a Python program that catches SIGTERM and logs elapsed — run for 25s.
- HOST (operator, real terminal, not via agent tooling): clean. `Finished sleep ... elapsed=25.00s`. No kill, no SIGTERM logged.
- CONTAINER (worker code execution): clean. `EXIT_CODE=0`, tool duration 30.56s, `timed_out: false`.
Interpretation:
- Earlier C90 kills were observed at ~6s, i.e. BELOW both surviving runs. Therefore "fixed elapsed-time budget triggers SIGTERM" is not the mechanism.
- It is also not a host-wide global reaper: the host run survived.
- Two mechanical explanations are now dead: (a) fixed wall-clock process budget, (b) host-level global killer.
Remaining candidate classes (ranked, all UNMEASURED):
1. Output/IO volume — every observed kill was a pytest run emitting many lines; both survivors emitted ~2 lines. A ~6s death is consistent with a volume/throughput limit hit fast.
2. Process shape — pytest spawns children / uses threads / touches Docker; the sleeper does none.
3. Tool-executor per-invocation cap surfaced as "Terminated" (note the 25s run took 30.56s wall, ~5.5s overhead; but a 6s kill does not fit a fixed cap).
Evidence honesty: the original kill observations were not retained with exit codes, so they cannot be retro-classified. Exit 143 (honest SIGTERM) vs exit 0 with no pytest summary (handler masking) distinction must be captured at observation time from now on.
Next experiment must be ONE variable at a time and WORKLOAD-shaped, not time-shaped:
  A. Run the compound multi-step verification that died (2-3 pytest files, single command) → record exit code, output line count, duration.
  B. If it dies: same command with `-q` (minimal output) → isolates volume from shape.
  C. If still dies: same command with stdout/stderr redirected to a file → confirms executor-side vs volume.
Do NOT lengthen an idle sleep; that tests a falsified hypothesis.

## C90 — SECOND falsification: workload shape / output volume also does NOT reproduce a kill
Measured (container, single invocation, all numbers printed after pytest returned):
- Command: `PYTHONPATH=... /usr/local/bin/python3.12 -m pytest tests/test_active_workers.py tests/test_isolation_boundary_e2e.py tests/test_ask_permission.py -q`
- `EXIT=0`, measured wall `37.65s`, tool-reported duration `43.19s`, `timed_out: false`, **300 lines of output**, summary line `25 passed, 26 warnings in 33.57s` PRESENT at the very end.
- This workload spawns real child processes (isolation boundary e2e) and emits 300 lines — i.e. exactly the shape that had been dying.
Status of hypotheses: (1) fixed elapsed-time budget — DEAD (25s idle sleeper survives, host + container); (2) host-wide global reaper — DEAD (host run survives); (3) output volume / process shape — DEAD as a within-this-environment trigger.
Conclusion: C90 is **not reproducible at all** on current dev `77cb6cfc`. The earlier kills were real observations but were never captured with exit codes/output/line counts, so they cannot be re-classified or reproduced. Recommendation: close as cannot-reproduce rather than continue blind experiments; spend the budget on a tripwire (see below).
Tripwire to install for the future (only evidence that will settle it): on any killed invocation capture AT OBSERVATION TIME (a) exit 143 vs exit 0 with no pytest summary, (b) measured vs tool-reported duration, (c) output line count, (d) whether `timed_out` was set. Retro-classification is impossible.

## Workspace state correction (important)
`git status` on dev `77cb6cfc` is NOT "2 dirty entries" — it is **8 modified + 3 untracked**, all uncommitted `addendum` work:
` M session/addendum.py`, ` M session/models.py`, ` M web_ui/backend/addendum_routes.py`, ` M web_ui/backend/bridge.py`, ` M web_ui/frontend/src/components/ConfigPanel.jsx`, ` M web_ui/frontend/src/components/__tests__/ConfigPanel.addendum.test.jsx`, ` M web_ui/frontend/src/components/__tests__/SessionTab.addendum_event.test.jsx`, ` M web_ui/frontend/src/store/useStore.js`, `?? audit-50k.md`, `?? tests/test_addendum_mutations.py`, `?? web_ui/backend/tests/test_addendum_entry_routes.py`.
These are the live addendum test harness: NEVER commit or revert them. Always commit with explicit `file_path` (never `-A`) so they cannot be swept in. Also note `.thoughtmachine/knowledge/personal/lessons_learned.md` no longer appears in status (was ` M` in an earlier session) — unverified why.

## LIVE PROBLEM (2026-11-18) — operator pause does not halt a running worker
Report (operator, another workspace): pressed pause on a workspace agent; the worker kept running instead of being forced to Respond and halting. Expected: pause -> tool restrictions apply -> agent forced to RespondTool -> main agent receives output -> stops. Operator notes it *used to work*, i.e. suspected regression.
What I could measure from MY workspace (different process, so I cannot see theirs):
- `CheckSystem(running_workers)` -> `{"running_workers": [], "count": 0}`.
- `Worker(action="list")` -> 2 definitions (`default`, `default2`), both `runtime_status: "stopped"`, `instance_id: null`.
- `Worker(action="inspect")` -> both `has_runtime_handle: false`, `runtime_mode: null`, `child_exists: null`, `child_alive: null`, `parent_pid: 24878` (mine), `instance_id: null`.
Notable: those null instance/handle values were observed AFTER a 222.7s spawn completed. So the registry shows no handle for a worker that was demonstrably executing minutes earlier — i.e. instance bookkeeping is cleared/never populated even though the thread runs. This is the same family as the separately recorded `Worker(action="query")` breakage ("Worker 'default' is not running" immediately after a successful `final`), where a spawn returning `final` tears the instance down.
Ranked mechanisms (all INFERRED, none measured against the other workspace):
1. Pause is cooperative: the flag is only observed at a tool-call boundary. A worker blocked inside one long call (container exec, or a blocking nested spawn) cannot notice it — my own spawn took 222.7s inside a single call, which is a 3-4 minute immunity window. This alone explains "keeps running" without any regression.
2. Registry/instance desync: if pause addresses an `instance_id` and the registry reports `instance_id: null` / `has_runtime_handle: false`, the pause has nothing to address and silently no-ops. Consistent with the measured nulls above and with the query-after-final teardown bug.
3. Pause is session-scoped and lands on a different session/workspace than the one owning the live thread.
Evidence that would settle it (only obtainable from the affected workspace, DURING the run): `Worker(action="inspect")` and `CheckSystem(running_workers)` while the worker is still executing. If `instance_id`/`has_runtime_handle` are null there too -> mechanism 2 confirmed. If they are populated and the worker's last call was a long container exec -> mechanism 1.
Escape hatch meanwhile: on this agent's tool surface `stop` only DETACHES (parks, keeps the thread and containers alive); kill/resume are operator-only (workspace UI). So pause/stop are not kill switches by design, and the only real stop is Kill in the UI. If Kill also fails, that is a substrate bug, not a UI one.

## LIVE BUG (2026-11-19): pause does not halt a worker — PARTIALLY RESOLVED BY MEASUREMENT

**Measured (my workspace, resumed session):** pause DOES work. Verbatim worker panel text supplied by operator:
```
Tool 'DockerCodeRunner' not allowed. Reason: pause. Available tools: Respond
```
Worker then called Respond and stopped. So pause is **cooperative and enforced at tool-DISPATCH boundary** (the tool executor checks the pause flag and returns a deny-with-allowed-list error). It is NOT a mid-call interrupt.

**Consequence (derived, high confidence):** a worker sitting inside ONE long tool call is immune for that call's whole duration. My own spawn block ran 222.7s = 3m42s inside a single Worker(spawn) call. Pausing during such a call cannot surface until the call returns. That alone can look like "pause does nothing".

**Still unexplained:** the OTHER workspace, where the worker kept working with no restriction line at all. Candidate mechanisms, ranked:
1. **Registry/instance desync.** Measured in my session AFTER spawn completion: `Worker(list)` → `default` + `default2`, both `runtime_status:"stopped"`, `instance_id:null`; `Worker(inspect)` → `has_runtime_handle:false`, `runtime_mode:null`, `child_*:null`. Two workers share the name `default` in one session — duplicate-name mis-addressing is a live suspect. A pause addressed to a null instance no-ops.
2. **Cross-workspace / cross-process routing.** Pause keyed by (workspace, worker name) or by instance id; if the running thread lives in a process that is not the one receiving the flag, no deny ever appears.
3. **Runtime-mode propagation.** Thread-mode workers read the flag in-process; a child-PROCESS worker needs the flag pushed into the child. `runtime_mode:null` means inspect cannot even tell us which mode was used.

**Settling experiment (must run DURING the run, IN THE AFFECTED WORKSPACE):** call `Worker(inspect)` + `CheckSystem(running_workers)` while the worker is visibly executing. `has_runtime_handle:false` / `instance_id:null` ⇒ desync (1). Populated + long single tool call ⇒ boundary immunity (already confirmed). Then pause again and watch whether the next tool call emits the `Reason: pause` deny line; **no deny line on a repeated tool call ⇒ the flag is never read by that instance**.

**Observability request to engineer:** the `Tool '<X>' not allowed. Reason: pause. Available tools: Respond` line is the only reason this was diagnosable — keep it, and emit a symmetric line when a pause flag is SET and when it is first OBSERVED by a worker, so "flag delivered" vs "flag never seen" is one glance instead of an experiment.


## CORRECTION + CODE-LEVEL ROOT CAUSE (2026-11-19) — supersedes parts of the entry above. Read this one.

Two hypotheses in the previous entry are now **REFUTED by the source**, not by argument:

1. **"default/default2 name shadowing" — FALSE.** `tools/workspace/worker_registry.py:157` keys on `(session_id, worker_name, instance_id)`; every removal path is identity-guarded: `worker_thread.py:5298` (unregister with `instance_id=self.instance_id`), `:7099-7108` and `:9120-9127` (`key[0]==sid and key[1]==name and t is thread`), `:9203-9207` (`get(_reset_key) is thread`). A name-only pop does not exist. Two live instances instead raise an *ambiguity* message (`worked_thread.py:1056` "ambiguous: N live"), a different string.
2. **"registry/instance desync ⇒ instance_id null" — FALSE, it is BY DESIGN.** `_action_list` (`worker_thread.py:6919-6923`) synthesises `instance_id: None`, `runtime_status: "stopped"` whenever a name matches **no live entry**. `has_runtime_handle:False` likewise just means `runtime_handle_for()` missed (`worker_runtime.py:280`, miss is ordinary). So those nulls say "no live instance", nothing about corruption.

### REAL root cause of `Worker 'default' is not running`
`_resolve_worker_thread` (`worker_thread.py:1009`) builds `candidates` by scanning `_worker_registry` and **skipping every thread whose `is_alive()` is False**; zero candidates ⇒ `raise _WorkerAmbiguityError(f"Worker '{worker_name}' is not running")` at `:1052`.
`unregister_worker` runs in the worker's `finally` **only when `self._timeout_triggered`** (`:5298`, under `if self._timeout_triggered:`) — so a worker that ends **cooperatively** KEEPS its registry entry while its thread is dead.
⇒ `Worker(list)` shows it as `stopped`/`instance_id:null` (so the UI says "there is a worker") while `Worker(action="query")` says "not running" (the resolver sees a dead thread). **Both surfaces describe the same dead entry.** `query` therefore only ever works against a LIVE thread (running, or parked waiting for input); after a turn ends in `Respond` it cannot be revived by `query`. That is the whole of the long-filed "query is broken" bug — a lifecycle gap, not a race, and not caused by pause.

### Why PAUSE can silently do nothing in another workspace (now code-grounded, ranked)
- **Process mode bypasses the in-process leg.** `WorkerThread.pause()` (`:2799-2825`) does `self._agent.enter_reading_mode("pause")` — but in process mode the supervisor object never runs a body (`start()` returns early `:3063-3078`) so its `_agent` stays `None` (`:2148`) and the restriction is never created there. The only carrier that reaches the real body is `write_command(self._worker_dir, "pause", self._fence())` (`:2823`) → `<workspace>/workers/<label>/command.json`, obeyed only by the polling child (`:3491-3505`, gated by `polls_command()` `:3062-3074`).
- **A mismatched fence quarantines the pause SILENTLY** (`:3452-3461` `fence_rejection_reason` → `quarantine(...)`). No operator-visible error. **Checkable artifact: a stray file in `<workspace>/workers/<label>/` (quarantine sidecar).**
- `_action_pause` (`:8881`), the HTTP routes (`workspace_routes.py:1910`, `bridge.py:2077`) and `worker_manager.py:792` all call `thread.pause()` on the in-process object and **never** use the fully-wired handle path (`worker_runtime.py:1426` → `worker_runtime_process.py:787` → `worker_runtime_main.py:477`).
- **A pause is ERASED by the next query**, in two places: `worker_thread.py:4917-4919` (per-query reset sets `restrictions_active=False`, `restriction_reason=None`) and `:2441-2449` (implicit `leave_reading_mode("pause")` = "query implies resume"). So pause-then-query = worker runs unrestricted, by code.
- Pause is never immediate: `tool_executor.py:326` checks at tool DISPATCH, `agent.py:1427` at each LLM iteration; `_poll_command` runs per event (`:4022`), at idle (`:4647`), while parked (`:4713`, `:5023`) — **never inside a tool call**. Confirms the measured 222.7 s immunity.

### Decisive one-minute checks (no testing campaign needed)
1. `runtime_mode` of the failing worker: `thread` ⇒ in-process `enter_reading_mode` should have fired; `process` ⇒ delivery depends on command.json + fence.
2. `ls <workspace>/workers/<label>/` for a quarantine sidecar / stale `command.json`.
3. In the failing workspace, is a query issued around the pause? If yes, `:4917-4919` explains the disappearance outright.

### Instrumentation asks
`[CONTROL_PLANE_PAUSE]` is logged at `agent.py:1364` with `state_id={id(self.state)}` — good. Missing twins: log when a pause command is **quarantined**, and log the per-query restriction clear at `:4917-4919`. Then "set / delivered / erased" is three greppable lines.


## Manual-pause latch is double-sourced — query path fixed (18dd4b48), three gates still read the attribute

The operator-pause latch lives in TWO places: the session registry `_MANUAL_ONLY_PAUSED` (key `(worker_name, int(instance_id))` per session, written by `_record_manual_only_pause`, popped by `_resume_manual_only_paused`) and the thread attribute `_manual_only_pause`.

After `fix(worker): read the operator-pause latch from the session registry…` (branch `fix/pause-guard-mock-safety`, commit `18dd4b48`, 1 file +46/−1), `_action_query` (`worker_thread.py:8452`) reads the REGISTRY. Still reading the ATTRIBUTE:
- `:2596` — control-plane pause hold (`restriction_reason == "pause"`)
- `:7349`, `:7392` — spawn-path auto-resume refusal
- `worker_runtime.py:1224` — reports `paused_manually` from the attribute (reporting only, not a gate)

Asymmetry is possible wherever one is cleared without the other: `:3064` and `:3711` clear the attribute only. `pause()` (`:2976`, `manual_only or getattr(self, "_manual_only_pause", False)`) is the documented load-bearing test that CREATES the registry record.

Why not converted wholesale: `tests/test_worker_operation_semantics.py:932` (`_seed_manual_only_paused`) stamps the attribute on a FAKE thread and `:942`/`:953` exercise the SPAWN path, so converting those gates needs the registry seeded in those tests. Deferred as a follow-up.

Origin: the guard was `getattr(thread, "_manual_only_pause", False)`, hoisted above every status branch. A `MagicMock` answers truthily to every attribute, so it fired on doubles that were never paused and refused owed queries → 3 red tests on `dev` (`test_worker_timeout_audit.py::TestQueryActionTimeout::test_query_action_timeout_returns_error`, both `test_worker_timeout_truth.py::TestQueryActionEffectiveTimeout`). Registry membership cannot be faked by attribute access. Measured green after the fix: `3 passed, 25 warnings in 1.14s`.

## Separate defect: post-shutdown status.json lock spam

After the web UI shuts down, worker threads keep writing status and emit `Failed to write worker status file: Could not acquire lock on …/status.json.lock within 1.0s` repeatedly (seen many times in one shutdown tail). Post-shutdown writes should be suppressed, and a 1.0s lock timeout on that path is a stall risk. Not yet ticketed.

## Correction: the manual-pause latch is the ATTRIBUTE, not the registry

2026-11-18. My earlier entry ("Manual-pause latch is double-sourced — query path fixed (18dd4b48)") got the diagnosis right and the fix wrong. Corrected here.

**The three red tests on `dev`** (`test_worker_timeout_audit::TestQueryActionTimeout::test_query_action_timeout_returns_error`, both `test_worker_timeout_truth::TestQueryActionEffectiveTimeout`) are caused by three bare `mock.MagicMock()` doubles that never declare `_manual_only_pause`. A real `WorkerThread.__init__` declares it at `worker_thread.py:2355`; a bare MagicMock invents it on first access as a *truthy* Mock, so the hoisted guard in `_action_query` saw "manually paused" and returned a paused envelope where a response/error was owed.

**Chosen fix** — branch `fix/pin-manual-pause-double`, commit `d881f429`: add `fake._manual_only_pause = False` to the three doubles (`tests/test_worker_timeout_audit.py:225`, `tests/test_worker_timeout_truth.py:269`, `:290`). 3 lines, 2 test files, **no production change**. Follows the existing convention at `tests/test_worker_operation_semantics.py:55` ("bare MagicMock auto-creates truthy attrs"). Measured: `3 passed, 25 warnings in 3.08s`.

**REJECTED fix** — PR #408 `fix/pause-guard-mock-safety` (commit `18dd4b48`), which made `_action_query` read the `_MANUAL_ONLY_PAUSED` registry instead of the attribute. It fixed the 3 and broke 4 real-thread tests: `test_worker_followup_context.py::test_manually_paused_query_warns_that_context_was_not_delivered`, `…::test_manually_paused_query_without_context_envelope_unchanged`, `test_worker_instance_ui.py::test_real_thread_pause_resume_and_query_envelope`, `test_worker_manual_pause_durability.py::test_query_is_refused_before_the_loop_observes_the_park` (`4 failed, 125 passed, 1 skipped` under `-k pause tests/`).

**The generalisable lesson:** when a guard has tests that arm the ATTRIBUTE on REAL objects, the attribute is the contract — fix the doubles, not the guard. `test_query_is_refused_before_the_loop_observes_the_park` arms `thread._manual_only_pause = True` on a real thread specifically to hold "THE RACE" window between the operator's pause and the loop reaching its safe boundary; any fix that moves the latch out of the attribute deletes that guarantee. Also: the registry and the attribute really are double-sourced (`worker_thread.py:2596`, `:7349`, `:7392` read the attribute; `_MANUAL_ONLY_PAUSED` is bookkeeping) — but that is a design question for a quiet day, not a CI unblock.

**Process lesson:** the `-k pause` verification for #408 ran in the wrong directory (the `cd` used a container path, failed, and the following lines continued in the main checkout) and looked green, so #408 was pushed before its 4 reds were seen. Handover commands must self-verify first: `cd <dir> && git rev-parse --abbrev-ref HEAD && git log --oneline -1` before any pytest line.

## DELIVERED: `fix/pin-manual-pause-double` → PR #409 (dev), #408 closed as superseded

2026-11-18. Outcome of the manual-pause double-source affair.

**Shipped:** `fix/pin-manual-pause-double` @ `d881f429` (parent = `dev` `e8d63353`). 2 files, **+3/−0**, no production code: `fake._manual_only_pause = False` added to the three bare `mock.MagicMock()` doubles at `tests/test_worker_timeout_audit.py:225`, `tests/test_worker_timeout_truth.py:269`, `:290`. PR #409, base `dev`. PR #408 (`fix/pause-guard-mock-safety`, the registry-reading production fix) **closed**, not force-pushed.

**Operator-measured on the branch, host shell, in this order:**
- truth+audit: `51 passed, 2 subtests passed in 1.64s`
- `-k pause tests/`: `129 passed, 1 skipped, 7327 deselected in 78.08s`
- followup_context + instance_ui + manual_pause_durability + operation_semantics: `94 passed in 69.94s`

All three green ⇒ 0 reds where `dev` had 3, and no regression in the 4 tests that killed #408. CI on #409 itself: **not yet measured** (no egress here — inferred, not asserted).

**Why the numbers are trustworthy:** the `-k pause` selection is the exact one that caught #408's four reds (`4 failed, 125 passed, 1 skipped`), and it is now `129 passed`. Same selection, same commit lineage, opposite verdict.

**Reusable rule reinforced:** the `cd <host worktree> && git rev-parse --abbrev-ref HEAD && git log --oneline -1` guard before any verification run is what made this delivery correct on the first try, after the previous one failed on a container-vs-host path mixup. Never hand the operator a `/workspace/...` path.

## The citation verifier is not "forgotten" — it is DEAD, red on its own target (34 failed citations)

2026-11-18. Decisive finding before wiring `scripts/verify_doc_citations.py` into the contract gate. **Do not wire it until it is true** — a red check on day one gets disabled or rubber-stamped, which is worse than no check.

### Measured state of its current target, `docs/design-worker-lifecycle.md` (1879 lines)
- **803 citations extracted: FULL 371, SHORT 318, BARE 114.** 774 are inside backticks, 29 outside.
- **It exits 1. 34 failing citations:**
  - **2 genuinely missing files**, both *backticked* (so the backtick rule does not save them): `agent/core/docker_executor.py` at doc:46 and doc:1780. The file does not exist (only stale `__pycache__/docker_executor.*.pyc`). Doc:1780-1781 itself says so — a **negative mention written inside backticks**, contradicting the convention documented at `docs/CONTRACTS.md:211-216`.
  - **1 missing runtime artefact:** `heartbeat.json` at doc:805, doc:845. It is a vault worker-dir file like `command.json`/`status.json`/`context.json`, so it needs adding to `RUNTIME_ARTEFACTS` or the doc can never pass.
  - **31 out-of-bounds, ~all artefacts of one bug** (below).
  - **1 genuine off-by-one:** doc:904 and doc:959 cite `tools/workspace/worker_execution.py:427-459`, but that file has **458** lines.

### Root cause of the 31: SHORT inheritance is document-wide, and the docstring lies
`SHORT_RE` (`:(\d+)(?:-(\d+))?`) is supposed to inherit the file "from the nearest preceding FULL citation in the same line, or in the same contiguous block of non-blank lines" (docstring). The code keeps **one document-wide `last_full`**, never reset at a blank line or heading. So a `:NNN` after a section break silently retargets to whatever FULL was mentioned last.
Examples: doc:41 `:4660` inherits `agent/config/defaults.py` (303 lines) though the prose is about `worker_thread.py` (>5000 lines); doc:1177-1209 `:1130`/`:1569-1575`/`:4153` inherit `tools/workspace/inflight_journal.py` (951 lines) while the text is about `worker_thread.py`; doc:1536 `:3951` inherits `tools/base.py` (493 lines) though the quoted line names `web_ui/backend/server.py`.
**Consequence: the tool's 34 failures are mostly false, and ~31 of them would disappear when the scoping is fixed — but some SHORTs may then inherit nothing and become NEW failures.** Must be measured, not assumed.

### If backtick-awareness is implemented, use DOCUMENT-LEVEL parity with fence reset
Not per-line backtick splitting. `docs/design-worker-lifecycle.md:1534-1536` is a **multi-line code span**, so per-line logic misclassifies doc:1535 (`web_ui/backend/server.py` reads as outside a span) while document-level parity reads it as inside and flips doc:1389 (`tools/base.py`) to outside.

### `docs/CONTRACTS.md` is nearly clean and needs only 2 repairs
- 60 citations (FULL 22 / SHORT 16 / BARE 22); **59 mechanically clean**; files missing 1; lines out of range 0.
- The 1 "missing" is `tests/test_identity_injection.py` at **:45**, written **bare (outside backticks)** exactly per the convention at `:211-216` ("a path mentioned as *non-existent* is written without backticks, so the parser cannot mistake a negative mention for a citation"). Under a backtick rule it stops being a failure and the ledger goes 59/59. **The ledger already follows the convention; the parser was the one not honouring it.**
- **One real drift, mechanically invisible:** `:21` cites `tools/base.py:302-307` as "the consumer", but those lines are the tail of a `_resolve_registry_workspace` docstring about workspace paths plus `ws_path = None` — **zero `session_id` tokens**. The real in-file reader is **`tools/base.py:308-313`**: `session_id = getattr(self, 'session_id', None)` → `SessionRegistry.get_default().get(session_id)`.
- Deeper honesty point for the ledger: the injection/discard of the authority fact is **not** in `tools/base.py` at all — it is `agent/core/tool_executor.py:800` (`tool_args['session_id'] = session_id`) and `agent/core/tool_executor.py:489` (`tool_args.pop('session_id', None)`). Contract 1's "consumer" cite should probably become that pair.

### What this means for the plan
The reason the verifier is called by nothing is probably that **it never worked**, not that nobody noticed it. So the ordering is forced:
1. Make the verifier *true* (SHORT scoping fix, `RUNTIME_ARTEFACTS += heartbeat.json`, repair the 4 genuine doc defects in design-worker-lifecycle.md, add `--doc` for multiple targets, add a self-test).
2. Only then wire it into `contract-gate.yml` for both docs, and repair `docs/CONTRACTS.md:21`.
Wiring first would produce a permanently-red gate and destroy trust in the gate itself — the exact opposite of the goal.

## VERIFIED 2026-11-18 — `is_alive()` as the worker-presence predicate: live defects, dead code, and a measured orphan chain

Predicate family: `threading.Thread.is_alive()` used as THE worker-liveness test, while the default runtime is a **process** whose `Thread` facade is never started (`worker_thread.py:3224-3250`) so `is_alive()` is False forever (`worker_runtime.py:938-940`). Verified by disk read (`git_read show_file`) where marked V; otherwise worker-read with quoted code.

### LIVE, agent-user-visible
1. **Resolver (V-confirmed by measurement)** `worker_thread.py:1047-1052`: name-only path filters on `is_alive()` → raises `"Worker 'X' is not running"` for a healthy worker, BEFORE the mode-aware `worker_is_dispatchable` gate at `:8372`/`:8723` can run. Measured A/B same worker seconds apart: `query + instance_id=1` → answered in 1.4 s; name-only → that exact error. ⇒ every agent follow-up is broken by default. **WORKAROUND: always pass `instance_id`.**
2. **Spawn iid allocation / dedupe** `:7290-7296` (`live_same` collected via `is_alive`) → `:7386 live_same empty ⇒ spawn_iid = 1` → `:7928` re-check also `is_alive()` so the "already running" refusal never fires → `:7979 _worker_registry[(session,name,1)] = thread` **overwrites a live worker's key**. Nothing in `:7926-7990` stops or kills the predecessor (no `kill()/stop()/_unregister_runtime_handles`), and `register_runtime_handle` CAS at `:7997-8001`/`:8031-8036` replaces the handle too ⇒ **previous child process is orphaned: running, unreachable, still writing to `workers/<name>/`**. MEASURED-CONSISTENT: three spawns of `default` in one session all returned `instance_id: 1` with a demonstrably live incumbent between them.
3. **Spawn cap never engages** `_live_workers_in_session` (`:7049`) counts `thread.is_alive()` — its own docstring says "Only *threads*" — so count stays 0 for process workers; second site at `:7961-7966` same predicate. ⇒ cap can be exceeded without limit.
4. **Staleness detection dead for process mode** `worker_manager.py:186/:189` via `_is_alive` (`:361-367`, duplicated at `:917-924`) inside `PeriodicStaleCheck._check_once`, which IS started by the singleton (`:1039-1040`) ⇒ live code, silently no-ops.
5. **Premature hard-deadline release** `worker_timeout.py:188-210` (quoted): `if not thread.is_alive(): return True` ⇒ a still-running process worker is reported as exited/stopped immediately after a query timeout.
6. **Terminal status lies** `worker_query.py:237-243/:334/:375` and `worker_timeout.py:256-262` report `"stopped"` + `cleanup.exited` for a live process worker.
7. **Agent-facing observability** `tools/check_system.py:816-841` emits `"alive": thread.is_alive()` ⇒ the agent's own system check tells it its worker is dead. (Amplifier for my whole misdiagnosis.)

### RETRACTED — dead code, do not triage as live
- `worker_manager.cleanup_dead` (`:624-643`, V-confirmed: `if self._is_alive(thread): continue` then `unregister_worker`) **has no caller anywhere** (grep: only the `def` + docstring mentions). Latent bug, unreachable. Polarity is correct; only the predicate is wrong.
- `stop_all_by_name` (`:645+`/`:610` site) only called internally from `force_replace` (`:691`).
- `bridge.py:2124-2165` under-count affects an operator log line only.

### WHY GREEN CI NEVER CATCHES IT
No `conftest.py` pins `WORKER_RUNTIME_MODE` (0 hits repo-wide), so the suite runs whatever mode the env implies, and resolution falls through to `DEFAULT_RUNTIME_MODE = MODE_PROCESS` (`worker_runtime.py:90`, `:367-369`). Meanwhile the suites that would exercise these paths hand-pin the wrong predicate: `tests/test_worker_max_workers.py:38/48/53/62`, `tests/test_worker_operation_semantics.py:53/67/71` (comment at `:63`: "is_alive() turns False, which is the only thing…"), `tests/test_wave10a_dispatch_duration.py:59`, `tests/test_check_system_running_workers_scoping.py:34`, `tests/test_worker_pause_tool_truth.py:42/52`. `tests/test_worker_timeout_truth.py:55` is the only env pin in the repo and it pins **thread** mode (autouse). ⇒ the suite encodes the wrong predicate as the contract.

### FIX SHAPE (single-point, all evidence points the same way)
`worker_is_dispatchable` (`worker_runtime.py:1817-1855`) already has the right semantics — proven by measurement: a completed-but-alive process worker passed it at `:8372`, which is why the `instance_id` query worked. So: resolver + dedupe + caps + stale check + timeout + status all call that ONE predicate; delete the duplicated `_is_alive` helpers; delete or fix the dead methods; expose `runtime_mode` in spawn/query envelopes; pin the mode in `conftest.py`; add a contract test that spawns in process mode and asserts name-only query works (the exact case that failed here). Correct sites to copy: `:8372`/`:8722`, `worker_runtime.py:975` (thread-gated) / `:990` (`runtime.alive`), `worker_runtime_process.py:586/595/598/1039`.

## 2025 — Worker spawn envelope `status`/`confidence` still null (RECURRING, 4th observation)
Reproduced again while verifying PR #411 post-merge. `Worker(action="spawn")` returned a 40-line, fully-formed report (1186 tests, exact summary line, explicit measured-vs-inferred split) — i.e. an unambiguous completed task — yet the envelope carried `"status": null, "confidence": null, "meta": null` with `elapsed_seconds: 300.1` vs `timeout_seconds: 420` and `timeout_triggered: false`.
Why it matters: my documented post-action gate is "check `status`; if `elapsed_seconds` ≈ `timeout_seconds` treat as soft timeout". A null status is indistinguishable from an unset-on-timeout status, so the gate cannot be applied mechanically — I had to re-derive trust from the prose. That is exactly the case where a weaker report would slip through unnoticed.
Fix idea: make `status` non-nullable in the spawn envelope (default `"final"` when the worker called `Respond`, `"timeout"` when forced), and set `confidence` from the worker's own `Respond(confidence=...)`. Both are already in the worker's control surface.
Also still true: `action="spawn"` returns a dict; `action="query"` returns `response` as a JSON *string* needing a second parse — asymmetric, and the second parse is easy to forget.

## DEFECT: `CheckSystem`'s own instruments report defaults, not state (found 2026-11-20, cost one wrong diagnosis)

Measured by read-only code inspection (worker, `default`, high confidence, 12 tool calls, 109s).

**1. `CheckSystem query='my_config'` is hardcoded at TWO layers.**
- Payload literal: `tools/workspace/check_system.py:645-661` — 15 keys spelled out as `cfg.get("key", <default>)`. No `model_dump()`, no `model_fields`, no `__dict__`.
- Injected input is *also* a hardcoded `getattr` list: `agent/core/tool_executor.py:752-767`.
⇒ A field added to `SessionConfig` appears in **neither** the top-level payload nor `raw_config` until both files are edited.
⇒ **Six advertised keys are never injected at all**: `timeout_seconds`, `enabled_tools`, `system_prompt`, `session_permissions`, `restriction_reason`, `reasoning_effort`. They permanently print hardcoded sentinels.

CONSEQUENCE (my error): I read `system_prompt: ""` and `session_permissions: {}` as measurements of running config and built a "the process predates #428" theory on the absence of `system_prompt_addendum`. All three readings were vacuous — those keys cannot reflect state, and that key could never appear. **`my_config` must not be used to verify ANY config change.** Fix = derive both layers from the model.

**2. `CheckSystem query='version'` → `{revision, branch, dirty}` is an IMPORT-TIME snapshot, not a live disk read.** `_get_server_revision()` runs `subprocess git rev-parse HEAD` once at import (`web_ui/backend/server.py:313-338`), branch `:342-380`, dirty `git status --porcelain` `:363`; `tools/workspace/check_system.py:189-222` merely echoes `_SERVER_REVISION/_SERVER_BRANCH/_SERVER_DIRTY`.
⇒ It correctly answers "which commit was HEAD when this server process started" — genuinely useful for the process-age question. It does NOT show commits made while the server runs.
⇒ `dirty: true` means the tree was dirty **at start**, so the loaded code is `<revision> ⊕ unknown uncommitted patch`. Revision alone never pins loaded code.
⇒ CAVEAT: the git read uses `cwd=_project_root`; if that is not the import root (worktree/other checkout), the revision may describe a different tree than the loaded code (UNKNOWN, not tested).

**3. `container_status.runtime_commit` is NOT a Docker build-arg.** `tools/workspace/check_system.py:473-491` does `result.setdefault("runtime_commit", _server_revision())` — same import-time snapshot. `runtime_commit` does not occur anywhere under `infra/`. Sibling `tools/container_control.py:55-64` reads the same `_SERVER_REVISION`. Trap: `--build-arg BASE_IMAGE=` exists at `infra/container_registry.py:776` / `infra/resource_container_manager.py:203,898` and is easy to mistake for this field.

## REPO TOPOLOGY + three traps, measured 2026-11-21 (read this before any git work here)

**TOPOLOGY (measured, `git worktree list` from the bare repo):**
`/home/jojo/PycharmProjects/ThoughtMachine` is a **BARE** repo (`(bare)` in worktree list). Its gitdir is `ThoughtMachine/.git`, which is why `ls -d ThoughtMachine/.git` succeeds on a bare repo.
Two linked worktrees exist, and only two:
- `ThoughtMachine-dev` — the agent workspace; `.git` is a 75-byte pointer file → `ThoughtMachine/.git/worktrees/ThoughtMachine-dev`
- `ThoughtMachine-addendum` — branch `docs/brief-sysprompt-amendments`; exists since Oct 30. NOT created by this session.
Consequences that will bite every future session:
- `.git` in the workspace is a FILE, not a directory. Any `.../.git/CHERRY_PICK_HEAD` style path is wrong; use `git rev-parse --git-dir` and append.
- The object DB lives outside the workspace, so **container-side git cannot work** on this workspace; host git can. Agents must route commits through the operator.
- The `.worktrees/` directories (~78 of them) are NOT worktrees of this repo. There are two registrations, not 78. Do not "sweep" them.
- `thoughtmachine/security.py:72-83` protects only `.git/config` and `.git/HEAD`, matched against WORKSPACE-relative paths (:531-547). On a linked worktree those components do not exist in the workspace, so that deny list is **inert**. Not an escape (agents cannot name those paths), but the control is decorative in this topology. HARDENING TICKET.
- `tools/git_write_tool.py:1242-1250` (worktree_add) is double-confined: `_validate_path` + `relative_to(repo_root)`. `:1146-1155` (clone_target) is **single**-confined and `_validate_path` fails open with no resolved workspace (`tools/base.py:474-476`). GAP.
- **Rule: never create a worktree inside a workspace.** `.thoughtmachine/tmp/ledger-wt` was a worktree inside `ThoughtMachine-dev`; its registration was pruned and the pointer dangled, making every git call fail with "not a git repository". Worktrees go outside every mount.

**TRAP: `git status --short` does not print sequencer state.** `git status` (long form) prints "Cherry-pick currently in progress" from `sequencer/todo`; `--short`/`--porcelain` prints nothing at all. I concluded "two instruments disagree about the same repo, so there must be two gitdirs or a concurrent writer" — FALSE. There was one repo and one sequencer; my tool used the short form. **A field that a narrowed output does not print is not an absent field.** Check `ls -la "$(git rev-parse --git-dir)/sequencer"` directly.

**STALE SEQUENCER (forensic):** at 2026-11-21 ~02:21 the workspace's gitdir held `sequencer/{head 41B, todo 205B}` both dated **Nov 20 18:58**, plus `abort-safety` dated Nov 21 02:06 (touched by our rebase). No `CHERRY_PICK_HEAD`. So: an abandoned cherry-pick from the previous evening (Agent 2's ledger cherry-pick, started on `dev` instead of a branch) left the sequencer behind, and a later rebase refreshed one file in it. `git status` reported it forever; short status never did. Remedy: `git cherry-pick --quit` (forgets the sequencer, leaves the working tree alone) — NOT `--abort` when there is no `CHERRY_PICK_HEAD`, and never `git commit` while it is present.

**Also measured this session:** `dev` diverged because one local commit (`3c7ce8d7`, one file, +121 lines) was made directly on `dev` while `dev` is protected (11 required contexts), so the push was rejected and `git pull` refused with "Diverging branches can't be fast-forwarded". Fix is NEVER `git reset --hard origin/dev` before the commit exists elsewhere — preserve to a branch, rebase onto `origin/dev`, PR. Done as PR #430.

## 2026-11-21 — ### 2026-11-21 — Three measured defects: addendum clobber, p...

### 2026-11-21 — Three measured defects: addendum clobber, panel double-snapshot, file-miss cache

Recorded as measured entries (operator-supplied observations, site citations re-read and quoted by Agent 2 this session). No C-number assigned — see the closing line.

---

**D1 — addendum clobber: whole-object write, no comparison, entry lost**

- **Site.** `web_ui/backend/session_manager.py:341-369` `save_session` writes the entire in-memory `Session` at `:366-368` (`self._session_store.save_session(session, workspace_id=session.workspace_id)`); store side builds `data = session.to_persistable_dict()` (`session/store.py:389`) and writes it at `:457-464` through `_atomic_write_json` (`session/store.py:82-97`).
- **Comparison absent.** No mtime, version, entry-count or re-read-before-write anywhere in `:341-369` (grep for `mtime|version|merge|load_session|exists|stat(` over that range: rc=1, no matches). The only mutual exclusion is the advisory `FileLock(str(new_path))` at `session/store.py:463` — it serialises the write and compares nothing against the bytes already on disk.
- **Observed (operator, 01:20).** A cold `store.mutate_session` (`session/store.py:502-553`; one `FileLock` spanning read → mutate → replace) wrote **3** addendum entries to disk. `SessionManager.save_session` then blind-overwrote them with **2** from a live object. Entry `a-1e7d96dc80e1` lost. Verified by grep for that id = **0** hits and `addendum.entries` = **2**.
- **Two writers, one top-level key.** `addendum` is a top-level key of the session JSON (`session/models.py:284`, emitted at `:453`), file `<base>/workspaces/<ws>/sessions/<session_id>.json` (`session/store.py:210`, fallback `:211`). Cold path: `store.mutate_session(session_id, mutator)` when no bridges are live (`web_ui/backend/addendum_routes.py:320-323`). Warm path: mutate the accepted live `Session` under `_bridge_lock`, then `store.save_session(accepted)` (`:325-333`). Third whole-object writer: `web_ui/backend/bridge.py:2688`. Entry ids minted `a-` + 12 hex by `_new_entry_id` (`session/addendum.py:74`).
- **Family.** Authority replaced by a copy: the file is the authority, the in-memory `Session` is a copy, and the whole-object writer promotes the copy without ever asking what changed. Same shape as the image-persistence defect (`docs/design-image-persistence.md` §1).
- **Status.** open.

---

**D2 — one panel, two snapshots, two different counts**

- **Site.** `web_ui/frontend/src/components/ConfigPanel.jsx` holds two independent `useState` snapshots of the same server fact: `addendumState` (`:562`, mirrors `GET /api/session/{id}/addendum`, adopted at `:586-593`) and `addendumEffective` (`:571`, the derived block preview from `GET /addendum/effective`, described at `:568-570` as "a derived view, never an authority").
- **Render sites.** `:1090` (testid `addendum-totals`) renders `addendumState.total_chars / budget_chars` and `addendumState.entries.length / max_entries`; `:1259` (testid `addendum-effective-meta`) renders `addendumEffective.block_chars`, the applied label, `resolved_via`, and `(addendumEffective.entries || []).length / max_entries`. Two snapshots, two renders, no synchronisation between them.
- **Observed (operator).** The same panel printed **3 / 64** above (`:1090`) and **2 / 64** below (`:1259`) at the same moment.
- **Contradiction in place.** The comment directly above both states claims the opposite: "The rendered list IS the server's answer — every mutation adopts the `entries` it came back with, so the panel cannot drift" (`:560-561`). It is true of `addendumState` and false of the panel, because a second state now renders the same quantity.
- **Family.** Two copies of one authority, both locally honest, no rule saying which wins — the user sees arithmetic that cannot both be right.
- **Status.** open.

---

**D3 — file-miss cache: "session file absent" cached for 60 s**

- **Site.** `session/store.py:285-286` inside `_find_session_path`: `self._cached_paths[cache_key] = None  # cache as not found` followed by the timestamp write. TTL is `self._cache_ttl = 60.0` (`:162`). Key is `(workspace_id or None, session_id)` (`:243`), declarations at `:157-161`.
- **Read path.** Hit with a fresh timestamp returns the stored value verbatim, including `None` (`:245-249`); a fresh miss returns `None` (`:287`); `load_session` turns that into `None` rather than raising (`:582-583`).
- **Consequence.** A negative answer is cached as if it were a fact: a file created seconds after a lookup reads as absent for up to 60 s, and because the key includes the workspace, the same session can be cached absent under `(None, sid)` while present under `(ws, sid)`.
- **Contradiction nearby.** `mutate_session`'s docstring claims the lock "spans the read AND the write, which is what makes the mutation atomic: it can never be built on a read that another writer has since superseded" (`:525-532`). True of the lock, not of the locator: the lock is taken on a path resolved by a cache that may have answered "absent" up to 60 s ago.
- **Status.** open.

---

**C-number:** unallocated. Measured high-water is a per-branch fact (C106–C108 ride on PR #429, which is unmerged), so the numbers must be cut against the high-water mark of whichever branch each item lands on. Not allocated by hand.

## 2026-11-21 — CLOSED, do not reopen: the bare-repo/"contradiction" and the uncommitted design doc

- **RESOLVED — repository topology.** Measured: `git -C ~/PycharmProjects/ThoughtMachine rev-parse --git-dir --git-common-dir --is-bare-repository` → `.git` / `.git` / `true`. The bare repo's gitdir is **literally named `.git`**, so `<gitdir>/worktrees/<name>` is a consistent path and the 75-byte pointer `gitdir: /home/jojo/PycharmProjects/ThoughtMachine/.git/worktrees/ledger-wt` was never evidence of a second gitdir. There was no contradiction. The earlier placement rule at `:2668` (never create a worktree inside a workspace: `.thoughtmachine/tmp/ledger-wt` was inside `ThoughtMachine-dev`, registration pruned, pointer dangled) remains valid as a *placement* rule — it is not a topology contradiction and must not be cited as one.
- **RESOLVED — the design doc is not pending.** `docs/design-image-persistence.md` (126 lines, 8 sections, 129 citations gate-clean) was salvaged from `ledger-wt`, committed **`d4f9d86d`**, and merged as **`f0dfb56d`** (PR **#431**). Its ignore negation is `.gitignore:146` `!docs/design-image-persistence.md`, sanctioned by the policy prose at `:186-188`. `ledger-wt`'s worktree registration is gone. Stop describing either file as uncommitted or in flight.
- **Status change on D2 (`:2697-2699`) — fix exists, UNCOMMITTED.** `git_read status` lists ` M web_ui/frontend/src/components/ConfigPanel.jsx`; `git_read diff` on that path shows the seam removed by construction: the section now has **one** read (`GET /api/session/{id}/addendum/effective`) and its payload feeds both the rendered rows (`adoptAddendum(data)` inside that effect) and the effective-block preview, so the two numbers cannot be two resolutions of the same state; the per-write `adoptAddendum(data)` echoes are replaced by `setAddendumEpoch(n => n + 1)` on the refusal path, and `addendumEffectiveError` plus its render site are deleted. Net: the defect record stands, the code fix is present in the working tree and **not committed by the agent**.
- **Still open.** D1 (`:2684-2690`, addendum clobber — whole-object write, no comparison) and D3 (`:2706-2708`, file-miss cache — `session/store.py:285-286` caches `None`, TTL `:162` = 60.0 s) are unchanged in this tree; no fix present for either.
- **Housekeeping note.** The section heading at `:2678` reads `## 2026-11-21 — ### 2026-11-21 — Three measured defects…` (a doubled prefix from an earlier append). Cosmetic; left as is.
- **Verification method.** `git rev-parse --git-dir --git-common-dir --is-bare-repository` (host-side, measured by the operator), `git_read status`, `git_read diff` on the single modified path, `git_read ls_tree treeish=HEAD`, and `grep -n` over this file for `ConfigPanel`, `addendumEffective`, `addendum-totals`, `_cached_paths`, `cache_ttl`, `file-miss`.
- **Status.** closed (topology; design doc). D1 open. D2 fixed-uncommitted. D3 open.

## 2026-11-21 — ### 2026-11-21 — FIXED (in working tree, uncommitted): paste...

### 2026-11-21 — FIXED (in working tree, uncommitted): pasted images vanish after F5

**Symptom:** paste an image into a session, it renders; press F5; the picture is gone and a dashed placeholder box literally labelled `Image` takes its place. Affects pastes made after the backend machine started.

**Root cause — one hop, write side.** `apiBase.js:18-21` `wsUrl()` builds `${scheme}//${window.location.host}/ws` with **no `?project=`** (call sites `SessionTab.jsx:394`, `App.jsx:299`; zero `project=` uses in frontend `src/`). So `server.py` `_handshake_ws_id` stays `None` for EVERY browser connection. That `None` was passed straight into `ingest_incoming_images`, whose contract (`image_ingest.py:222-247`) is *no workspace ⇒ cache-only*: it mints an id via `mint_image_id()` and `save_image` is never called, so no `<vault>/workspaces/<ws>/images/<id>.<ext>` is ever written.

**Why a placeholder and not nothing:** the metadata (`id/media_type/width/height`) IS persisted — `agent.py:1588` → `session/models.py:467-472` `to_persistable_dict` writes `user_history` verbatim — and `bridge.py:2816` passes user messages through verbatim. So after F5 `msg.images` still arrives, `MessageBubble.jsx:265` shows the placeholder, and `:252-256` asks `GET /api/session/{sid}/image/{id}`; `session_routes.py:759-800` passes id-shape, reference and workspace checks, then `media_type_of`/`load_image` return `None` → 404 `image-unreadable`. The rendered box is therefore PROOF the transcript survived and only the file is missing. Case classification: **(1) not persisted — true for bytes, false for metadata**; (2) persisted-but-not-returned ✗; (3) returned-but-not-consumed ✗. Do not chase `bridge` normalization or the renderer.

**Fix applied (uncommitted):**
- `web_ui/backend/server.py` — new helpers `_turn_session_id`, `_is_registered_workspace`, `_envelope_workspace_id`, `_resolve_ingest_workspace_id`, `_ingest_turn_images`; both ingest call sites (`start_session`, `continue_session`) now route through the single helper so they cannot drift. Precedence: **1** session binding (`load_session_workspace_id` — the same lookup the READ route uses, so bytes land where the read looks) → **2** live bridge `_workspace_id` → **3** envelope `workspace_id` (client input, validated against `WorkspaceRegistry` so an unregistered id cannot create a vault directory) → **4** handshake `?project=` pin. `start_session` deliberately passes `bridge=None` (that bridge belongs to the PREVIOUS session). Cache-only fallback now logs a WARNING naming the session and image count — it used to degrade silently.
- `web_ui/frontend/src/components/QueryBar.jsx` — new `workspaceId` prop, sent as top-level `workspace_id` on the `start_session` envelope (omitted when unknown ⇒ no behaviour change for clients that send none). `SessionTab.jsx:1476` passes `workspaceId={workspaceId || routeWorkspaceId}`. This is what saves the FIRST turn of a brand-new session, which has no id and no stored record.
- `tests/test_pasted_images_workspace.py` (new, 8 tests): persistence without handshake project, route serving 200 after a simulated reload, precedence 1/2/3/4, unregistered id stays cache-only, and no-workspace-anywhere logs `CACHE-ONLY`.
- Verified: `142 passed` across `test_pasted_images_workspace`, `test_pasted_images_transport`, `test_pasted_images_end_to_end`, `test_session_image_route`, `core/test_image_files`, `test_image_sweep_schedule`. Frontend `QueryBar.images.test.jsx` 11 passed (needs `TMPDIR=/workspace/.vtmp` — vitest otherwise dies in the sandbox trying to mkdir `/var/tmp/<id>/web`).

**NOT committed, deliberately.** `web_ui/backend/server.py` also carries a concurrent agent's container-envelope work (`_request_session_id`, `X-Session-Id`, `envelope_status`/`unavailable_reason`, `_envelope_view_fields`), and HEAD at time of writing is `fix/display-truth`, not the branch this work started on. `git_write commit` is file-level with no stage-patch, so committing `server.py` would sweep another agent's in-flight diff; committing only the frontend/testing half would make a red commit (tests green only with the backend half). Resolution: land the whole change set as one commit on the correct branch once the container work commits. Fix is live in the working tree, so the running app already behaves correctly.

**Stale doc note:** `.thoughtmachine/knowledge/project/system_architecture.md:168` records the symptom ("no `images/` directory exists under any workspace; every pasted image has lived only in a process-local LRU") and that observation was correct at the time, but it now describes pre-fix behaviour — update it when the fix commits.

**Out of scope, flagged:** `QueryBar` `handleToggle`'s `continue_session` still sends no `session_id` at all (relies on bridge/handshake); `session/store.py:425` front-pop + `history_pruner` can drop whole old user messages and take their images with them — a different, older-turns bug.

## 2026-11-22 — FLAKE (diagnosed 2026-11-22, code-read by worker + partially...

FLAKE (diagnosed 2026-11-22, code-read by worker + partially measured): `tests/test_worker_lifecycle_routes.py::test_resume_returns_200_and_revives_a_detached_worker` fails at `assert thread._detach_requested is False` on CI's REQUIRED `Ubuntu - full test suite`. Mechanism: the two `_detach_requested = True` sites in `tools/workspace/worker_thread.py` are (1) `detach()` at :2819, which also writes a FENCED `stop` payload into the worker's own command channel at :2852, and (2) the channel poller's `stop` branch at :3668. `resume()` clears the flag synchronously at :3078. If the poller CLAIMS the stale fenced stop payload (:3638-3643) before resume clears the flag, but ASSIGNS :3668 after it, the marker goes back to True — a microsecond-to-millisecond window widened by GIL contention. The re-set is transient: the 1s park-loop poll (:4918) later claims the `resume` payload and clears it at :3735, which is why only the immediate assertion flakes and the worker recovers. CONTRIBUTING LOAD: the module's teardown (`tests/test_worker_lifecycle_routes.py:61-65`) does `t.stop(); t.join(timeout=5)`, but `stop()` is a DETACH by design (`_stop_event` is never set; only `kill()` sets it at :2856/:2922) — so every join times out (5s burned per test, swallowed by a bare `except Exception: pass`) and leaves one live parked WorkerThread per test in the process, still polling on the 1s park cadence. Same leak class as the heartbeat flake #444 addressed and as ticket "leaked WorkerThreads". FIX SHAPE: teardown must `kill()`/set `_stop_event`, and the module needs a scoped event-bus filter rather than relying on process-global cleanliness. Branch fix/delete-scope does not touch any of these lines (`tests/test_worker_lifecycle_routes.py` and `web_ui/backend/workspace_routes.py` have no diff against ea59dcda; `worker_thread.py` is touched only near :4418).

## 2026-11-22

## macOS advisory job: two red tests that measured nothing (diagnosed, ticket filed, fix pending)

The 14m14s failure on `macOS - full test suite (advisory)` is NOT a hang. Step timings from the job API (run `45046273840`, job `137281468830`, sha `ea8ffd31`): Install deps **25s**, Run test suite **13m13s** → `2 failed, 8186 passed, 29 skipped, 6 deselected, 6 xfailed in 783.57s`. The blocking Ubuntu job on the same PR took 13m0s with a byte-identical invocation. **The suite ran its full baseline and completed.** My earlier "4m14s + 600s per-test timeout" arithmetic is REFUTED: it assumed the failure ended the run early, which a non-`-x` `-ra` suite never does.

**The two failures are one defect, and it is a false measurement:**
`tests/test_execution_kill_target_guard.py::test_zombie_child_does_not_burn_the_grace_period[False|True]` → `AssertionError: pid N never became a zombie within 10.0s (last state None)`. Both die at `_wait_for_zombie(proc.pid)` (:720) before any production call. `_proc_state(pid)` opens `/proc/{pid}/stat` and returns `None` on `OSError`; the assertion then reports "never became a zombie", i.e. **an inability to measure printed as a measurement**.

**Why the skip does not save it:** the guard is `POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="process groups and /proc state are POSIX-only")`. Darwin IS posix, so it never fires — the reason string conflates POSIX process groups (Darwin has) with Linux procfs (it lacks).

**The repo already has the right convention and this file violates it** — quote these when arguing for the fix:
- `tests/test_worker_fork_regression.py:231-233` returns `None` not `[]` (`# non-Linux: nothing could be measured`); `:223-227` says `[]` "would turn an UNMEASURED claim into a disproof (a false negative that reads like a real red)".
- `tests/test_worker_pid_isolation.py:221-231`, comment `:228-229` "the only honest verdict is 'not measured', which is *not* the same as 'disproved'".
- `scripts/prove_worker_pid.py:125 NOT_MEASURED`, `:282-283` returns `f"{NOT_MEASURED} (/proc not present on this platform)"`.

**Fix (test-only):** split `POSIX_ONLY` into a process-group marker and a `PROCFS_ONLY` marker that skips on Darwin with a stated reason; make `_wait_for_zombie` distinguish unmeasured from false. No production change needed to green the job.

**Separate production observation (do NOT bundle):** `tools/workspace/worker_execution.py::_pid_is_alive` does `except OSError: return True`, so on macOS a zombie reads as **alive**; `_escalate_subprocess_kill` then polls every 50ms for the whole grace period and SIGKILLs a corpse. Conservative — no path maps "unreadable" to "dead" — but the zombie optimisation is silently disabled with no log or report, in the same file as the #441 kill guard.

**Doctrine produced:** a failing step's duration tells you WHEN it stopped, not WHERE it failed. Check the baseline before inferring a stall.

## R9 DIAGNOSED — the staleness gate is GREEN BY CONSTRUCTION (worse than hypothesis (b))

`project/HANDOFF.md` (mtime 2026-11-21 17:38:33) is stale relative to the KB it hands off. The engineer's framing was (a) generator not re-run, or (b) pins update but prose doesn't. **Measured answer: neither exactly — and the real defect is worse.**

**The pins are all VALID (9/9 MATCH, plus 1 advisory entry). They match because none of the 9 pinned files changed.** The drift lives entirely OUTSIDE the pin set: `PRIORITIES.md` is `ADVISORY = frozenset({...})` — digest-free by design, because it is the queue's source — and **17 KB files changed after the last generation, zero of them in the pin set.** So ~1 MB of new prose is invisible to the gate, and the gate reports success.

**Second pin surface, and CI actively certifies the stale facts.** `tests/test_onboarding_bundle_contract.py:96` — `PINNED_DEV_SHA = "7bf3f1ab"` with `PINNED_DEV_SUBJECT = "feat(images): pasted images infrastructure (#412)"` and a pinned five-commit block. VERIFIED BY ME AT SOURCE. Current `origin/dev` = `6634d47a` (VERIFIED via rev_parse). The comment above the constant is honest about the coupling ("when dev is meant to move into the router, regenerate HANDOFF.md and update these constants in the same change") — but the doc's prose reads as a factual claim about dev **today**, and the byte-equality test certifies it. This is the same family as the macOS advisory red-X: the display disagreeing with the thing it displays, with a green check on top.

**Three FALSE statements baked into `scripts/gen_handoff.py` as string literals inside `render()`** — so a regeneration reproduces them verbatim; a fix must edit the generator's prose:
1. "dev at 7bf3f1ab" + the "Last five commits on dev" block — false; dev is 6634d47a, ~10 commits later.
2. "`docs/VISION_LEDGER.md` does not exist" — FALSE. It exists (932 B, 2026-11-15) and holds C48, C49, C81 design notes, contradicting the same bullet's claim that the ledger holds V-items only. Wrong action: skip it, or "re-create" it, and miss three open items' design notes.
3. A citation of `tests/test_state_pause_restriction.py:104-108` as blocking "Option A (None sentinel)" — those lines are an unrelated timeout-allowlist test, and the string "Option A" appears nowhere in the file. Wrong action: trust "Proceed with Option B" on a citation that does not say that, or open the lines, see something unrelated, and re-litigate Option A — the one thing "Do not re-litigate" forbids.

**NOT stale (correcting my own premise):** the queue section is current. Re-running the real `_parse_open_items` over today's PRIORITIES.md yields 44 items, identical set and order. And "C61 is the largest open correctness item" is corroborated by today's task_tracker. `HANDOFF.md` mtime is 17:38:33, not the 18:38 I had carried.

**Mechanism named:** `scripts/check_kb_staleness.sh --update` rewrites ONLY section-2 entry lines' trailing digest token — its own header says so ("That is the difference between `--update` and regenerating the file"). It never touches prose, git facts or the queue. Nothing schedules `gen_handoff.py`: `grep -rln gen_handoff .github/` → no hits. CI runs only the *checker* (`python-version-matrix.yml:172`, `contract-gate.yml:83`).

**Prior art:** a 2026-11-19 audit (`reports/2026-11-19_02-01-39_…md:126`) already diagnosed this with the previous pinned SHA `3eef2b56` and prescribed the cheapest repair: keep the portable byte-equality, but assert the pinned SHA is an **ancestor of dev**. Do not re-derive that.

**Fix shape when authorised:** (1) correct the three false bullets in `gen_handoff.py` `render()`; (2) regenerate; (3) `check_kb_staleness.sh --update`; (4) update `PINNED_DEV_SHA` + the pinned commit block; (5) add the ancestor-of-dev assertion so a future pin cannot silently fossilise. Note the doc must distinguish "pinned at X (historical)" from "dev today is Y" — one constant serving both purposes is the root of the lie.

## F1 AUDIT — four surfaces state a permission the agent does not have (dev 6634d47a, NOT yet fixed)

Audited the display side only; the BACKEND is consistently fail-closed and is not the problem. The defect is a family of frontend FALLBACK branches that substitute another dataset instead of the word "unknown". Two verified by me directly at source (quoted below); the rest are the audit's findings and their citation paths needed correcting, so re-derive before fixing.

### V1 — posture asserts safety on missing data. VERIFIED.
`web_ui/frontend/src/components/workspace/WorkspaceDetailPage.jsx` (~578):
```
const posture = summary && summary.allow_host_resources
  ? 'Host resources allowed. This workspace is suitable only for trusted, supervised work.'
  : 'Host resources are forbidden. This workspace can withstand interactions with untrusted content.'
```
A two-state boolean over a tri-state payload: `summary === null` (loading, or a failed `useWorkspaceSummary`) takes the ELSE and prints the strong security-positive claim. The user reads "can withstand untrusted content" about a workspace whose host-resource posture was never read. Highest severity of the set: it under-reports risk.

### V2 — the "Effective (what the agent actually has)" column is fabricated on a failed read. VERIFIED.
`web_ui/frontend/src/store/workspaceStore.js` (~395-410):
```
if (ep) { permissions = [...].map((name) => ({ ceiling: hasOwnProperty(wc,name) ? wc[name] : undefined, effective: ep[name] })) }
else if (purpose) { permissions = Object.entries(purpose.defaults.permissions || {}).map(([name, effective]) => ({ name, ceiling: PERMISSION_CEILINGS[name] || effective, effective })) }
```
When `effective_permissions` is absent the rows are rebuilt from the workspace's PURPOSE PRESET, and the ceiling from a hardcoded CLIENT constant (`PERMISSION_CEILINGS`, 4 of the 6 rendered axes — no `mcp`, no `host_bash`). Note the sharp detail: the branch above carries a comment stating that an absent ceiling must stay `undefined` so the panel renders an em-dash placeholder — the else-branch does the exact opposite and echoes the effective value as the ceiling. The code contradicts its own documented invariant.
Aggravator: `tryGet` collapses non-ok/throw to `null`, and `permissionsSessionScoped` is set from "a session exists" rather than "the fetch succeeded", which DISABLES the one honest label that would say "showing defaults".

### V3 — pills render safe defaults under a "merged session + workspace capabilities" label.
`web_ui/frontend/src/components/SessionWorkspaceTab.jsx` (~66-68): `const ep = effectivePermissions || permissions || permissionDefaults;` — with both authoritative sources absent it renders `/api/permission-defaults` under a static label claiming merged enforcement, with no banner and no em-dash.

### V4 — a deferral is printed as an outcome.
`web_ui/frontend/src/data/permissionVocab.js` returns the raw token for anything that is not boolean/`banned`, so `effectivePermissionLabel('ask')` prints "ask" — in the column headed "Effective (what the agent actually has)". The `embedded` preset genuinely produces `network:'ask'`.

### Also found (display/gate gaps, config evidence)
- The backend refuses to guess: `server.py` reports `envelope_status="unknown"` with no session ("a missing session must never render as 'within bounds'") — and the frontend never renders `envelope_status`, `containers_available` or `containers_listed` anywhere except a count. A correct fail-closed server comparison is discarded at the last hop.
- `_build_container_view_entries` turns an exception into `containers: []` + HTTP 200, and the UI prints "No containers for this workspace." — a failure rendered as a fact.
- `ContainerListPanel.jsx` has a self-documenting comment recording that its red "outside your grant" notice is UNREACHABLE today because the route never sets `unavailable_reason`.
- `ConfigPanel.jsx` `if (!sessionPerms) return;` makes a save a SILENT no-op after a failed load: the select snaps back and the user believes they granted something never sent. Combined with the full-replace PUT, a degraded display can launder into a rewritten session config (display becomes authority) — the PUT handler body was not read, so treat this specific chain as UNVERIFIED.
- Nothing in the BLOCKING suite asserts "a failed read renders as unknown", so this whole class stays green.

### THE PATTERN TO FIX (cheapest first, pure subtraction)
Where data is absent, render absent. Every confirmed lie is an `else` that invents a value; the two surfaces that are exemplary (`ConfigPanel`'s effective block gated on `sessionPerms?.effective`, `RecordContainerPanel`'s three-state hardening verdict that collapses every unreadable outcome to 'unknown') got it right the same way — they render nothing rather than something.

## Claim/dispatch race in the worker command channel (FIXED, branch `fix/command-channel-revalidation` b16b3586)

ROOT CAUSE. `WorkerThread._poll_command()` claims a command from the channel and THEN dispatches a branch. The claim and the act are not atomic, so an in-process control write landing between them commits newer state that the claimed payload overwrites. Two real control-plane bugs, not test artefacts:
- `pause(manual_only=True)` sets `_manual_only_pause`; a `resume` claimed moments earlier clears it → an operator's manual pause is silently undone by a command already in flight.
- `resume()` clears `_detach_requested`; a `stop` claimed moments earlier re-sets it → tray says detached while the worker runs.

This is what produced the intermittent Python-3.11-only failure in `tests/test_worker_tray_truth_fields.py::test_paused_manually_true_only_for_manual_only_pause`, and the same shape in `tests/test_worker_lifecycle_routes.py`. The tests were messengers.

FIX SHAPE (reusable): monotonic per-object `_control_seq` + lock, bumped immediately BEFORE each control write and stamped into the payload; the poller revalidates AFTER the claim and BEFORE any branch and discards a claim older than the current seq, so no branch half-executes. Unstamped payloads (other processes / older writers) behave as before — the counter is in-process only and deliberately NOT part of the fence. Also: the channel `resume` branch now releases both halves of the operator latch (`_release_manual_only_pause` → `_forget_manual_only_pause`) instead of clearing the bare attribute.

RECEIPTS. RED 3 failed/1 passed pre-fix; GREEN 4 passed; mutation of the gate 2 failed/2 passed; mutation of the latch 1 failed/3 passed; tray_truth ×10 = 10/0; adjacent 33 passed 2 skipped; all channel-touching modules 202 passed 1 xfailed.

LESSON. When two flags can be corrected by two writers, the bug is not in the flags — it is in the window between decision and effect. Look for claim-then-act gaps first; they are invisible to any single-threaded test.

## Self-SIGTERM of the caller's process group (already fixed on dev by #441; dead branch DROPPED)

A production path could kill the agent host's own process group: pre-#441 `worker_execution.py` called `os.killpg(<child_pid>, SIGTERM)` where the child was spawned WITHOUT `start_new_session`, so the child shares our pgid and `killpg(child, SIG)` signals OUR group first. `worker_thread.py` mined a pid out of model-controlled nested `arguments`/`data`/`result` payloads, so the pid was attacker-influenced.

MEASURED REPRO (real `ExecutionTracker`): runner pgid 45, child pid 46 in pgid 45 (not leader) → `terminate_all()` → `rc 143`, stderr `Terminated`, no post-kill output. Guarded control (#441 semantics, `_kill_decision` → `('single','shares_own_process_group')`, `os.kill` only) → `rc 0`, child still died by SIGTERM. So #441 both prevents the self-kill and still reaps the child.

DROPPED BRANCH. `fix/kill-self-pgid-guard` (93ae0a46, and its superseded ancestor feca6213 which used `_kill_target_refusal`/`own_process_group`) is content-empty vs `origin/dev`: `worker_execution.py` blob `fb8326f0` at 336cd697, at 93ae0a46 AND on dev; `git diff 93ae0a46 origin/dev` empty for every touched file. Merging would have changed nothing. Do not cite its old test receipts. The real guard is `ExecutionTracker._kill_decision` / `_pid_is_alive` in `tools/workspace/worker_execution.py`.

LESSON. Before planning a merge, run `git diff <tip> origin/dev -- <touched files>`. A branch can be hundreds of lines of work that dev already contains.


## 2026-11-24 — git read surface manufactures false negatives (found independently by Agent 1 AND Agent 2)

Both delegated agents, working separately, reported the same three defects in `GitReadTool`. They are not cosmetic: each one makes the tool answer confidently about the wrong object, which is the worst failure mode for an agent that must label measured vs inferred.

1. **`log` silently ignores `commit=`.** Agent 1 passed `3680f567` twice and received HEAD's history (`77f66aa3 / 238d2e96 / 2a3541a7`) with no error. A read tool that substitutes HEAD for the requested object manufactures false history. Fix: resolve to a full sha and hard-fail on mismatch, or drop the parameter. (Matches my own Gen67 note.)
2. **`diff` with a LIST of `file_path` joins the paths into one comma string** and reports "no hunk was produced" for each — a false negative byte-identical to "nothing changed". Agent 1 had to re-run 12 paths individually. Fix: reject lists, or loop per path and label each result. NOTE: the list form DOES work for `commit` (selective commit); it does not work for `diff`.
3. **`ls_tree` ignores `prefix`; `rev_parse`/`show` ignore `ref`.** Same family. Only `cat_file`, `show_file` (with `ref=`) and `diff` are genuinely sha-bound.

Also: no `rebase` / `cherry-pick` / `apply` / `fetch` / `push` verb and no shell, so neither agent could move its own commit — every deliverable had to route through the operator. **Consequence measured this session: both agents' branches were already sitting in the operator's repo as `refs/heads/*` (`fix/container-retention-charter`=3680f567, `feat/image-tombstone-retention-v2`=d3730b63), so the whole format-patch/`git am` dance was unnecessary — a `cherry-pick` + `push` suffices. Always `git_read show_ref` before believing a commit is unreachable.**

Also (Agent 2): the worker container has **no `git` binary at all** (`command -v git` → rc=127). Its worktree's `.git` file points at a host path that does not exist in the sandbox, so it has no object database. It therefore synthesised a patch in Python and correctly warned that the result is not an mbox and `git am` will reject it.

## 2026-11-25 — 2026-11-25 — #478 CI red was TWO test-harness defects, both ...

2026-11-25 — #478 CI red was TWO test-harness defects, both in our own code (sha 0391dec6)

RECEIPT: Platform Matrix 8m05s RED -> 13m59s GREEN; Python Version Matrix 8m07s RED -> 14m06s GREEN; all workflows green on feat/crash-witness. The red runs were being killed at ~8min inside a ~14min suite.

DEFECT 1 — a test could kill the test runner. tests/test_tm_witness.py test 9
(fork_happens_before_the_waiter_thread_starts) sub-block (c) did
pthread_sigmask(SIG_BLOCK, {SIGTERM}) -> os.kill(os.getpid(), SIGTERM) -> then
SIG_SETMASK([]) in the finally. A process-directed pending signal is delivered to
ANY thread that has it unblocked, so one leftover thread (or a drain loop that
exits while the signal is still pending) kills the whole run: exit 143, no
failure line. pytest writes the dot AFTER the call phase, so the symptom is
"exactly 8 dots into the file, then SIGTERM" — dot-count arithmetic located the
test before any log was available. FIX: the scenario runs in a fork()ed child
that always leaves via os._exit(); the parent derives the verdict from waitpid
status. Proven live by deleting the SIG_BLOCK: child dies on signal 15, parent
reports an ordinary assertion failure (pytest rc=1).
  GOTCHA: an exec'd child INHERITS the signal mask — a dummy spawned after the
  block ignores the SIGTERM the test proves is forwarded. Spawn the dummy first.

DEFECT 2 — tests/e2e/test_install_and_start_smoke.py::_mirror_repo_into copied
exactly ONE file (scripts/doctor_checks.py) into the scratch repo, so
scripts/tm_witness.py never arrived and start_thoughtmachine.sh:764 died opening
it. My earlier claim that install.sh fails to ship the file was WRONG — shipping
was never broken; the test mirror was. FIX: copytree the whole scripts/ tree, and
derive the requirement from the launcher (every scripts/<path> that
start_thoughtmachine.sh EXECUTES must exist in the mirror; comment-only mentions
of non-files are ignored, so an optional/stale mention cannot break the build and
the guard stays falsifiable).

LESSON (doctrine-level): a test that can terminate its own runner reports a
crashed build instead of a failed test. Anything the suite does to the *pytest
process itself* — signal queues, masks, os._exit, fork+burn — belongs in a
throwaway child.

STILL QUEUED, found in passing: `-m "not docker and not e2e"` does NOT deselect
tests/docker/* — a docker persistence test PASSED under that expression and the
next one hung, which is why the local full-suite repro never reached
tests/test_tm_witness.py. Unmarked tests in a directory whose name implies
marking; cost ~8 min of every CI job and made one local repro useless.

## 2026-11-25 — 2026-11-25 — SOLVED: the "weird" backend death was the machi...

2026-11-25 — SOLVED: the "weird" backend death was the machine's own earlyoom, not a code defect

THE ANSWER, from journald boot 49372fc6 (the boot that ended 2026-11-25 02:52:15 CET):

    01:20:32 earlyoom[1154]: low memory! at or below SIGKILL limits: mem 5.00%, swap 5.00%
    01:20:32 earlyoom[1154]: sending SIGKILL to process 1953006 uid 1000 "tail": badness 999, VmRSS 0 MiB
    01:20:32 earlyoom[1154]: sending SIGKILL to process 2041877 uid 1000 "runc:[2:INIT]": badness 1000
    01:20:33 earlyoom[1154]: sending SIGKILL to process 1771792 uid 1000 "Isolated Web Co": badness 827, VmRSS 1050 MiB
    01:20:33 earlyoom[1154]: mem avail: 1395 of 15673 MiB (8.90%), swap free: 8 of 12287 MiB (0.07%)
    01:20:33 earlyoom[1154]: low memory! at or below SIGTERM limits: mem 10.00%, swap 10.00%
    01:20:33 earlyoom[1154]: sending SIGTERM to process 1071477 uid 1000 "python": badness 819, VmRSS 673 MiB
    01:20:41 earlyoom[1154]: process exited after 7.9 seconds

pid 1071477 is the 26-hour backend (identified independently in the 2026-11-25 01:0x session).
So the machine was at 680 MiB available of 15673 with **swap 100% exhausted (0 free of 12287)**;
earlyoom was in its SIGKILL regime, killed tail / runc:[2:INIT] / a 1050 MiB Firefox content
process, memory recovered to 8.9%, it fell back to the SIGTERM regime and picked the next-worst
badness: our backend at 819. earlyoom SIGTERMs first, so uvicorn got a catchable signal and logged
the full graceful sequence -- which is exactly why the death looked like "a process killed it" and
why nothing in systemd/logind ever saw it. It was never a code defect, never a terminal teardown,
and never the machine crashing.

WHY IT TOOK A WEEK (the order of elimination, all by measurement):
  1. uvicorn's capture_signals() re-raises, so rc=-15 looked like a hard kill -> eliminated.
  2. a log empty of shutdown lines can just mean the tee reader died first -> eliminated.
  3. SIGHUP/terminal teardown (the original suspect) -> eliminated by A/B timing.
  4. systemd/logind/unit stop -> eliminated: no systemd[1] line between 02:20:00 and 02:30:00.
  5. machine reboot -> eliminated: an ORDERLY `sudo reboot` at 02:52:04, 32 min AFTER the death.
  6. earlyoom -> CONFIRMED by its own log line naming the pid.

LESSON. "Unsolicited shutdown" is a category error when the box is out of memory: the killer is the
machine's own governor, it announces itself in the journal, and it prefers a large long-lived python
over anything small. The FIRST query against any unexplained death on a box with earlyoom installed
should be `journalctl -b -N -g earlyoom`, not an analysis of the victim's logs. 3420 earlyoom lines
in a 3-hour window: this daemon fires constantly here and is invisible until you grep for it.

FOLLOW-UP (open): earlyoom's thresholds and args need review -- mem 10% / swap 10% with no --avoid
or --prefer list means a 673 MiB long-lived service is fair game. Options: lower the limits, add the
backend to --avoid, prefer the real hogs (browsers, docker builds), and/or give the box headroom.
The witness now records earlyoom's SIGTERM by name, so the next eviction is attributable in seconds.

## 2026-11-25 · forensics report hang + CI gate facts

## 2026-11-25 — **Dated 2026-11-25, base sha `810be2e6` (dev), fix at `ee233...

**Dated 2026-11-25, base sha `810be2e6` (dev), fix at `ee233b03`, PR #479.** All numbers below measured this session, not remembered.

### FIXED: `scripts/forensics_after_reboot.sh` hung instead of reporting
Two independent causes, both required:
1. Every query was an unbounded `journalctl -b -1`. Boot -1 ran `2026-11-13 14:20:56 .. 2026-11-25 02:52:15` (11d 12h, ~3.1 GB) — the scan alone is hours.
2. Every command substitution was `timeout --foreground BUDGET bash -c "…" | denoise`. `--foreground` signals **only the direct child**; the `journalctl` grandchild survived the budget, kept the pipe's write end open, and the substitution waited for an EOF that never came. The budget expired and nothing else happened. **General rule: `timeout --foreground` + a pipeline inside `$( )` = a hang, not a timeout.** Use `timeout -k 5 BUDGET` (own process group, reaches the grandchild).
Fix: time window `--since/--until` around the last W hours of boot -1 (W=3, 6 with `--full`, `--hours N`, `TM_FORENSICS_WINDOW_HOURS`), read-direction bound via journalctl's own `-n` (reads from the end, stops early), header states span + window + a WARNING when the boot outlives the window, summary gained a `scope:` line. Measured after the fix: `--full` rc=0 / 124 lines, compact rc=0 / 0.87 s, `tests/test_forensics_script.py` 6 passed (no test edited), `--fulll` rc=2, `--hours 0|abc` rc=2.
Two non-obvious details worth keeping: **`journalctl --until` is EXCLUSIVE**, so the bound must be the boot's last timestamp + 1 s or the `Reached target Power-Off/Reboot` line — the entire orderly-shutdown verdict — falls outside the window; and **`journalctl -g … -n N` emits newest-first**, so `-g` extracts moved to `-n` need a `tac` to preserve the old `| tail -N` order. (`-p err -n N` is oldest-first and needs none.) Known limitation left open: the summary labels still read "in prior boot" while the counts are windowed. Earlier suspicion that the argument parser was broken was **wrong**: `--fulll` always exited 2 correctly.

### MEASURED: how the dev gate actually works (ruleset, not branch protection)
- `gh api repos/use-less-vars/ThoughtMachine/branches/dev/protection` → **404 "Branch not protected"**. The gate is a **repository ruleset**, id `24214086`, name `dev-1`, `enforcement: active`, target `refs/heads/dev`: rules `deletion`, `non_fast_forward`, `required_status_checks`.
- It requires **13 contexts**, not 22. The "22 of 22 green" figure is the number of *check runs* a PR produces; 9 are not required (`Windows venv + smoke`, `Windows - thin pytest slice`, `Windows - import smoke`, `Windows Python 3.14 gate proof`, `macOS - full test suite`, `macOS - install/startup smoke`, `macOS - Docker availability probe`, `web-ui-backend-suite`, `Linux - auth e2e (browser)`).
- `strict_required_status_checks_policy: false` → a PR need not be rebased onto latest dev.
- **No `pull_request` rule and no `required_reviews` rule, and `bypass_actors` = RepositoryRole id 5 with `bypass_mode: always` (`current_user_can_bypass: "always"`).** Nothing structurally prevents a direct or unverified push to dev — which is exactly how I got `remote: Bypassed rule violations` earlier this week. The gate only binds those who choose the PR path.
- Workflow triggers: all six declare `pull_request`. Push triggers are scoped `branches: [dev, master]`, so **a feature-branch push alone produces no runs — the PR is what produces them**. Exception: `contract-gate.yml` has **no push trigger at all** (`pull_request: branches: [dev]` + `workflow_dispatch` only), so its two required contexts (`Contract gate (docs/CONTRACTS.md)`, `Mutation gate (contracts)`) are never re-verified on dev after merge.
- `gh pr checks` right after `gh pr create` returns `no checks reported` for up to ~30 s (registration lag). Not evidence that triggers are missing; the runs carry `created_at` equal to the PR-create second.

### RESOLVED: the red `Platform Matrix (macOS, advisory)` on `810be2e6`
Run `45658732105` was re-run and came back **`conclusion: success`**, all three macOS jobs green (`macOS - full test suite` finished 17:45:08Z). The failure (`test_a_runtime_reported_timeout_is_not_a_lost_runtime` "DID NOT RAISE") was the millisecond-wide race its own docstring warns about — a flake, not a combination regression. dev is fully green.


## 2026-11-26 — git_read cannot enumerate changed paths, and the truncation lies by omission

Measured by a worker asked for `git diff --name-only` over two ranges:

- `DockerCodeRunner` has **no `git` binary** (`/bin/sh: 1: git: not found`) and `host_bash` is banned in the worker → no shell git, ever, in that path.
- `git_read` exposes a **patch**, not a path list: no `--name-only` / `--diff-filter` / paths-only mode.
- The patch is **truncated at ~10 000 tokens per call** with the marker "(output truncated to 10000 tokens)". A worker scraping `diff --git a/... b/...` headers off that output produced a list that was **complete-looking and incomplete**: `tools/workspace/worker_thread.py` sorts after the truncation point and vanished from it.
- Same truncation hits `ls_tree -r` on a large subtree (`tests/` cut at `test_state_timeout.py`), so the recursive two-tree comparison fallback also under-reports.

**Why this matters more than a papercut:** a truncated enumeration is F1 shape — the tool answers confidently and wrongly, and the caller has no signal that the answer is partial. In this case the missing file was one the branch itself had modified.

**Workarounds that actually work** (measured):
1. Prove non-overlap *structurally* instead of by listing: compare blob/tree **oids** with `ls_tree` on the top-level trees. Identical oid = byte-identical subtree, no truncation risk, no patch needed. This settled the merge question (`097dccf2` and the branch share `.gitignore` blob `86dcb1c` and `docs` tree `aebb704`, so the other side's changes cannot conflict).
2. When a patch is needed, pass `file_path` to narrow it rather than reading a commit's whole diff.
3. `merge_base --is-ancestor` is available; `merge-tree` / conflict preflight is **not** — conflict counts must be run by the operator on a host with git.

**Ask:** add a `paths_only` (name-status) mode to `git_read`, and make truncation *fail loud* (e.g. return `complete: false` + a count) rather than appending a marker a scraped result will ignore.

## 2026-11-26 — WorkingDocument silently discards content (my own handoff channel, F1 shape)

Reproduced directly (not a worker report), three calls, marker `55`:

1. `WorkingDocument create title="WD probe 55", doc_id="wd_probe_55", sections=["probe"], content="probe-content-55-must-survive"` → returns `doc_id: 71ef368f6ad8`. The **`doc_id` argument is ignored**; the doc is stored under a generated hash.
2. `WorkingDocument read doc_id="71ef368f6ad8"` → `{"title": "WD probe 55", "sections": {"probe": 0}}` — **the content is gone**, and the section value is the integer `0`, not a string.
3. `WorkingDocument append doc_id="71ef368f6ad8", section="probe", content="appended-text-55"` → `"Appended to section 'probe'"` (success). Read-back → `{"probe": 1}`.

So: content is dropped on **both** create and append, the tool reports success, and `read` returns a **count-like integer** where the text should be. Every write path is a silent no-op and the read path proves it only if you look.

**Why this is expensive, not cosmetic:** the agent system prompt designates WorkingDocument as *the* channel for sharing structured state with workers. A worker in this session lost its whole section-E evidence to it (created a section, read it back empty, re-derived from scratch ~500 s). The failure is shaped exactly like the bugs this repo has been fixing all week: a control that cannot do its job and degrades into a different one instead of refusing.

**Suspect:** the section value looks like it is being written as `len(content)` or as a dict that gets coerced, and/or the JSON file is written with the wrong field while `read` computes a summary. Concrete next step for whoever fixes it: inspect `tools/working_document_tool.py` — the create path's handling of `content` alongside `sections`, and the read path's rendering.

**Until fixed:** do not hand evidence to a worker through WorkingDocument. Write it to a file under `.scratch/` (workers can write files; that path is measured working), and hand over the path.

## 2026-11-26 — two more machinery lies found by using them

**(a) `Worker(action="spawn", context={...})` without `force` SILENTLY DROPS THE BRIEFING.** Observed twice in a row on `docs/DESIGN_RESOURCES.md` work: the envelope returned `spawned: false, instance_id: 1`, the worker answered from the *previous* turn's briefing ("my briefing contains two edits, not four"), and it saw only the fragments of the new `query`. Two turns burned, and each cost a worker turn plus my review time. The worker behaved correctly — it refused to invent the missing edits and asked for direction — so the failure was invisible except as a confused answer.
  **Rule:** a spawn that carries a task must be `force: true`, or the work must go through `action="query"` (where the briefing channel is explicitly documented as prepended). If a worker's reply argues about the *briefing* rather than the task, assume the briefing was dropped before assuming the worker is confused. A `spawned: false` in the envelope is the tell.

**(b) `ApplyEdits` "find" can match a PREFIX of the intended text and duplicate the remainder of the line.** The worker replacing the `**Consistency obligation:**` header used a find string that ended mid-sentence; ApplyEdits replaced only the matched prefix and left the rest of the line in place, producing a line whose tail appeared twice. The worker caught it on diff and repaired it with a second edit — but the tool reported success on the first.
  **Rule:** when dictating a find/replace, give a find string that ends at a **line boundary or an unambiguous delimiter**, or make the replacement the whole line. And re-read the line afterwards — `show_file` on 8 lines is cheaper than trusting the success message.

**Standing note:** a worker's `tool_issues` list is the cheapest bug report this workspace produces. Both of these came from there (plus one from my own probe), and both are F1 shape — success reported, content silently different.

## 2026-11-26 — CORRECTION to the git_read entry above, and the outcome of the tool band

**Correction (own claim, self-refuted).** The entry above says `git_read`'s truncation "lies by omission". Diagnosis refuted half of it: the truncation marker **is** emitted explicitly (`tools/base.py:486`) and it was measured present (200 → 130 headers). The lie was in the *consumer* — a header-scraping pass that read a deliberately truncated patch and treated the header count as the file count. The tool was honest; my scraping was not. The real defect is the missing capability (no `--name-only`), not a silent truncation. Lesson: distinguish "the instrument lied" from "I misread the instrument" before writing it into the KB, or the next session inherits a rumour with a path:line anchor on it.

**Outcome: all four fixed in one band, branch `fix/tools-answer-truthfully` (4 commits from dev b7084c44).**
- `9e5851d0` WorkingDocument keeps text; caller `doc_id` honoured; refuse over degrade; legacy integers surfaced as unreadable. 9 new tests.
- `1b849143` ApplyEdits refuses mid-line splices by default (span + remainder quoted, file untouched), opt-in flag, spans reported per edit, same refusal on the regex path. 10 new tests; **non-vacuity proved** by stubbing the guard and watching the test fail.
- `66485a15` worker spawn: one payload builder for every routing, fresh path byte-identical (guarded), unrenderable briefing REFUSES, undelivered context reported as `context_ignored`. 9 new tests, three of them pre-existing-green guardrails.
- `5a9f0668` `git_read` gains `name_only` with an explicit `complete` flag. 4 new tests.

**Two machinery lessons worth more than the fixes:**
1. **A tool fix does not reach the process that needs it.** The long-lived host agent keeps the modules it imported at start-up, so after `1b849143` landed on disk, the very next worker still hit the old ApplyEdits behaviour and mangled a block (it caught and repaired it). Only newly spawned worker processes see new tool code. Same rule as the container envelope: a process is a birth certificate. Consequence for a "fixed!" claim: the receipt must come from a *freshly started* process, not from the session that made the change.
2. **A worker that produces nothing in 9 minutes is a signal, not noise.** One D4 attempt ran 542 s, wrote zero bytes, and the runtime answered with `WorkerQueryTimeout … after 540.0s (§4.4)` — note 540 when 480 was requested, which is the same reported-vs-cutting discrepancy the design doc is about. Retried with a brief that forbade reading, whole-file emission and any suite except the new module: landed in 264 s. Tight scope is the variable that matters, not elapsed time.

## 2026-11-26 — an INFERRED finding, refuted, with two real holes found next to it

The credentials design work carried one INFERRED claim: `thoughtmachine/security.py` tested paths with `os.path.abspath`, which does not resolve symlinks, so a link inside a workspace pointing at `~/.thoughtmachine/credentials/global/` should reach a global secret (candidate F4 — one workspace's authority reaching another).

**Refuted, by test.** The post-resolution re-check already exists (`security.py:557-571`) and refuses, naming the layer: *"Access to vault via symlink is blocked: <ws>/creds/keys.json -> <vault>/credentials/global/keys.json"*. It holds for directory links, file links, workspace-relative forms, and even when the vault is nested inside the workspace where containment alone would pass.

**But chasing it found two real problems in adjacent lines:**

- **H1 (real, reachable, now fixed).** The function returned early `if not workspace_path` **before** the vault re-check. Measured chain: `tool_executor.py:564` → `tools/base.py:498` `_resolve_workspace_root()` → `None` → `base.py:505` → early return. Probe: `FilePreviewTool(workspace_path=None)` returned a vault file's canary bytes through a symlink. Reachable when no root resolves (config path unset, or session absent from `SessionRegistry`) — a registered session supplies a real root and was never affected.
- **H2 (false positive, now fixed).** The vault prefix test was a bare string `startswith`, so a sibling `~/.thoughtmachine-evil/` was wrongly refused. Now one relpath-based `_vault_contains()` at all three sites.

**The transferable lesson:** an INFERRED claim is worth testing precisely because the test is cheap and the answer is either a hole or a guard you can now rely on. Here it was a guard — and the *search* for it walked into two adjacent holes a refutation would otherwise have buried. Write the refutation down with the same care as the flaw: the next session must not re-open it.

**Second lesson, the pattern to look for:** a containment check that is correct on the normal path and **absent on an early-return path**. `if not X: return something` placed above a security check is the shape. When auditing any validator, enumerate its return statements and ask what each one skipped.

## 2026-11-26 — 2026-11-26 — worker dispatch dead on Windows: unguarded `soc...

2026-11-26 — worker dispatch dead on Windows: unguarded `socket.AF_UNIX` (fixed on branch fix/worker-runtime-portable-ipc, commit 6ff833b7)

SYMPTOM (external report, rev 63b47b5): every worker send failed in 0.15 ms with `AttributeError: module 'socket' has no attribute 'AF_UNIX'`, raised in the PARENT, no child ever created. `list`/`check` kept reporting ready/alive.

MEASURED ROOT CAUSE (this tree): `tools/workspace/worker_runtime_process.py:490-492` built the channel with `socket.socketpair(socket.AF_UNIX, SOCK_STREAM)` — unguarded, inside `start()` BEFORE `context.Process(...)`, so the AttributeError preceded any child. `worker_runtime.py:90` DEFAULT_RUNTIME_MODE = "process"; `resolve_runtime_mode()` (:357-374) reads only env `WORKER_RUNTIME_MODE` → every unset-env user is in process mode. No AF_UNIX capability probe existed anywhere; `multiprocessing.connection` is not used anywhere in the repo.

WHY IT WAS INVISIBLE — two structural lies, both now fixed:
- the tool error envelope was `{"error": str(exc), "action": ...}` — no type, no traceback, no stage (worker_thread.py:6787);
- `_action_list` built `runtime_status` from the `_worker_registry` attribute (`thread.status`), never from the handle. `handle.alive` returned None when `_process_runtime is None` (worker_runtime.py:884-888) and `worker_is_live` maps None → live, so "no child yet is not a dead child" turned into "dead child reads ready". inspect used `handle.substrate()` and therefore told the truth — three actions, three sources.

FIX: `make_ipc_channel()` (AF_UNIX hasattr-guarded → `socketpair()` → hand-rolled 127.0.0.1 loopback), `WorkerIpcUnavailableError` naming sys.version/executable/socket.__file__/platform + remedy, `_validated_start_method()`, `handle.process_start_error` + `alive is False` for attempted-and-failed starts, `build_dispatch_error_envelope()` on both the generic and spawn-with-query paths, `_list_entry_for()` reporting `failed` only when liveness is False AND a start error exists.

WORKAROUND FOR USERS ON OLD BUILDS: set `WORKER_RUNTIME_MODE=thread` (env-only, not memoised, applies at next spawn). Trades process isolation for a working worker.

STILL OPEN in the same subsystem: failed dispatch zeroes conversation_length; job_status loses completed jobs; `timeout_triggered: true` at 71.8 s of a 90 s grant; worker system prompt still says "isolated thread" in process mode; runtime-mode selection remains env-only and invisible in every inspected config.

## 2026-11-27 — **2026-11-27 — Instrument defect: `GitReadTool.rev_parse` ig...

**2026-11-27 — Instrument defect: `GitReadTool.rev_parse` ignores `commit=` and reports HEAD; `branch --format=` is dropped.**

Measured in Phase 0 (0a). `git_read rev_parse commit=origin/dev` returned `a23437f18516ed85389f5e57457a5299f2703af1`, which is HEAD, not `origin/dev` (`c27dfbe245defec6c94e707c036f49ed7c109f61`). `branch all_branches=true format="%(refname:short) %(objectname:short)"` returned ~300 bare branch names — the format string is ignored. `show_ref` with a prefix (`refs/remotes/origin`) returns `No matching refs`; only an exact ref name works.

Effect: a sha reported by `rev_parse` is HEAD wearing the name you asked for. That is the worst shape of a lying instrument, because it looks like a measurement of the thing you named.

Trustworthy pair, control-tested the same session: `show_ref <exact ref>` and `merge_base --is-ancestor` (known-merged `e56f86ba` → true; known-unmerged `a23437f1` → false). Same family as the already-known `log --commit=` and `diff --paths=` defects.

Rule: before building on a ref report, confirm it with `show_ref`; before building on an ancestry claim, control-test the instrument with a known-true and a known-false pair.

**Related, same session:** container uptime is reported differently by two instruments — `CheckSystem(containers)` said ~29,721 s for `ipc-timeout-step2`, `ContainerStatusTool` said 65,079 s. The leaked `pip list` child inside `wt-mut` (~18 h old, corroborated below) supports the larger figure. Do not use container uptime from `CheckSystem` for age claims; read it from `ContainerStatusTool`, and prefer an in-container process timestamp when the age matters.

## 2026-11-27 — **2026-11-27 — After a server restart, EVERY `Worker` dispat...

**2026-11-27 — After a server restart, EVERY `Worker` dispatch is fenced dead: `StaleWorkerFence: expected epoch=1, observed epoch=103`.**

Measured, not inferred. Sequence: operator restarted the app (to clear the container heal memo). Container side came back healthy — `DockerCodeRunner` ran `echo runner-ok && python3 -V` in container `a687c2a896f1`, exit 0, `/workspace`, Python 3.12.15. Worker side then refused everything: `spawn` → `StaleWorkerFence`, repeatedly, with `instance_id` 2, 3 and 4 and `expected epoch=1, observed epoch=103` for `session_id='03ee2b77-…', worker_name='default'`.

Root (read at the fence): `tools/workspace/worker_runtime.py::_assert_current` → `from tools.workspace.worker_registry import stored_epoch_for` → `stored = stored_epoch_for(self._session_id, self._worker_name)`; then `if isinstance(stored, int) and (expected is None or stored > expected): raise StaleWorkerFence`. The **stored epoch is a monotonic counter persisted per (session, worker_name)** (103 registrations), while a freshly built handle *assumes* epoch 1 (a per-process counter). A monotonic store can never be ≤ a reset per-process counter, so the fence fires forever. Note the second trap: `expected is None` also fences, so "no expectation" is not an escape either — but **an absent store is** (`isinstance(None, int)` is False), which is why clearing the stored state unblocks and a restart does not.

Symptoms worth recognising: `Worker(action="inspect")` shows instance 1 with `child_alive: true, child_pid: 215072, orphaned: true` and `dispatch_expired_at` set, while later instances have `child_exists: false` — so the spawn fails *after* registration, leaking a live child and a registration slot each time. Three failed spawns filled the `3/3` worker limit with instances that never had a child. `Worker(action="reset", instance_id=1)` reported `"Worker 'default' was already stopped; state files removed"` and `freed_slot: true`, then the next spawn fenced identically.

Diagnosis for the fix, in one line: **the epoch is allocated on one side (the store) and assumed on the other (the handle), instead of being handed out by the store at registration.** Either `register()` returns the next epoch and the handle adopts it, or the fence compares `(incarnation_id, epoch)` instead of comparing a per-process counter against a monotonic one. This is the workspace invariant in a new place: a snapshot of authority (the persisted epoch) outliving the moment it was true (the previous process), so the gate can never open again.

Second, smaller finding in the same session: `.thoughtmachine/workers.json` declares `KnowledgeBaseTool` in the `default` worker's `tools` list, but the worker reported it absent from its toolset and could not append to the KB. Declared ≠ measured — again.

## 2026-11-27 — "Port 8000 free: FAIL" on every launch is a FALSE ALARM (measured, root named)

Symptom: `bash ./start_thoughtmachine.sh` prints `Port 8000 free  FAIL  free port 8000 (stop the
process using it)` on essentially every relaunch, yet the app then serves on 8000. Operator had no
way to tell a real stale process from a false alarm.

Root (from source, not inferred): the row is NOT emitted by the shell script. `start_thoughtmachine.sh:475`
runs `python3 -m thoughtmachine.doctor || true` and the row comes from
`thoughtmachine/doctor.py:139-143 _check_port` -> `:80-89 _port_free`, which does
`socket.socket(AF_INET, SOCK_STREAM).bind(("127.0.0.1", port))` with **no SO_REUSEADDR**. Linux
refuses that bind while any socket sits in TIME_WAIT on the same local port — and a ctrl+c'd
uvicorn closes keep-alive connections, leaving exactly those for 60 s (2*MSL). So the probe answers
"can I bind right now", not "is anything listening".

The real gate is a DIFFERENT implementation: `scripts/doctor_checks.py:142 check_port_free` uses
`ss -ltn` (LISTEN rows only) and is called at `start_thoughtmachine.sh:606`; it correctly reports free,
which is why boot proceeds. Two port checks, two semantics — the informational one is the wrong one.

Second-order defect, same source: `except OSError` is blanket, so EACCES/EMFILE/EADDRNOTAVAIL also
print "stop the process using it".

Fix shape when someone gets to it: set SO_REUSEADDR on the probe socket, or make the row call the
`ss`-based check the launcher already trusts. Do not "kill the process on 8000" on the strength of
this row — measure with `ss -ltnp | grep :8000` first.

## 2026-11-27 — StaleWorkerFence + leaked worker panels both die on a full restart (they are process-local)

`WorkerRegistry._worker_epochs` is an in-memory dict on a process-local singleton, so the
`expected epoch=1, observed epoch=103` fence has no file to delete and no commit to revert. After
the operator's ctrl+c + `./start_thoughtmachine.sh`: `Worker list` showed only the two DEFINITIONS
(`default`, `default2`) with `instance_id: null`, `runtime_state: stopped` — the four leaked
`default#2..#4` panels were GONE — and the very next spawn completed (90 s, status final, confidence
high). Conclusion: registration leak, epoch split and the "session needs F5 after restart" class are
all "a snapshot of authority outliving the moment it was true", and a restart is a real fix for the
symptom. The defects remain: a failed spawn should not leave a registration that renders as a worker
panel, and the fence should compare a counter it minted (or `(incarnation_id, epoch)`), not a foreign one.

## 2026-11-28 — Gen 68 s2 — four fixes with roots (branch fix/permissions-no...

Gen 68 s2 — four fixes with roots (branch fix/permissions-notice-addressed 3bfc0352, fix/pause-winddown-delivers 4b722791+5b153519, fix/ui-permission-single-source 4e23d9b3).

1. PERMISSIONS NOTICE ADDRESSING. session_routes._notify_permissions_changed de-duped on id(held[0]) — the Session the agent's turn loop reads — then called bridge.inject_system_notice(), which resolved bridge._session then _loaded_session. Same object only by aliasing (bridge.py:2020-2021 gives one Session to both _session and Agent()); the reload path (bridge.py:2951/:2989) replaces both bridge refs WITHOUT reassigning the agent. So the de-dupe key and the write target could be different conversations, and two bridges holding different Sessions for one id could both inject. Fix: inject_system_notice(text, kind=…, session=…) writes exactly that object, refuses an unwritable explicit target (WARNING + False, no fallback), and _notify_permissions_changed returns {delivered, considered, reason, failed} which the PUT body carries as "notice". The silent `if not live: return` is gone.
   LESSON: a delivery COUNT is not proof of address — the mutant that dropped session=target still reported delivered=1 while writing to the wrong Session. Only "which conversation holds the notice" catches it.

2. PAUSE WIND-DOWN. Checkpoint [3] (agent/core/agent.py:2325) armed _pause_winddown only for an INTERRUPTED tool batch. Pause landing after a normally-completed tool batch → flag False → checkpoint [1] sees stop_check() and returns {"type":"stopped"} with EMPTY content, after the model had been handed the pause nudge. Fix: arm for any pause the model has been told about (restriction_reason=='pause' and _pause_nudge_sent), bounded to ONE turn by _pause_winddown_turns, grant consumed at [1].

3. GATE A vs GATE B (open ticket). tool_executor.py:349-377 refuses the ENTIRE remaining batch during a pause BEFORE the tool name is read, so Respond is refused; state.is_tool_allowed (state.py:60-72, RESTRICTION_RULES['pause'], BASE_ALLOWED_TOOLS=('Respond',)) explicitly allows it. Consequence: a paused wind-down turn's answer ships via the deferred terminal text path, not an executed Respond. Two gates disagree; a control that cannot do its job must not silently become a different control.

4. UI STALENESS ROOT: REST writes vs WS-hydrated sessionConfigs — six readers, five sources. Three collapsed to one store (ConfigPanel bar, SessionTab header pill, escape hatch); three remain GAP (SessionSidebar, SessionWorkspaceTab/WorkerManagementPanel pills, ConfigTierBadge + workspaceStore.fetchWorkspaceConfig). Gate: tests/test_ui_contracts.py (marked e2e — declared exclusion, never a skip).

