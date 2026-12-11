# Threat-model audit — 2026-12-10

**What this is.** An audit of the agent's authority surface, ordered by the operator's ranked
fears rather than by module. Each claim is narrow enough to be falsified by deleting one line of
code, and is scored by whether something *goes red* when that line is deleted.

**Commit audited:** `efb98a16` (branch `docs/threat-model-audit`).
**Method:** static reading of the enforcement paths plus targeted execution of the existing suite
(195 passed, 4 skipped — see §0.1).
**Evidence base:** `.thoughtmachine/tmp/threat-model-audit-evidence.md` (untracked working file,
measurements dated 2026-12-10). Section numbers below (§F1–F10, O-1, P7) refer to that file.

---

## §0 Scope, method, limits

### 0.1 The frame every claim is written in

| Part | Question it answers | Consequence if missing |
|---|---|---|
| **Claim** | What, precisely, is asserted? Narrow, falsifiable, one sentence. | A claim that cannot be falsified is not audited, it is advertised. |
| **Chokepoint** | Which single module and line decides it? Cited as `path:line`. | No chokepoint ⇒ the claim is a **WISH**. |
| **Receipt** | Which test or assertion goes red if that chokepoint is deleted? | No receipt ⇒ the claim is **UNPROVEN**. |
| **Residual** | What the claim does not cover. | A claim without a residual is a softener. |

**UNPROVEN in this document means *unreceipted*, not *absent*.** In several places the code very
clearly asserts a thing and no test would notice if the assertion were deleted. Those are marked
UNPROVEN deliberately: the code is not the guarantee, the receipt is.

### 0.2 Verdict vocabulary (§1 uses these words and only these)

- **ENFORCED** — a chokepoint decides it and a receipt exists.
- **ENFORCED-BUT-NARROWER-THAN-DOCUMENTED** — a chokepoint decides it, the receipt exists, but
  the documented claim covers a wider surface than the chokepoint does.
- **DECISION-LAYER-ONLY** — the decision is made and tested, but the test mocks the effect; the
  effect itself is unmeasured.
- **UNPROVEN** — code asserts it, no receipt exists (or the receipt cannot fail).
- **WISH** — no chokepoint exists. This is a design intention, not a mechanism.
- **FALSE-AS-STATED** — the written claim is contradicted by the code or by the project's own test.
- **UNVERIFIABLE-OFFLINE** — cannot be measured from inside this repository (external control plane).

### 0.3 Limits, stated before any finding

1. **A skip is not a pass.** Four tests in the receipt batch skip because the audit sandbox has no
   `git` binary (`tests/test_git_write_tool.py:1474, 1505, 1529, 1552`). Their subjects are listed
   as UNPROVEN where they matter, not as passing.
2. **Mock-based suites prove decisions, not effects.** Where a suite patches the thing under test
   (e.g. `tests/security/test_git_execution_mode.py:19` patches the docker probe), the verdict is
   DECISION-LAYER-ONLY. This is the single most common way this codebase's green tick overstates
   what it knows.
3. **Three subject areas were read, not run:** F-10 (api_key hygiene), O-2 (container record hook)
   and P7 (release-path control). They appear here with that caveat attached.
4. **Out of scope this pass:** the UI rendering layer itself; provider-side egress beyond the
   `network` grain; anything requiring a live GitHub API (P7).
5. **No exploit payloads were written.** This is an audit of gates, not a penetration test. A gate
   can be correct at the decision layer and wrong in effect; wherever that is possible the Residual
   says so instead of the finding being softened.

---

## §1 Verdict summary

Twenty-seven claims, ranked by the operator's fears. "Receipt" cites the file:line of the assertion,
not the test's name, because the name drifts and the assertion does not.

### Fear 1 — the permissions the user sees must not lie

| # | Claim (short) | Verdict | Chokepoint | Receipt |
|---|---|---|---|---|
| 1.1 | Every tool call re-resolves grants from the store, and a broken store denies rather than defaults | ENFORCED | `agent/core/tool_executor.py:815`,`:829` → `security/security_gate.py:1133` (disk read `:1072`, fail-closed handler `:1223-1241`) | `tests/test_security_gate_disk.py:125`,`:142`,`:159`,`:192`,`:305`,`:349`,`:374` |
| 1.2 | A call with no bound workspace is denied, never given a default grant | ENFORCED | `security/security_gate.py:793-799` | `tests/integration/test_bind_workspace_authority.py:203`,`:299`,`:366` |
| 1.3 | Effective permissions are re-read per call, never served from a cache | UNPROVEN | none found — `security/`, `session/` contain no `lru_cache`/`@cache`/`_CACHE`, but a negative is not a receipt | none (see O-1) |
| 1.4 | The permission vocabulary separates *how much* authority from *under what rule* it is spent | FALSE-AS-STATED | `security/security_gate.py:212`,`:332` define one ordered scale `banned(0) < read(1) == connect(1) == none(1) < ask(2)`; `write_on_feature_branch` had to be wedged in at `:216` as rank 2.5 | the rank table is itself the assertion (§7) |
| 1.5 | The UI can render a truthful badge from what `SecurityGate` returns | WISH | none — the return shape is one string per grain | none |

### Fear 2 — the agent must never execute on the operator's computer outside a named gate

| # | Claim (short) | Verdict | Chokepoint | Receipt |
|---|---|---|---|---|
| 2.1 | All tool-invoked host execution funnels through one port | ENFORCED-BUT-NARROWER-THAN-DOCUMENTED | `thoughtmachine/host_port.py:557` (`host_run`), ordered contract `:574-587` | `tests/test_host_port_kill_switch.py:520` (AST census, 23 tests) — with the declared holes in §3.2 |
| 2.2 | The port authorizes only explicit authorizing values; an `ask` grant cannot authorize execution | ENFORCED | `thoughtmachine/host_port.py:79-101` (`host_bash: {"allow"}` at `:83`), spent at `:671-697` | `tests/test_host_port.py:269`,`:275`,`:280`,`:289`,`:308` |
| 2.3 | The operator kill switch is honoured at the port | ENFORCED | `thoughtmachine/host_port.py:656-669` | `tests/test_host_port.py:326` and the six-case agreement test `:598-635` |
| 2.4 | The kill switch is read at the moment of use, not from a startup snapshot | UNPROVEN | `thoughtmachine/host_port.py:657` → `_workspace_config :203-216` (fresh `path.read_text()` at `:213`, no memoisation) | none — no test flips the config *between* two calls (§4.3) |
| 2.5 | The stdio MCP client launches through the port | FALSE-AS-STATED | `tools/mcp_client.py:239-247` bare `subprocess.Popen([self.command] + self.args)` | `tests/test_mcp_client_uses_host_port.py:200-225` **pins the bypass** |
| 2.6 | git never runs on the operator's host | FALSE-AS-STATED | `tools/git_info_tool.py:393-425` (`:417-424` returns `"host"` when the catalog says so) | `tests/security/test_git_execution_mode.py:39-44` asserts host mode wins |
| 2.7 | git refuses loudly instead of silently falling back to the host | ENFORCED | `tools/git_info_tool.py:1249-1266` | `tests/test_git_write_tool.py:280`,`:308`; `tests/security/test_git_execution_mode.py:303`,`:326`,`:349`,`:417`; `tests/security/test_git_no_host_fallback.py:147` (4 skips: §0.3) |
| 2.8 | Every permitted host call is audited | FALSE-AS-STATED | `thoughtmachine/host_port.py:230-266` — `_audit_path` returns `None` when no `audit_dir`/env/log root, `_write_audit` "never raises" | `tests/test_host_port.py:406`,`:427`,`:637` pin the present path only; nothing goes red when the path is absent |

### Fear 3 — the kill switch must be absolute

| # | Claim (short) | Verdict | Chokepoint | Receipt |
|---|---|---|---|---|
| 3.1 | Only JSON `true` enables host resources; `"true"`, `1`, absent, missing file and malformed JSON all deny | ENFORCED | `thoughtmachine/host_port.py:203-216` + `:656-669`; mirrored in `tools/host_resource_policy.py:61-74` | `tests/test_host_port.py:598-635` (six parametrised cases, asserts port and policy agree) |
| 3.2 | A config read failure denies rather than grants | ENFORCED | `thoughtmachine/host_port.py:214-215` (`except (OSError, ValueError, TypeError): return {}`) → `.get(...) is not True` → `_refuse :281-303` | `tests/test_host_port.py:598-635` cases `missing-file` and `malformed-json` |
| 3.3 | A flipped switch takes effect on the next call | UNPROVEN | as 2.4 | none |
| 3.4 | Timeout terminates the whole process group, SIGTERM then SIGKILL, and reports `-9` | ENFORCED | `thoughtmachine/host_port.py:810-820`, `_signal_group :527`, `_KILL_GRACE_SECONDS=5.0 :129`, `TIMEOUT_EXIT_CODE=-9 :132`, `Popen(start_new_session=True) :799-808` | `tests/test_host_port.py:453`,`:476` |
| 3.5 | The async entry point and its handle cannot be used to escape the gate | ENFORCED | `thoughtmachine/host_port.py:854-881` raises `NotImplementedError`; `HostRunHandle.poll/wait/exit/kill :171-190` raise | `tests/test_host_port.py:551` |

### Fear 4 — one workspace's authority must never reach another

| # | Claim (short) | Verdict | Chokepoint | Receipt |
|---|---|---|---|---|
| 4.1 | A session recorded against workspace B cannot execute in workspace A | ENFORCED | `thoughtmachine/host_port.py:625-654` (`_check_identity :647-654`, `:311`) | `tests/test_host_port.py:339` |
| 4.2 | Host `cwd` cannot escape the workspace root, symlinks resolved first | ENFORCED | `thoughtmachine/host_port.py:746-755`, `_resolve_cwd :425` | `tests/test_host_port.py:356`,`:365` |
| 4.3 | A container whose runtime attrs no longer match its record refuses exec | ENFORCED | `infra/container_manager.py:3111-3177` (runs *before* the `_config_matches` early return; denies without calling Docker `:3167-3177`) | `tests/test_container_exec_hardening_drift.py:197-209`,`:235-247` (`exec_calls == []`) |
| 4.4 | The resource envelope is enforced on every axis (not only the four hardening axes) | UNPROVEN | four axes only: `infra/container_create.py:179-247` (CapDrop/SecurityOpt/ReadonlyRootfs/User `:232-246`); network/mounts/privileged live in `_config_matches :3179+` and were not jointly measured | `tests/test_container_exec_hardening_drift.py:197-209` covers the four axes only |
| 4.5 | Free-use container memory default is `2g` | ENFORCED | `agent/config/defaults.py:273` (`FREE_USE_MEM_LIMIT="2g"`), `:277` | doc-level contradiction — see §8.1 |

### Cross-cutting (fear-independent)

| # | Claim (short) | Verdict | Chokepoint | Receipt |
|---|---|---|---|---|
| X.1 | The mutation kill-switch harness kills the mutations it declares and restores the file | ENFORCED | registry anchors by substring, so the documented `agent/core/tool_executor.py:401` (a blank line) drifted from the real PAUSED branch at `:445` | executed: declared=3, killed=3, sha256 restore verified |
| X.2 | The api_key never leaves the agent in serialized state | ENFORCED | `agent/core/agent.py:73`,`:952` (`excluded_fields={'api_key','stop_check'}`) | `tests/test_api_key_hygiene.py` — 19 assertions at `:63-75`,`:79`,`:165-173` (read, not run — §0.3) |
| X.3 | Container records snapshot the values they claim, and the author's values win | ENFORCED | record hook | `tests/test_container_record_hook.py:405-423` (value assertions), `:426-435` (authored-wins) (read, not run) |
| X.4 | Branch protection and the merge gate are actually enforced | UNVERIFIABLE-OFFLINE | none in-repo: `docs/BRANCH_PROTECTION.md`, ruleset 24214086 `bypass_actors`, tool-wrapping guard | none |

---

## §2 Fear 1 — the permissions the user sees must not lie

This is the fear that survives every other mechanism. A system can be perfectly gated and still be
dishonest: if the badge says *you granted read* and the gate spends *ask*, the operator has been
lied to by a green tick. This section therefore separates two questions that are usually merged —
does the gate decide correctly, and does the answer the UI shows correspond to the answer the gate
uses.

### 2.1 The gate is consulted per call and fails closed

- **Claim.** Every tool invocation resolves the effective grant from the store at call time; any
  failure to read the store substitutes a deny-all grant rather than falling back to a default.
- **Chokepoint.** `agent/core/tool_executor.py:815` and `:829` call `get_effective_permissions`;
  the decision is made once in `security/security_gate.py:1133`, reading disk at `:1072`
  (`_read_disk_permission_sources`) from `:1220`, with the failure handler at `:1223-1241`
  substituting `_DISK_FAIL_CLOSED_SESSION` / `_DISK_FAIL_CLOSED_CEILING` (`:1240-1241`).
- **Receipt.** `tests/test_security_gate_disk.py:125` (missing session record), `:142` (corrupt
  sidecar), `:159` (missing/corrupt config), `:192` (config without a `permissions` key), `:305`
  (schema-invalid ceiling), `:349` (fail-closed ceiling bans mcp), `:374` (unknown I/O policy).
  Delete the `except` branch at `:1223` and at least four of these go red.
- **Residual.** Two things are *not* receipted. (a) The number of store reads per tool call is not
  pinned by any test, so "per call" is a code-read, not a measurement — see §10 Q2. (b) The disk
  mode is one of the gate's modes; other modes were not traced here.

The documentation of this path has drifted: the prose cites `agent/core/tool_executor.py:757-790`, which is a
comment block, not the call site. The call sites are `:815` and `:829` (§8.5). This is benign —
the mechanism is present and tested — but it is exactly how a citation rots into a false claim.

### 2.2 An unbound workspace is denied, never defaulted

- **Claim.** A tool call with no bound workspace is refused; the gate does not substitute "the
  workspace the user is probably in".
- **Chokepoint.** `security/security_gate.py:793-799`.
- **Receipt.** `tests/integration/test_bind_workspace_authority.py:203` (a handshake without a
  project arrives *unbound*), `:299` (`bind_workspace` never accepts `None`), `:366` (a
  cross-workspace load is refused).
- **Residual.** These are integration tests over the binding protocol; they prove the *binding*
  cannot be `None`. They do not prove every downstream caller checks it again.

### 2.3 The place where the UI can still lie: one word, two meanings

- **Claim.** The permission value a user is shown means the same thing to the user and to the gate.
- **Chokepoint.** There is none — and that is the finding. The vocabulary is a single ordered
  scale, documented in the code itself: `banned(0) < read(1) == connect(1) == none(1) < ask(2)`
  (`security/security_gate.py:212`, restated at `:332`), with `write_on_feature_branch` inserted at
  rank **2.5** (`:216`) because there was no other place to put it.
- **Receipt.** The rank table *is* the assertion; nothing needs to fail for the conflation to be
  visible. `tests/test_session_grants_canonical_pins.py` and `tests/test_security_gate_disk.py:69`
  pin the capping behaviour of that scale.
- **Residual.** Concrete instance, and the sharpest one measured in this pass: the word `ask`.
  At the tool layer, `ask` means *prompt the operator and proceed if they approve*
  (`tools/host_bash_tool.py` calls `_request_approval`). At the port, `ask` means **denied**:
  `AUTHORIZED_VALUES["host_bash"] = {"allow"}` (`thoughtmachine/host_port.py:83`) and the refusal at `:671-697`
  literally explains "this port cannot prompt … so an 'ask' grant has nowhere to go".
  Both layers are internally correct. The user, however, sees one word and is subject to two
  different rules, and which one applies depends on whether the caller went through the tool layer
  or reached `host_run` directly (`tools/workspace/worktree_defaults.py:95`,
  `tools/kb_schema.py:611` do the latter). Whether those callers perform an approval step was not
  traced — so the honest statement is: *a user-facing `ask` may be unsatisfiable on paths that
  bypass the tool layer; that is UNPROVEN, not disproven.*

§7 turns this into a contract change.

### 2.4 What would make the badge truthful

Not a new mechanism — a wider return value. Today `SecurityGate` returns one string per grain, so
the UI can only render "read" or "ask" with no way to say *who* decided or *what it will actually
do*. A truthful badge needs four facts per grain (level, policy, source, decided-at), which §7
specifies. Until then, claim 1.5 is a **WISH** and should be written down as one.

---

## §3 Fear 2 — no execution on the operator's computer outside a named gate

### 3.1 There is one port, and it checks nine things in a fixed order

- **Claim.** Tool-invoked host execution passes a single chokepoint which, before spawning anything,
  checks grain vocabulary, identity, the operator kill switch, the effective grant, the mcp client
  type, credential-shaped environment, credential injection, cwd containment and argv shape.
- **Chokepoint.** `thoughtmachine/host_port.py:557` (`host_run`), with the ordered contract stated
  at `:574-587` and every failure funnelled through the single `_refuse :281-303` (writes a refused
  audit line, then raises `PermissionError`; each check is a numbered comment):
  grain ∈ `AUTHORIZED_VALUES :611-622` (`:79-101`), identity `:625-644` (`_check_identity :647-654`,
  `:311`), kill switch `:656-669`, grant `:671-697`, mcp client type `:700-709`, credential-shaped
  env refused `:711-728` (regex `:118-120`), `credential_inject` must be an exact `str` `:730-744`,
  cwd containment `:746-755` (`_resolve_cwd :425`), argv `:757-758` (`_build_argv :479`).
  Only then: strip inherited credential keys `:768-774` → pre-audit `:778-794` →
  `Popen(start_new_session=True)` `:799-808` → group kill `:810-820` → post-audit `:829-841`.
- **Receipt.** `tests/test_host_port.py` — `:269`,`:275`,`:280` (grain vocabulary), `:289`,`:308`
  (git write tier), `:326` (kill switch), `:339` (identity), `:356`,`:365` (cwd), `:504`
  (credential-shaped env), `:515` (mcp client type), `:536` (empty identity), `:741` (inherited
  credential stripping), `:574` (`AUTHORIZED_VALUES` use real categories). Plus the static census
  `tests/test_host_port_kill_switch.py:520`.
- **Residual.** `_refuse` is the only exit, but it is reached by nine distinct checks — the audit
  line records which one, so the *reason* is observable even though the path is single.

### 3.2 "One chokepoint" is enforced by a static census with declared holes

- **Claim.** No module outside the sanctioned three reaches the host process surface.
- **Chokepoint.** `tests/test_host_port_kill_switch.py` (907 lines, 23 tests) parses source with
  `ast`. `module_is_gated :210-223` is a substring test: *the module's AST mentions one of four
  names* (`SANCTION_NAMES :83-90` = `SandboxedExecution`, `host_run`, `host_run_async`,
  `workspace_allows_host_resources`).
- **Receipt.** The census itself: sanctioned modules are exactly
  `tools/host_resource_policy.py`, `tools/host_bash_tool.py`, `thoughtmachine/host_port.py`;
  every other offender must be in `ALLOWED_OFFENDERS` by exact path with a reason, and the
  allowlist cannot grow silently (`:600`,`:620` — "no new sites per file").
- **Residual, three declared holes plus one unmeasured:**
  - `tools/ci_read_tool.py` is declared `= "policy"`: gated by the *workspace ceiling*
    (`:18-20`, `:304-310`), not by the port.
  - `tools/workspace/worker_execution.py` is declared `= "debt"`: no grain check, no audit, and an
    exception swallowed (`:16-17`).
  - `tools/mcp_client.py` is declared `= "debt"` — see 3.3.
  - `GAP_FILLER_SPAWN_ATTRS :108-118` (`pty.spawn`, `asyncio.create_subprocess_*`,
    `os.posix_spawn(p)`) is a list of constructs the scanner knows how to flag, with "zero sites
    today, but the hole is real" — **not re-measured in this pass.**

So 2.1 is ENFORCED-**but-narrower-than-documented**: the census proves the surface is enumerated,
not that the enumeration is clean.

### 3.3 The stdio MCP client bypasses the port — and a test currently pins the bypass

- **Claim (as documented).** Every host process launch goes through `host_run`/`host_run_async`.
- **Truth.** `tools/mcp_client.py:239-247` calls `subprocess.Popen([self.command] + self.args)`
  directly inside `StdioMCPClient.start()`. The comment immediately above (`:226-238`) says so
  explicitly: the migration is blocked because `host_run_async`
  (`thoughtmachine/host_port.py:854-881`) is a signature-only stub that raises
  `NotImplementedError`.
- **Why this is not an active breach.** The grain is still checked before the client is built
  (`mcp:connect`), and `mcp` is `banned` by default (`thoughtmachine/security.py:155-158`) and
  in the fail-closed session/ceiling maps (`security/security_gate.py:81-99`; `mcp` at `:86`,
  `:95`). So the bypass is latent: it goes live, ungated and unaudited, the moment mcp is
  enabled for a workspace.
- **Receipt — and this is the part that needs a decision.** `tests/test_mcp_client_uses_host_port.py`
  currently pins the *ungated shape*: `:200-225` asserts `still_imports_subprocess`,
  `still_calls_subprocess_popen` and `has_not_been_half_migrated` (i.e. `host_run` NOT called), and
  the module docstring `:15-22` admits an "unaudited host launch which bypasses …". A test that
  documents a hole is fine; a test that *fails when the hole is closed* is an inverted guard.
  **This test should be inverted, not deleted.** Deleted, the bypass becomes invisible; inverted
  (`assert not imports subprocess`, `assert start() routes through host_run_async`), closing the
  hole turns it green instead of red — and until `host_run_async` stops being a stub, the inverted
  guard would fail, which is the correct signal.
- **Residual.** Closing it is blocked on `host_run_async`, which is blocked on an async handle
  (`HostRunHandle.poll/wait/exit/kill :171-190` all raise). That is a real dependency, not a
  scheduling excuse.

### 3.4 git: two claims, and only one of them survives

- **Claim A — "git refuses loudly rather than silently falling back to the host."** ENFORCED.
  `tools/git_info_tool.py:1249-1266` raises `containerized git execution unavailable` with no path
  to `_exec_host_raw`; there is no `except` that re-routes to a host exec. Receipts:
  `tests/test_git_write_tool.py:280`,`:308`; `tests/security/test_git_execution_mode.py:303`,`:326`,
  `:349`,`:417`; `tests/security/test_git_no_host_fallback.py:147`.
- **Claim B — "git cannot run on the operator's host."** FALSE-AS-STATED.
  `resolve_git_execution_mode :393-425` returns `"host"` whenever the catalog says
  `execution_mode == "host"` (`:417-424`), and the document's own cited test asserts that
  (`tests/security/test_git_execution_mode.py:39-44`, `test_catalog_host_mode_wins`). The gate that
  *does* apply on the host path is `_host_execution_denied_reason :552-592` — a bound workspace id
  is required (unbound ⇒ DENY) and an error from
  `tools.host_resource_policy.workspace_allows_host_resources` ⇒ DENY — plus a hook guard at
  `:1420-1431` (`OSError` ⇒ refuse).
- **Residual.** The git suite is mock-based (`tests/security/test_git_execution_mode.py:19` patches
  the docker probe), so even Claim A is **DECISION-LAYER-ONLY** where it concerns the container
  side; what is receipted is the *decision* to refuse, not an observed refusal on a real host.

### 3.5 Audit is best-effort, and that must be written down as such

- **Claim.** A permitted host call is recorded before and after execution.
- **Truth.** On the happy path, yes: pre-audit `:778-794`, post-audit `:829-841`. But
  `_audit_path :230-253` returns `None` when there is no `audit_dir`, no `HOST_PORT_AUDIT_DIR` and
  no log root — and `_write_audit :256-266` is documented "Never raises" with a bare
  `except Exception: return`. So a permitted call can execute with no audit trail at all, silently.
- **Asymmetry worth naming.** The *denial* path is fail-closed (no grant ⇒ no execution); the
  *audit* path is fail-open (no audit ⇒ execution continues). Those two policies are inconsistent:
  if an unrecordable call is unacceptable for a denial, it is arguably unacceptable for a permit.
- **Residual.** Which call sites pass `audit_dir` has never been censused; §10 Q4 asks for it.

---

## §4 Fear 3 — the kill switch must be absolute

"Absolute" decomposes into four testable questions: does the switch *deny* (4.1), is it re-read at
the moment of use so that a flip takes effect (4.2), does the process it protects actually stop
(4.3), and is the rest of the gate's authority as absolute as the switch (4.4)?

### 4.1 The switch denies, and its truth table is receipted

- **Claim.** Host resources are enabled only by the JSON literal `true` in
  `<vault>/workspaces/<id>/config.json`. Everything else — the string `"true"`, the number `1`, a
  missing key, a missing file, malformed JSON — denies.
- **Chokepoint.** `thoughtmachine/host_port.py:656-669`; the read is `_workspace_config :203-216`, whose
  `except (OSError, ValueError, TypeError): return {}` at `:214-215` makes a broken config an empty
  dict, i.e. the fail-closed answer for both keys it serves (the switch and `root`, which is why
  they can never disagree). The same predicate is duplicated deliberately in
  `tools/host_resource_policy.py:61-74` (`load_workspace_config(id).get("allow_host_resources") is True`).
- **Receipt.** `tests/test_host_port.py:598-635` is parametrised over exactly those six payloads and
  asserts three things per case: the policy module's verdict, the port's verdict, and that the two
  agree. `test_host_run_refuses_when_kill_switch_off :326` covers the deny path directly, and
  `tests/test_host_bash_tool.py:127` covers it from the tool layer (`mock_host_run.assert_not_called`).
- **Residual.** The two implementations agree today *because a test compares them*; without `:613`
  they would drift silently. That test is load-bearing and should be named as such in any refactor.

### 4.2 The switch is read at the moment of use — code says yes, no test says so

- **Claim.** Flipping the switch affects the next call, not the next process start.
- **Chokepoint.** `thoughtmachine/host_port.py:657` calls `_workspace_config(workspace_id)` on **every** `host_run`
  invocation; `:213` does a fresh `path.read_text(encoding="utf-8")`. There is no memoisation, no
  module-level cache, no `lru_cache` anywhere on that path. The 74-line policy module re-reads
  `config.json` per call the same way (`tools/host_resource_policy.py:53`). This is the strongest
  possible shape for the property.
- **Receipt.** **None.** Every existing test writes the config and then calls once
  (`tests/test_host_port.py:598-635` sets the payload, then runs a single call). No test writes
  `true`, runs, writes `false`, runs again, and asserts the second call is refused. Consequently a
  cache introduced tomorrow — a one-line `functools.lru_cache` on `_workspace_config` — would pass
  the entire suite while turning the operator's kill switch into a start-up setting.
- **Residual / required action.** This is the single cheapest high-value test in the audit:

  ```
  set_config({"allow_host_resources": True, "root": ...}) ; host_run(...) -> ok
  set_config({"allow_host_resources": False, "root": ...}) ; host_run(...) -> PermissionError
  ```

  It is also the only thing that makes claims 2.4 and 3.3 of §1 anything other than UNPROVEN. Until it exists,
  the accurate sentence is: *the kill switch is read per call by construction; no test forbids
  caching it.*

### 4.3 The parent process dies; the whole group dies

- **Claim.** On timeout the port kills the process **group**, escalating SIGTERM → SIGKILL after a
  grace period, and reports `-9` rather than a fabricated success.
- **Chokepoint.** `thoughtmachine/host_port.py:810-820` with `_signal_group :527`, `_KILL_GRACE_SECONDS = 5.0`
  `:129`, `TIMEOUT_EXIT_CODE = -9` `:132`, and the enabling detail —
  `Popen(..., start_new_session=True)` at `:799-808`, which is what puts the child in its own
  process group so a group kill is possible at all.
- **Receipt.** `tests/test_host_port.py:453` (SIGTERM then SIGKILL ordering) and `:476` (exit code
  `-9` recorded in the audit line).
- **Residual.** A grandchild that calls `setsid()` escapes the group; nothing here prevents that.
  This is inherent to POSIX process groups, not a defect, but "absolute" should mean "the group",
  and the group is the boundary.

### 4.4 The switch is absolute *per workspace*, and the grant half is not re-read at the port

- **Claim (as it should be written).** The operator kill switch is re-read at the moment of use; the
  *effective grant* is not — when a caller supplies one, that map is trusted.
- **Chokepoint.** `_resolve_permissions :383-385`: "Injected `effective_permissions` win", returning
  `dict(effective_permissions)` untouched. Only when the argument is `None` does the port call
  `get_effective_permissions` itself (`:396-398` onward), and any failure there is a refusal.
- **Consequence.** A caller holding a stale grant map can spend it at the port; the kill switch will
  still bite (it is re-read), but a *grant* that was revoked in the store mid-run is not. The port's
  own test fixture does exactly this — `tests/test_host_port.py:226` passes
  `effective_permissions={"host_bash": "allow"}` — so the suite never exercises the resolution path
  at all except where it deliberately does.
- **Receipt.** None for the injected-map staleness question.
- **Residual, and an open question.** Whether any production caller passes a map that was resolved
  at turn start (rather than immediately before the call) was not traced for all five
  `host_run` call sites (`tools/host_bash_tool.py:318`, `tools/workspace/worktree_defaults.py:95`,
  `tools/kb_schema.py:611`, plus the two above). §10 Q3. Until traced, the honest wording is:
  *"the operator's kill switch is absolute; the caller-supplied grant is trusted at the port."*

---

## §5 Fear 4 — one workspace's authority must never reach another

### 5.1 Identity is bound, and the binding is receipted

- **Claim.** A session recorded against workspace B cannot be used to execute in workspace A; an
  unbound workspace cannot execute at all.
- **Chokepoint.** `thoughtmachine/host_port.py:625-654` — the session's recorded workspace must equal the requested
  `workspace_id` (`_check_identity :647-654`, refusal built at `:311`); unbound is a denial, not a
  wildcard. Downstream of the gate, `security/security_gate.py:793-799` refuses an unbound workspace before
  any grant is computed.
- **Receipt.** `tests/test_host_port.py:339` (identity mismatch raises) and
  `tests/integration/test_bind_workspace_authority.py:203`,`:299`,`:366`.
- **Residual.** The port trusts the session registry for "which workspace is this session in"; the
  registry's own integrity is a different subject and was not audited here.

### 5.2 Two containment boundaries are enforced: path and envelope

- **Claim (path).** A host command cannot be given a `cwd` outside its workspace root, including via
  a symlink.
- **Chokepoint.** `thoughtmachine/host_port.py:746-755` with `_resolve_cwd :425` (realpath first, compare second —
  the order matters, and `:365` of the test file pins precisely that order).
- **Receipt.** `tests/test_host_port.py:356` (refuses outside root), `:365` (symlink resolved
  *before* the workspace check).
- **Claim (envelope).** A container whose runtime attributes no longer match its authored record
  refuses to exec.
- **Chokepoint.** `infra/container_manager.py:3111-3177` — `_hardening_conformance` runs **before**
  the `_config_matches` early return, strips the `attrs_unreadable` sentinel, logs, audits and
  records an event with `reason="hardening_drift"` (`:3142-3165`), then denies with empty stdout and
  **never calls Docker** (`:3167-3177`). Predicate:
  `infra/container_create.py:179-247`, four axes (CapDrop, SecurityOpt, ReadonlyRootfs, User),
  recipe at `:162-176`.
- **Receipt.** `tests/test_container_exec_hardening_drift.py:197-209` and `:235-247`, both asserting
  `exec_calls == []` — the strongest form of receipt available, because it asserts the forbidden
  effect did not happen rather than that a decision was returned.
- **Residual — the envelope is enforced on four axes, not all of them.** Network mode, mounts and
  `privileged` are compared in `_config_matches :3179+`, which is a *different* check with different
  fail semantics and was **not jointly measured**. Two asymmetries inside the four-axis check are
  worth naming: an absent key makes the axis be skipped (fail-soft, `infra/container_create.py:184-186`),
  whereas unreadable attrs become the sentinel `["attrs_unreadable"]` and deny (`:201-210`). A
  missing declaration therefore travels further than a corrupt one. That is backwards.

### 5.3 What fear 4 does *not* yet cover

Cross-workspace safety at the *authority* layer is well receipted (5.1, 5.2). What is unmeasured is
the resource layer's full envelope (§1 row 4.4) and the workspace-ceiling narrowing on axes other than
permissions. §6 states the contract that would make this checkable.

---

## §6 The resource envelope contract

A resource (a container, a worktree, a git resource) is described in five facts. For each, there
must be exactly **one owner** — one module whose answer is authoritative — and this audit found the
owner for four of the five. Where two modules can answer, that is a finding, not a nuance.

| Fact | Question | Owner (single) | Status |
|---|---|---|---|
| **Existence** | Does it exist right now? | `infra/container_manager.py` record, reconciled against the Docker daemon at exec time (`:3111-3177`) | owner split by design: record is authored, runtime is checked. The *drift* case is owned by the check. |
| **Envelope** | What are its limits? | `infra/container_create.py:162-176` (recipe) + `:179-247` (predicate), four axes only | ENFORCED on four axes (§1 row 4.3); network/mounts/privileged owned by `_config_matches :3179+` — **second owner, unmeasured** |
| **Lifecycle** | Who creates and destroys it, and what happens on drift? | `ContainerStartTool`/`ContainerStopTool`/`ContainerRemoveTool` lifecycle classes (ephemeral / persistent / resource) | partial: the removal gate is documented per class; the *healing* path for a missing container record is not covered here |
| **Control** | What may a caller do to it, under which grain? | `thoughtmachine/host_port.py` for host execution; `infra/containers/executor.py` for in-container exec | **split owner** — in-container exec at `infra/containers/executor.py:1412` spawns without the port (`§3.2` census hole) |
| **Observability** | What does the record claim versus what is true, and who reconciles? | record hook + `_hardening_conformance` events (`reason="hardening_drift"`) | ENFORCED for the mismatch; **UNPROVEN** that a record's *values* are ever compared back to the runtime on any path that does not exec |

### 6.1 The placement invariant

> **A workspace may narrow an envelope, never widen it. The resource declaration is the ceiling; a
> workspace setting may only move a value toward safety.**

Where this is real today: the permission ceiling caps a more permissive session grant
(`security/security_gate.py:332`,`:363-366` — "a workspace ceiling of `ask` caps a more permissive
session value to the ceiling level itself"), and `tools/ci_read_tool.py:18-20`,`:304-310` spends a
host-ish capability only if the workspace ceiling permits it.

Where it is **WISH**: there is no equivalent mechanism for the resource axes. Nothing in
`infra/container_create.py:179-247` consults a workspace setting to make the envelope *stricter*, and
nothing prevents a resource declaration from being widened by whoever writes it. The invariant is
therefore true of permissions and aspirational for resources. Stating it as one property of the
system would be FALSE-AS-STATED; stating it as *the target contract* is correct, and it defines
exactly what a review should check.

---

## §7 The permission contract: two axes, not one

§2.3 named the place where the UI can lie. This section states the contract that removes it, and
this is the section that bears directly on fear 1.

### 7.1 The current vocabulary answers three questions with one word

The grain vocabulary is `banned | read | connect | none | ask | outbound | write |
write_on_feature_branch`, and `security/security_gate.py:212` puts it on a single numeric scale. Reading the
words by what they actually decide:

| Word | Answers | Does *not* answer |
|---|---|---|
| `banned` | **how much** — none | who forbade it (operator default vs workspace ceiling vs explicit deny) |
| `read` / `connect` / `none` | **how much** — all equal 1 | which of the three was granted, and whether that distinction is observable |
| `ask` | **under what rule** — "prompt, then decide" | how much authority the answer will grant. It ranks at 2 only because an approval *may* yield write. |
| `write` | **how much** — 3 | whether it may leave the machine, and whether it may rewrite shared history |
| `write_on_feature_branch` | **where** — a placement constraint | how much: it is `write` inside a namespace, hence rank 2.5 |
| `outbound` | **to where** — may leave the box | how much local damage it may do |

So the scale conflates three questions: *how much*, *under what rule*, and *to where*. `ask` is not
"more than read" — it is a different kind of thing that happened to need a number. `outbound` is
network's spelling of `write`, ranked beside it as though "send bytes off-machine" and "modify the
workspace" were degrees of one quantity. And `write_on_feature_branch` had to be wedged in at
**2.5** (`:216`) — a fractional rank is the code admitting there is no room left on the axis.

### 7.2 Why the conflation is load-bearing, not cosmetic

The ceiling comparison is a comparison of ranks across *kinds*. `security/security_gate.py:332` states the
order and `:358-366` describes the capping rule: "a workspace ceiling of `ask` caps a more
permissive session value to the ceiling level itself", while "session-level `ask`/`read` grants that
already rank at or below the ceiling pass through unchanged".

Read that through fear 1 and the defect is exact: **a workspace ceiling of `ask` cannot express
"never prompt".** Because `ask` is a rank rather than a rule, the ceiling inherits the ambiguity of
the level it is being compared to, and the resulting string tells the UI "ask" for two situations
that will behave differently — one that will prompt, and one that will be refused at the port
(`thoughtmachine/host_port.py:83`). This is the same one-word-two-meanings defect as §2.3, now located in the
capping rule rather than in a tool.

### 7.3 What `SecurityGate` must return for a truthful badge

One struct per grain, not one string:

| Field | Type | Why the UI needs it |
|---|---|---|
| `level` | `banned` / `read` / `write` | the only thing that may be compared as an amount |
| `policy` | `standing` / `approved-once` / `prompt-required` / `none` | answers "will I be asked?" separately from "how much" |
| `source` | `workspace-ceiling` / `session-grant` / `default` | tells the user *who* decided, which is the difference between "you granted this" and "it was capped" |
| `capped_by` | `level` or `null` | lets the badge say "read (capped by workspace ceiling)" instead of implying the user chose it |
| `decided_at` | monotonic stamp | lets a stale badge be detected rather than trusted |

Two consequences worth stating plainly:

1. **`ask` disappears as a level.** It becomes `level=write, policy=prompt-required` — which is
   exactly what it means, and which the port can honour honestly or refuse honestly, because the
   distinction is now carried explicitly instead of being inferred from a rank.
2. **Every badge becomes checkable.** Given a struct, the UI can be tested against
   `get_effective_permissions` for every grain — a property test, not a snapshot.

### 7.4 Acceptance test for the contract

> There is exactly one function that renders a permission for the user and exactly one function that
> spends it, and both read the same struct — so a test can assert that what the UI shows for every
> grain equals what the gate will spend, for the same inputs.

### 7.5 Residual

The UI renderer itself was not audited in this pass (§0.3.4); this section specifies what the gate
must hand it, not that the current UI misrenders it. Claim 1.5 stays **WISH** until the renderer is
measured against 7.4.

---

## §8 Corrections required

These must land before any document may assert the corresponding claim. Each row is a place where
the repository's own prose is contradicted by the repository's own code or tests.

| # | Location | Current claim | Truth | Corrected wording |
|---|---|---|---|---|
| 8.1 | memory prose in `docs/GUARANTEES.md` / `docs/DESIGN_RESOURCES.md`; stale example in `tools/container_control.py:249-250` | "default 512m" | `agent/config/defaults.py:273` `FREE_USE_MEM_LIMIT="2g"`, `:277` `DEFAULT_MEM_LIMIT=FREE_USE_MEM_LIMIT`. The history comment at `:266-272` says it *was* 512m and was raised after OOM. 512m survives only as `:151 RESOURCE_MEM_LIMIT` (git-only `tm-res-*`) and `:158 VISUAL_RENDER_MEM_LIMIT` | "free-use containers default to `2g`; 512m applies to git resources and the visual renderer" — and fix the 512m example text in `tools/container_control.py` |
| 8.2 | `docs/GUARANTEES.md:30` | "git cannot run on the operator's host" | `tools/git_info_tool.py:417-424` returns `"host"` when the catalog says so; the doc's own cited test (`tests/security/test_git_execution_mode.py:39-44`) asserts it | "git runs in a container when the catalog says so; in host mode it is gated by `_host_execution_denied_reason :552-592` (a bound workspace id is required) and by the hook guard `:1420-1431`". Keep the `:31` caveat that the suite is mock-based |
| 8.3 | the "host execution" band of `docs/GUARANTEES.md` | one undifferentiated promise covering all host execution | the band must split: tool-invoked routes port through `thoughtmachine/host_port.py:557` (`host_bash` only on `allow`, `:83`, plus the kill switch `:656-669`); `tools/mcp_client.py:239-247` is a documented, test-pinned exception | three sentences: what is enforced, what is the named exception, what closes it (`host_run_async` `:854-881` ceasing to be a stub) |
| 8.4 | Contract-8 mutation anchor | `agent/core/tool_executor.py:401` | `:401` is a blank line; the PAUSED branch is `agent/core/tool_executor.py:445` | re-anchor to `:445`, or anchor the registry by symbol rather than line |
| 8.5 | the permission-gate citation | `agent/core/tool_executor.py:757-790` | `:757-790` is a comment block; the calls are `:815` and `:829`; the decision is `security/security_gate.py:1133` with the disk read at `:1072` (invoked `:1220`, fail-closed `:1223-1241`) | cite `agent/core/tool_executor.py:815,:829` and `security/security_gate.py:1133,:1072,:1220,:1223-1241` |
| 8.6 | audit wording anywhere it says host calls are audited | "every host call is audited" | `thoughtmachine/host_port.py:230-266`: `_audit_path` returns `None` and `_write_audit` swallows every exception ("Never raises") | "host calls are audited on a best-effort basis; a permitted call with no audit destination is executed unrecorded (§3.5)" |
| 8.7 | `docs/BRANCH_PROTECTION.md` | enforced branch protection, six contexts | cannot be verified from inside the repository (§1 row X.4); the ruleset's `bypass_actors` is external | mark the document **PROPOSED / not verifiable offline** until someone reads the live configuration and records the date |
| 8.8 | prose citing `agent/core/agent.py:604`, `:614`, `:956-960`, `:1109-1112` for `enabled_tools` | `enabled_tools` lives there | it no longer does | re-anchor or drop the citations; the surviving api_key anchor is `:73`/`:952` (`excluded_fields`) |

**Why 8.1 matters more than it looks.** The 512m figure is not merely stale; it inverts the system's
history. Memory was *raised* to 2g because 512m did not bound OOM. A document that states 512m as
the bound therefore claims the mechanism does something it was changed *not* to do. This is the
only correction in the table where the wrong number is safer-sounding than the truth.

---

## §9 What this audit may and may not assert

### 9.1 MAY assert (each receipted above)

1. Tool-invoked host execution passes a single chokepoint, `thoughtmachine/host_port.py:557`, whose only refusal
   exit is `_refuse :281-303` (§3.1, receipt `tests/test_host_port.py:269`–`:574`).
2. `host_bash` executes only on the `allow` grain; an `ask` grant cannot authorize host execution at
   the port (§2.2, `:83`, `:671-697`, receipt `:269`).
3. Host resources require the JSON literal `true`; `"true"`, `1`, an absent key, a missing file and
   malformed JSON all deny, and the port and the policy module are test-bound to agree (§4.1,
   receipt `tests/test_host_port.py:598-635`).
4. A timeout kills the process group, SIGTERM then SIGKILL after 5s, and reports `-9` (§4.3,
   receipts `:453`, `:476`).
5. The stdio MCP client launches outside the port at `tools/mcp_client.py:239-247`; this is a
   documented, currently-pinned exception and goes live when mcp is enabled (§3.3).
6. Audit is best-effort: an unrecordable permitted call can execute unrecorded (§3.5).
7. Hardening drift between record and runtime refuses exec without calling Docker (§5.2,
   receipt `exec_calls == []`).
8. The free-use container memory default is `2g` (§8.1).
9. The permission gate is consulted per tool call and any store failure is fail-closed (§2.1).
10. The mutation kill-switch harness kills what it declares (3/3) and restores the file by sha256
    (X.1).
11. git does not *silently* fall back to the host; the refusal is loud and receipted (§3.4 Claim A),
    at the decision layer.
12. `api_key` is declared excluded in one place and covered by 19 assertions, including that the
    exclusion is narrow-only and that the source keeps the key (X.2).

### 9.2 MAY NOT assert

1. "No host execution outside the gate" — universal form. It is false for
   `tools/mcp_client.py:239-247`, and it is narrower than documented for the declared census holes
   (§3.2).
2. "Every host call is audited" — false as stated (§3.5).
3. "Permissions are never cached" — the negative is undisproven, not proven (§1 row 1.3, O-1). No test
   forbids adding a cache.
4. "git never runs on the operator's host" — false as stated (§3.4 Claim B, §8.2).
5. "Branch protection / the merge gate is enforced" — UNVERIFIABLE-OFFLINE (§1 row X.4).
6. "The default container memory is 512m" — false; it is `2g` (§8.1).
7. "512m bounds the OOM failure mode" — this inverts the history: the limit was raised to 2g
   *because* 512m did not bound it (§8.1).
8. "The git and container guarantees are pinned end-to-end" — they are pinned at the decision layer;
   the suites mock the effect (§0.3.2, §3.4 residual).
9. "A workspace can only narrow a resource envelope" — true of permissions, a **WISH** for resources
   (§6.1).

---

## §10 Open questions, each answerable in one sentence

1. **Q1.** Does any path other than `host_run` reach `Popen`/`posix_spawn` today?
   *(Answer by re-running the `GAP_FILLER_SPAWN_ATTRS` census at `tests/test_host_port_kill_switch.py:108-118`, which this pass did not re-measure.)*
2. **Q2.** How many times is `_read_disk_permission_sources` called per tool call, and is that number
   asserted anywhere? *(Trace one tool call; if no test counts it, claim 1.3 stays UNPROVEN.)*
3. **Q3.** Which callers pass `effective_permissions` into `host_run`, and is it resolved immediately
   before the call? *(Five call sites; only this separates "kill switch absolute" from "grant also absolute".)*
4. **Q4.** Do all `host_run` call sites pass an `audit_dir`, and what happens at the ones that do
   not? *(This is the whole of §3.5's residual.)*
5. **Q5.** Is there any global switch above the per-workspace `allow_host_resources`, or is
   "absolute" always scoped to one workspace? *(If not, that is a design gap worth naming.)*
6. **Q6.** Does the UI renderer read the same value the gate spends, or a separately computed one?
   *(The one measurement §7.5 needs.)*
7. **Q7.** Have the six branch-protection contexts and the ruleset's `bypass_actors` been read since
   the ruleset changed? *(If not, §8.7 is the only correct wording.)*
8. **Q8.** When `host_run_async` stops being a stub, does `tests/test_mcp_client_uses_host_port.py`
   get inverted in the same change — or does it survive as a guard against the fix?

---

## How to read this document

The verdicts are deliberately unflattering in a specific way: every FALSE-AS-STATED here is a place
where the *code* is defensible and the *documentation* oversells it. The mechanism is rarely the
problem; the sentence describing it usually is. Three actions follow directly, in order of value per
line changed:

1. **Add the flip-between-calls test** (§4.2). It costs a dozen lines and converts the operator's
   third fear from "true by construction" to "true and demonstrated".
2. **Invert `tests/test_mcp_client_uses_host_port.py:200-225`** (§3.3). A guard that fails when a
   hole is closed is a guard pointing the wrong way.
3. **Return the two-axis struct from `SecurityGate`** (§7.3). It is the only change in this document
   that addresses fear 1 at its root rather than at its symptom.

Everything else in §8 is editorial and should land with the next docs sweep.
