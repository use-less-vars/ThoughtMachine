# Gen 70 dispatches: what is already true, measured 2026-12-11

- measured: 2026-12-11
- base: dev 84ccf593 (#650 merged); the measurements were taken on the tree at 793ad882 - the only difference is tests/test_host_port.py, +81 lines, which no verdict here depends on
- method: static read of the tree (grep + awk line ranges); no test suite was run; every verdict carries a file:line read on that date

## The answer in six lines

- One of the eight dispatch items is already closed: **T1** (kill-switch freshness) shipped as `tests/test_host_port.py::test_kill_switch_is_re_read_on_each_call_when_revoked/_granted` in `b79f5899` on branch `test/killswitch-moment-of-use` (PR #650), proven by mutation (`@lru_cache` on `_workspace_config` turned both red). The dispatch asked for a 12-line receipt; that branch is stronger, in both directions.
- The rest do not tick. One is partial in a way that matters (T2.2), two are unstarted (T2.3, T3), and the KB/census/UI items range from partial to unstarted - evidence in Parts A and B below.
- **The nervous system has no wake path.** The agent's turn loop blocks only on `_query_queue.get(timeout=0.5)` (`web_ui/backend/bridge.py:4278`); the only writers are user queries (`:2227`, `:2291`) and `[STOP]`/`[RESET]` (`:4283`, `:4285`). A finished background worker writes to the job registry (`agent/... job_registry.py` `complete()` at `:246-295`) and tells nobody.
- **The gap is smaller than it looks.** `_on_worker_completed` (`bridge.py:1833`) already fires in the process that owns the queue - it forwards the event to the browser and unsubscribes, then returns. Delivering a completion to the agent is a few lines there, not a subsystem.
- **The UI's blank columns are not a rendering bug.** `/workers/active` emits 10 keys (`web_ui/backend/workspace_routes.py:779-809`) and the panel reads 20 (`WorkerManagementPanel.jsx:831-852`); the absence of the other 10 is pinned by `tests/test_active_workers.py:115-123`, which asserts `tools`, `instance_label` and `runtime_status` are NOT present. A test is holding the gap open.
- Two dispatch items are **parked by the operator, not by me**: T2.1 (route the MCP client through the host port) waits on the engineer's return, and no permission-schema work (T3) starts without a decided axis design.

## Part A - backend items (T2.1, T2.2, T2.3, T3)

branch read: docs/signalling-state-2026-12-11 — measurement only, nothing staged/committed, no tests run.

## T2.1 — MCP stdio child through the host port

VERDICT: NOT DONE

EVIDENCE:
- `tools/mcp_client.py:239` still spawns the child itself: `self.process = subprocess.Popen(` with `[self.command] + self.args` and the three pipes (`:240`–`:247`); the import is `tools/mcp_client.py:11` `import subprocess`.
- The deferral comment is still present and contiguous above the Popen: `tools/mcp_client.py:226` `# DEFERRED HOST EXECUTION — DO NOT MIGRATE YET`, `:229` `# bypasses the thoughtmachine/host_port.py chokepoint.`, `:237` `# this call migrates to host_run_async(..., grain="mcp",`.
- `thoughtmachine/host_port.py:854` `def host_run_async(` ... `) -> HostRunHandle:` is still signature-only: `:877` `raise NotImplementedError(` / `:878` `"host_run_async is not implemented yet: asynchronous host execution is "`. `HostRunHandle.poll/wait/kill` are stubs at `:171`, `:178`, `:185` (each `raise NotImplementedError`, `:172`/`:179`/`:186`).
- The test still asserts the client has NOT been migrated: `tests/test_mcp_client_uses_host_port.py:212` `def test_mcp_client_has_not_been_half_migrated_to_the_host_port():`, `:221` `assert "host_run" not in called`, `:222` `assert "host_run_async" not in called`, `:225` `assert not [name for name in imported if name.startswith("thoughtmachine")]`; `:200`–`:203` also pins `assert "subprocess" in _module_imports(_module_tree())` and `:206`–`:209` pins that the Popen call survives.
- Other `tools/` modules that spawn without importing host_port (4 sites, all 4 allowlisted): `tools/ci_read_tool.py:56` + `:260` `proc = subprocess.run(` (git remote get-url); `tools/crash_forensics.py:73` + `:223` `completed = subprocess.run(` (sysctl boottime); `tools/workspace/worker_execution.py:29` + `:550` `subprocess.run(` (docker exec kill); `tools/mcp_client.py:11` + `:239`. Allowlist entries: `tests/test_host_port_kill_switch.py:209`, `:216`, `:252`, `:266`.

WHAT REMAINS:
- `thoughtmachine/host_port.py::host_run_async` (`:854`–`:881`) — replace the `NotImplementedError` body with a real spawn returning a live handle.
- `thoughtmachine/host_port.py::HostRunHandle.poll/wait/kill` (`:171`/`:178`/`:185`) — declare them live, not signature-only.
- `tools/mcp_client.py::StdioMCPClient.start` (`:239`) — call `host_run_async(..., grain="mcp", client_type=...)`, delete the comment at `:226`–`:238`, and invert `tests/test_mcp_client_uses_host_port.py:212`–`:225`.

## T2.2 — git host mode (routing, hook neutralisation, refusal) vs the docs

VERDICT: PARTIAL

EVIDENCE:
- `tools/git_info_tool.py:393` `resolve_git_execution_mode(...)`; the branches are `:417` `entry = catalog_entry("git") or {}`, `:418`–`:419` `mode = entry.get("execution_mode")` / `effective_mode = mode if mode in ("container", "host") else "container"`, `:421`–`:422` `if not resolved_workspace_path: return "unavailable"`, `:423`–`:424` `if effective_mode == "host" or not resolved_workspace_id: return "host"`, `:425` `return "containerized"`.
- The runtime dispatch is a first-class host mode, not a fallback: `:1215` `if not self._use_container_mode():`, `:1218` `denied = self._host_execution_denied_reason()`, `:1223` `self._last_execution_mode = "host"`, `:1231` `return self._exec_host_raw(repo_root, args, timeout=timeout)`; `:1249`–`:1251` no host fallback from a degraded container ("There is no host fallback any more").
- `tools/git_info_tool.py:552` `def _host_execution_denied_reason(self)`, deny strings verbatim: `:572` `"GitReadTool: host-side git execution denied; no workspace id "`, `:582` `"GitReadTool: host-side git execution denied; the "`, `:589` `"GitReadTool: host-side git execution requires "` + `:590` `"allow_host_resources: true in the workspace config "`. The policy lookup is fail-closed: `:580` `except Exception:` → deny.
- Commit-hook refusal guard: `:1420` `if args and args[0] == "commit":`, `:1422`–`:1423` probes `(directory / ".githooks" / "pre-commit").is_file()`, `:1426`–`:1429` `except OSError: hooks_configured = True`, `:1430`–`:1431` `if hooks_configured: return (1, "", _HOST_COMMIT_HOOKS_REFUSAL)`. Literal: `:51`–`:55` `"Error: refusing commit: repository hooks are configured " "(.githooks/pre-commit) but host execution mode neutralizes " "them (core.hooksPath=/dev/null, --no-verify); hooks cannot " "be enforced on the host. Use container mode, or remove the " "configured hooks to accept the bypass."`
- Neutralisation is unconditional on the host path, for EVERY subcommand: `:1437`–`:1452` `hardened_args = ["-c", "core.hooksPath=/dev/null", ... "credential.helper=", "-c", "core.autocrlf=input", "-c", "core.eol=lf"]`, plus `:1455`–`:1456` `args = [args[0], "--no-verify"] + args[1:]` for commit.
- HOLE (one, real): the guard only probes `.githooks/pre-commit`. A hook at git's DEFAULT location (`.git/hooks/pre-commit`, or `commit-msg`/`prepare-commit-msg`) is never probed, so a host-mode commit there is silently bypassed instead of refused — evidence: the probe expression at `:1423` names `.githooks` only, and `_host_commit_hook_dirs` (`:1330`–`:1409`) returns candidate *directories*, never a `.git/hooks` path. The refusal wording at `:52` names the same single location.
- Diagnostic/code mismatch, fail-closed direction: `:423`–`:424` reports mode `"host"` when `resolved_workspace_id` is missing, while the execution gate at `:570`–`:575` DENIES host git in exactly that state (and `:1220` then sets `_last_execution_mode = "unavailable"`). The diagnostic is therefore optimistic where the gate is strict.
- Docs as they read now — `docs/GUARANTEES.md:30` `- **Git.** When git is invoked for a workspace, it cannot run on the operator's host, and when a container cannot be obtained, it cannot fall back to the host silently.` and `:31` `... host is reached only when there is no workspace id (``:63-68``) ...`.
- Docs as they read now — `docs/SECURITY_BOUNDARY.md:34` `**4. Git runs inside the container.**` with `:37`–`:38` `Caveat ... these are decision-layer tests, mock-based (``:19``). No test drives a real ``docker run`` .`; `:88` `- **Containerised git is proven at the decision layer only**, not by a real ``docker run``.`; `:95` `code path where git falls back to the host without raising.`
- Doc-vs-code direction: both docs UNDERSTATE the code and are stale on the trigger. Code has a supported, catalog-selected host mode (`:1203`–`:1206` docstring: "Host mode ... is a first-class, config/catalog-selected mode") and DENIES host when there is no workspace id; GUARANTEES.md:30–`:31` claim the reverse ("cannot run on the operator's host", "host is reached only when there is no workspace id"). Neither doc mentions the `.githooks/pre-commit` commit refusal or the §E3 hook neutralisation.

WHAT REMAINS:
- `docs/GUARANTEES.md:30`–`:31` — rewrite the Git bullet: host is a catalog-selected mode gated by `allow_host_resources`, an unbound workspace id DENIES, and host commits are refused when `.githooks/pre-commit` exists.
- `docs/SECURITY_BOUNDARY.md:34` — replace "Git runs inside the container" with container-by-default + enumerated host mode and the hook refusal.
- `tools/git_info_tool.py:1423` — widen the probe to `.git/hooks/pre-commit` (+ `commit-msg`, `prepare-commit-msg`) or state in `:50`–`:56` that only `.githooks` is enforced.

## T2.3 — host port audit trail fails soft

VERDICT: NOT DONE

EVIDENCE:
- `thoughtmachine/host_port.py:230` `def _audit_path(audit_dir: Any) -> Optional[Path]:` — returns `None` on four separate paths: `:236`–`:237` `except (TypeError, ValueError): directory = None`, `:249`–`:250` `except Exception:  # pragma: no cover - import/environment dependent` / `directory = None`, `:251`–`:252` `if directory is None: return None`.
- `thoughtmachine/host_port.py:256` `def _write_audit(audit_dir: Any, record: Dict[str, Any]) -> None:` — `:257` docstring `"""Append one JSON line to the audit trail.  Never raises."""`, `:260`–`:261` `if path is None: return`, `:265`–`:266` `except Exception:  # pragma: no cover - auditing is best-effort by contract` / `return`. The module docstring states the contract: `:43`–`:44` `Auditing **never raises**: an unwritable or unresolvable audit location costs the audit line, never the call.`
- The audit line is written BEFORE the spawn, which is what makes a fail-closed change cheap: `:778` `_write_audit(` inside `host_run` precedes `:799` `proc: "subprocess.Popen[str]" = subprocess.Popen(`.
- BLAST RADIUS — `audit_dir` provenance: exactly ONE call site passes it, `tools/host_bash_tool.py:326` `audit_dir=self._audit_dir(),`; that helper returns `None` on any failure (`tools/host_bash_tool.py:93` `def _audit_dir(self)`, `:99`–`:100` "``None`` means \"unresolvable\": the port then falls back to its own default.  Never raises."). The other host_run callers pass nothing: `tools/kb_schema.py:611` `result = host_run(` and `tools/workspace/worktree_defaults.py:95` `result = host_run(`.
- With `HOST_PORT_AUDIT_DIR` unset (`:126` `AUDIT_DIR_ENV = "HOST_PORT_AUDIT_DIR"`, read at `:239`) and no explicit dir, the fallback chain is `:244` `from agent._log_root import get_log_root` → `:246` `root = get_log_root()`, which NEVER fails: `agent/_log_root.py:29`–`:32` returns `$THOUGHTMACHINE_VAULT_ROOT/logs` or `~/.thoughtmachine/logs` ("never raises"). So `_audit_path` returns `None` only when `get_log_root` itself raises or returns None, plus the `os.fspath`/`Path` type errors — i.e. the auditless window is narrow, not default.
- No path makes audit failure refuse execution: the ONLY callers of `_write_audit` are `:302` (inside `_refuse`, which raises `PermissionError` for the POLICY reason, not because auditing failed — `:290` `"""Write one ``refused`` audit line, then raise ``PermissionError``."""`), `:778` and `:829`. `grep -n "_write_audit\|_audit_path"` over the file returns no other site and no `if not path: deny`.
- Smallest change to fail closed: in `_write_audit` (`:256`–`:266`) drop the `:265` `except Exception: return` swallow and the `:260`–`:261` early return, raising `RuntimeError("host_port: audit trail unavailable: <resolved path or reason>")`; then the pre-spawn call at `:778` (and the `:829` counterpart in the timeout/result path) aborts the run before `:799` spawns. One sentence on what breaks: every host execution from a process whose log root is unwritable or whose `agent._log_root` import fails (headless/CI callers of `tools/kb_schema.py:611` and `tools/workspace/worktree_defaults.py:95`) starts refusing instead of running — an audit gap converted into an availability outage.

WHAT REMAINS:
- `thoughtmachine/host_port.py::_write_audit` (`:256`–`:266`) — remove the two soft returns and raise instead.
- `thoughtmachine/host_port.py:43`–`:44` (module docstring "Auditing **never raises**") — restate the contract as fail-closed.
- `thoughtmachine/host_port.py::_audit_path` (`:230`–`:253`) — decide whether a `None` return is legal; today it silently disables the trail.

## T3 — two-axis permission schema (level × policy)

VERDICT: NOT DONE

EVIDENCE:
- (a) The ranking code is NOT at `security/security_gate.py:212`–`:216` — that range is a COMMENT restating the ladder (`:210` "The ceiling ordering is the shared rank table in security/resource_catalog.py", `:212`–`:214` `banned(0) < read(1) == connect(1) == none(1) < ask(2) < write_on_feature_branch(2.5) < write(3) < outbound(4) == full(4)`), re-exported at `:222` `_WORKSPACE_CEILING_LEVELS = WORKSPACE_CEILING_LEVELS_RANKS`. The LADDER ITSELF is `security/resource_catalog.py:195`–`:207` `WORKSPACE_CEILING_LEVELS_RANKS` (grant-side twin at `:170`–`:181` `GRANT_LEVEL_RANKS`; both imported by `security/security_gate.py:41`–`:42`). CORRECTION: cite `security/resource_catalog.py:170-181` and `:195-207`, not security_gate.py:212-216.
- (a) `write_on_feature_branch` lives only in the vocabulary/rank tables: `security/resource_catalog.py:140` `"git": ["banned", "ask", "read", "write", "write_on_feature_branch"],`, rank `:202` `"write_on_feature_branch": 2.5,  # ceiling value: caps write -> branch-write`, ceiling vocab `:226`. Consumers: `agent/core/tool_executor.py:117`, `agent/config/risk_model.py:89`, `tools/git_write_tool.py:266`.
- (b) `security/resource_catalog.py` EXISTS (298 lines) and emits FLAT strings, never pairs: `:139`–`:149` `RESOURCE_CATALOG = { "git": ["banned", "ask", "read", "write", "write_on_feature_branch"], ... }`, `:225`–`:234` `WORKSPACE_CEILING_VOCAB: Dict[str, tuple] = { "git": ("banned", "ask", "read", "write_on_feature_branch", "write"), ... }` (a tuple of LEVELS, not a (level, policy) pair), `:272` `def coerce_resource_permissions(raw: dict) -> dict`.
- (b) The ONE existing sub-scope/pairing precedent is derived, not stored: `security/security_gate.py:590` `def split_git_permission(level: Any) -> tuple:` — "Derive legacy ``(read, write)`` git sub-levels from a merged ``git`` level" (`:591`), with `write_on_feature_branch` splitting to `read` + `write_on_feature_branch` (`:610`–`:614`).
- (c) SIZE (count of lines matching `effective_permissions|session_permissions|required_categories|apply_workspace_ceiling|GRANT_LEVEL_RANKS|coerce_resource_permissions|_value_satisfies`): security/ 4 files / 105 lines; tools/ 39 files / 167 lines; web_ui/ 9 files / 152 lines; agent/ 6 files / 60 lines. Ten most load-bearing files: `security/security_gate.py` 66, `agent/core/tool_executor.py` 40, `web_ui/backend/config_manager.py` 34, `tools/workspace/check_system.py` 31, `web_ui/backend/bridge.py` 24, `tools/workspace/worker_thread.py` 24, `tools/git_info_tool.py` 21, `web_ui/backend/session_routes.py` 20, `web_ui/backend/workspace_routes.py` 16, `tools/git_write_tool.py` 16 (+ `security/gate_helpers.py` 15). The choke points themselves are few and named: `security/security_gate.py:148` `_min_permission`, `:310` `apply_workspace_ceiling`, `:1133` `get_effective_permissions`; `security/gate_helpers.py:37` `_value_satisfies`; `security/resource_catalog.py:272` `coerce_resource_permissions`; and the per-tool `get_required_categories` contract (`tools/base.py:154`, overridden in `tools/git_info_tool.py:603`, `tools/git_write_tool.py:168`, `tools/ci_read_tool.py:176`, `tools/mcp_manager.py:232`, ...).
- (d) Permission strings reach the UI as a FLAT resource→level dict on the wire: `web_ui/backend/workspace_routes.py:1213` `async def get_effective_permissions(` (route `/api/workspace/:workspace_id/effective_permissions`, consumed at `web_ui/frontend/src/store/workspaceStore.js:354`, contract at `web_ui/frontend/src/data/apiContracts.js:38`, `:405` `const ep = permsData && permsData.effective_permissions`); session side `web_ui/backend/session_routes.py:457` `async def get_session_permissions(`, PUT `/api/session/{sid}/permissions` (`web_ui/backend/tests/test_permission_routes.py:246`); resolution `web_ui/backend/config_manager.py:1102` `def resolve_effective_permissions(`. Frontend fixtures show the wire shape is a bare string: `web_ui/frontend/src/components/__tests__/SessionSidebar.test.jsx:352` `effective_permissions: { git: 'read', filesystem: 'read' }`.
- (e) Existing two-axis concept: DESIGN ONLY. `docs/design_permission_bins_shape.md:45` "Does the two-axis model — **vocabulary × bin** — dissolve the one-dimensional model's residual problems"; `:49`–`:51` "today's model is **one axis**: each resource carries a single ordinal level". `docs/DESIGN_NARROWED_HOST.md:221` calls step 5 "**Step 5 — two-axis permissions**" and treats `write_on_feature_branch` as "the genuine sub-scope precedent". `docs/threat-model-audit-2026-12-10.md:639` still lists "Return the two-axis struct from `SecurityGate`" as an open action. No `(level, policy)` type exists in code: `grep -riE "two.axis|\(level, *policy\)|level_policy|policy_level"` over agent/ security/ tools/ web_ui/ returns ZERO hits — every hit is in docs/.
- Effort buckets. ADDITIVE-ONLY: adding a policy/allowlist payload beside the existing level for `host_bash` (a new key in `RESOURCE_CATALOG` + a sibling dict, no rank change) — bounded by `security/resource_catalog.py:139` and the gate's per-grain branches. REPLACES SEMANTICS: turning the ordinal into (vocabulary × bin) rewrites `WORKSPACE_CEILING_LEVELS_RANKS` (`:195`) + `GRANT_LEVEL_RANKS` (`:170`) + `apply_workspace_ceiling` (`security_gate.py:310`) + `_min_permission` (`:148`) + `_value_satisfies` (`gate_helpers.py:37`) + every stored ceiling via `coerce_resource_permissions` (`:272`) and the loader normalisation documented at `resource_catalog.py:110`–`:129`. BREAKS THE UI: any change to the wire shape of the `effective_permissions` dict (`web_ui/backend/workspace_routes.py:1213`, `session_routes.py:457`) strings-vs-objects breaks `workspaceStore.js:354`–`:405` and the SessionSidebar fixtures (`SessionSidebar.test.jsx:352`), i.e. 9 web_ui files / 152 lines.

WHAT REMAINS:
- Decide the axis storage: a new `POLICY_*` companion table next to `security/resource_catalog.py:139` (additive) or a replacement of `GRANT_LEVEL_RANKS` (`:170`)/`WORKSPACE_CEILING_LEVELS_RANKS` (`:195`).
- `security/security_gate.py::apply_workspace_ceiling` (`:310`) and `:1133 get_effective_permissions` — the two functions whose return value would have to become the two-axis struct.
- `web_ui/backend/workspace_routes.py:1213` — the wire contract; freeze it or version the payload before any shape change.

## Part B - KB, census, hygiene and UI items (K2, K3, K4, W4, W5)


## K2 — one mode→permission-category map, fail-closed, asserted against the Literal

VERDICT: PARTIAL

EVIDENCE:
- `tools/knowledge_base.py` = 2130 lines, `tools/kb_schema.py` = 909 lines; no `MODE_CATEGORIES` (or any mode→categories) constant exists in either file.
- The categories are hand-duplicated literal tuples: `tools/knowledge_base.py:479` `write_modes = ("append", "update", "create_domain", "archive", "report_friction")`, the read/write tuples at `:367`–`:373`, and the grain-level tuple at `:535`–`:536`.
- The classifier fails OPEN on anything unrecognised: `tools/knowledge_base.py:367`–`:373` `if mode in ("read","search","list"): return ["filesystem:read"]` / `if mode in ("append","update","create_domain","archive","report_friction"): return ["filesystem:write"]` / `:373` `return []` — an absent or unknown mode, and also `health`/`status`/`summary`, all return `[]` (no check at all).
- `health` is additionally missing from the grain-level tuple: `tools/knowledge_base.py:536` `else ("read" if mode in ("read","search","list","summary","status") else None)`.
- Unknown mode does not raise: `tools/knowledge_base.py:599`–`:600` `else:` → `return f"Unknown mode: {self.mode}. Supported modes: list, read, append, update, status, search, create_domain, summary, archive, health, report_friction."` (a plain string).
- No import-time consistency assert: grep `assert` in `tools/knowledge_base.py` yields only the path helper `def _assert_inside_kb(candidate: Path) -> None:` at `:662` (calls `:709`,`:712`,`:725`,`:737`,`:741`,`:746`); nothing relates the mode list to a map.
- The canonical mode list is a `Literal` with 11 members: `tools/knowledge_base.py:380`–`:382` `mode: Literal["list","read","append","update","status","search","create_domain","summary","archive","health","report_friction"]`.
- `tools/kb_schema.py` carries zero mode/`Literal`/`get_required_categories` content (only incidental prose at `:297`), so the list is not centralised there either.
- Sole consumer of the classifier: `agent/core/tool_executor.py:770` `required_categories = tool_class.get_required_categories(arguments)`.

WHAT REMAINS:
- `tools/knowledge_base.py` — add one `MODE_CATEGORIES: dict[str, list[str]]` covering all 11 Literal members and make `get_required_categories` (`:358`–`:373`) return it with a fail-closed branch (raise/deny) for an unknown mode.
- `tools/knowledge_base.py` — add a module-level assert that `set(get_args(Literal)[...]) == set(MODE_CATEGORIES)`, and add `health` to the grain tuple at `:536`.
- `tools/knowledge_base.py:599`–`:600` — replace the "Unknown mode" string with the same fail-closed path.

## K3 — the spawn/port census is driven by the tool registry, not a directory walk

VERDICT: NOT DONE

EVIDENCE:
- The only census is `tests/test_host_port_kill_switch.py` (907 lines); `scripts/check_ast_spawn.py` does not exist.
- It discovers files by walking literals, not by asking the registry: `tests/test_host_port_kill_switch.py:492`–`:501` `def _scanned_files()` → `:495` `for root in SCAN_ROOTS:` `:496` `for path in sorted((REPO_ROOT / root).rglob("*.py")):` `:497` `if "__pycache__" in path.parts:` `:499` `files.append(path)`.
- The roots themselves are a hard-coded tuple: `tests/test_host_port_kill_switch.py:62`–`:71` `SCAN_ROOTS = (` `"agent","infra","mcp_examples","scripts","security","thoughtmachine","tools","web_ui"`; the other tables are hand-written too: `SANCTIONED_MODULES` `:78`–`:84`, `ALLOWED_OFFENDERS: tuple[tuple[str, str], ...]` `:91`–`:289`, `PINNED_SITE_COUNTS: dict[str, int]` `:312`–`:334` (21 pins).
- The census never touches the registry (zero hits for `TOOL_CLASSES`, `import_module`, `registry`, `import tools` in the file).
- Registry shape it would have to use: `tools/__init__.py:25` `TOOL_CLASSES: List[Type[ToolBase]] = []`, filled by an explicit hand-written import block `:109`–`:332`; **35** `ToolModel`/`ToolBase` subclasses across 34 files under `tools/` (AST count; `mcp_manager.py` defines 2).
- Coverage today is 265 `*.py` files by directory walk (agent 71, infra 12, mcp_examples 2, scripts 22, security 6, thoughtmachine 28, tools 67, web_ui 57) — a new `tools/` file is picked up, but a tool registered from outside those roots, or a registry entry whose import fails, is not accounted for.
- No import-failure handling in the census: grep `ImportError|ModuleNotFound|pytest.skip|warn` over the file returns zero hits. On the registry side the failure mode is recorded, not raised: `tools/__init__.py:111`–`:112` `except ImportError as e:` `_record_import_failure("FileEditor", e)` (pattern repeated to `:332`), plus one silent swallow `tools/__init__.py:57`–`:58` `except ImportError: pass` inside `_update_simplified_toolset`.

WHAT REMAINS:
- `tests/test_host_port_kill_switch.py::_scanned_files` (`:492`–`:501`) — replace `SCAN_ROOTS` walking with an iteration over `tools.registry`/`TOOL_CLASSES` accessors (`tools/__init__.py:75`+) so every registered tool's module is scanned.
- `tests/test_host_port_kill_switch.py` — fail closed when a registry import failed (`_record_import_failure` path, `tools/__init__.py:57`–`:58`, `:109`–`:332`) instead of silently scanning fewer files.
- `tests/test_host_port_kill_switch.py:62`–`:71` — derive the root set from the registered modules rather than the literal tuple.

## K4 — a check that a file present on disk is not silently ignored

VERDICT: NOT DONE

EVIDENCE:
- `scripts/check_repo_hygiene.py` exists (775 lines) and classifies UNTRACKED paths only: `:496` `status = _git(root, ("status", "--porcelain", "-z", "-uall"))`, `:500`–`:502` `for entry in status.split("\0"):` `if entry.startswith("?? "):` `untracked.append(entry[3:])`.
- Its other input is worktrees, not ignores: `:506` `git worktree list --porcelain`; allow-list `:129` `ALLOWED_PATHS = (".thoughtmachine/working_docs", ".thoughtmachine/pr")`; git-missing exits `:131` `GIT_UNAVAILABLE` → `:741` exit 2.
- No disk-vs-tracking comparison exists: no `--ignored`, no `check-ignore`, no `ls-files` in `scripts/check_repo_hygiene.py`.
- Repo-wide (excluding wt/, .worktrees/, node_modules, .venv, .git, .scratch): "check-ignore" → 0 code hits (only prose in `.thoughtmachine/working_docs/*` and `knowledge/_archive/*`); "ls-files --others" → 0 hits; no "ignored file" detector anywhere. `ls-files` occurrences: `scripts/git_read.py:45`, `tools/git_info_tool.py:322` (comment), `tests/test_gitignore_docs_tracking.py:35`, `tests/security/test_git_status_unicode_reconciliation.py:176`.
- The only ignore check runs the REVERSE direction (tracked ∩ ignored), and it skips without git: `tests/test_gitignore_docs_tracking.py:35` `subprocess.run(["git", "ls-files", "-z", "--", "docs"], ...)`, `:60`–`:79` `test_no_tracked_docs_file_is_ignore_matched`, `:62`–`:63` `pytest.skip("git binary unavailable in this container")`.
- A no-git matcher already exists and is unused for this: `agent/knowledge/codebase_indexer.py:96` `load_gitignore_spec()` (pathspec-based).

WHAT REMAINS:
- `scripts/check_repo_hygiene.py` — add a walk of the working tree that flags any path matched by `.gitignore` while present on disk (use `load_gitignore_spec()`, `agent/knowledge/codebase_indexer.py:96`, so it works without git).
- `scripts/check_repo_hygiene.py::main` (`:741` exit handling) — report the new finding class alongside `untracked` and fail non-zero on it.

## W4 — the worker panel shows backend-reported state only (no client-invented status or counts)

VERDICT: PARTIAL

EVIDENCE:
- Panel confirmed at `web_ui/frontend/src/components/WorkerManagementPanel.jsx` (2047 lines); it polls the payload at `:823` `fetch(\`/api/workspace/${workspaceId}/workers/active${query}\`)` and renders rows from `:1445` (`{workers.map((w, i) => {`).
- Stop writes a status the backend never reported, on HTTP 2xx alone: `:969`–`:971` `// 'detached' and the parked worker keeps its queue.` → `? { ...w, runtime_status: 'detached' }`; stop-all does it to every row: `:1012`–`:1013` `setWorkers((prev) => prev.map((w) => ({ ...w, runtime_status: 'detached' })))`.
- Same optimistic pattern for pause and resume: `:1042` `? { ...w, runtime_status: 'pausing' }`, `:1067` `? { ...w, runtime_status: 'ready' }`.
- Kill also zeroes the queue locally: `:1104`–`:1107` `// rejects every queued query (worker_thread.py:1533), so drop the` → `? { ...w, runtime_status: 'killed', queued_query_count: 0, queued_query_ids: [] }`; the force-respawn kill repeats it at `:1208`.
- Those writes self-heal only on the next 3s poll: `:865` `const interval = setInterval(fetchWorkers, 3000);`, so between the write and the poll the row asserts a terminal state no backend call confirmed.
- `queued_query_count` occurrences: `:264`–`:267` (comment naming the backend source), `:270`–`:276` `function queuedQueryCount(w, ids) { const n = w.queued_query_count; return typeof n === 'number' && Number.isFinite(n) && n > 0 ? n : ids.length; }`, `:849`–`:850` pass-through in normalization, `:1107`/`:1208` literal `0` (+ `queued_query_ids: []`), `:1806` comment, `:1821` `queuedIds.length`, rendered `:1820`–`:1832`. A literal `0` is substituted in exactly the two kill paths; the display path prefers the backend number and only falls back to `ids.length`.
- The Tools column is a derived list length, not a reported count: `:1449` `const toolsList = Array.isArray(w.tools) ? w.tools : [];`, header `:1438` `<span style={{ flex: '0 0 60px', textAlign: 'center' }}>Tools</span>`, cell `:1536` `title={toolsList.join(', ')}` / `:1538` `{toolsList.length}`. Since `tools` is never in the payload (see W5), every live worker renders `0 tools`.
- Unknown states are NOT fabricated, they are degraded visibly: `:143`–`:146` `function statusLabel(status) { if (STATUS_LABELS[status]) return STATUS_LABELS[status]; return status ? \`${status} (unrecognized)\` : 'unknown status'; }`, colour `:139`–`:141` `UNKNOWN_STATUS_COLOR = '#f9e2af'`, missing description → em-dash `:1524`, missing `runtime_status` → em-dash `:1802`.

WHAT REMAINS:
- `WorkerManagementPanel.jsx::handleStop/handleStopAll/handlePause/handleResume` (`:971`, `:1013`, `:1042`, `:1067`) — on success re-fetch the row instead of writing a `runtime_status` literal (or carry a separate "pending" flag rendered distinctly from backend status).
- `WorkerManagementPanel.jsx::handleKill` / `handleForceRespawn` (`:1107`, `:1208`) — drop the local `queued_query_count: 0, queued_query_ids: []` and let the poll report the post-kill queue.
- `WorkerManagementPanel.jsx` row render (`:1449`, `:1538`) — render "—" when `w.tools` is absent rather than `0` in the Tools column.

## W5 — every key the panel reads is emitted by GET /{ws_id}/workers/active

VERDICT: NOT DONE

EVIDENCE:
- Emitter: `web_ui/backend/workspace_routes.py:888` `@router.get("/{ws_id}/workers/active")`, `:892` `async def get_active_workers(`; the per-row builder is `:779`–`:809` `def _worker_active_entry(thread) -> Dict[str, Any]:` returning exactly `worker_name`/`instance_id`/`status`/`elapsed`/`name`/`session_id`/`last_heartbeat`/`container_id` (`:792`–`:799`) `**_worker_queued_queries(thread)` (`:808`).
- Queue helper emits the two queue keys only: `web_ui/backend/workspace_routes.py:776` `return {"queued_query_count": len(ids), "queued_query_ids": ids}` (empty-queue branches `:746`, `:759`, `:772`).
- The absence of template fields is pinned by a test, not accidental: `tests/test_active_workers.py:115`–`:119` `assert set(entry.keys()) == {"worker_name","instance_id","status","elapsed","name","session_id","last_heartbeat","container_id","queued_query_count","queued_query_ids"}`, and `:121`–`:123` `for template_key in ("system_prompt","tool_classes","tools","instance_label","runtime_status"): assert template_key not in entry`.
- The frontend reads 20 distinct keys at `WorkerManagementPanel.jsx:831`–`:852` — `:831` `const name = e.worker_name ?? e.name ?? '';` … `:852` `current_task: e.current_task,`.
- Ten of them are never emitted: `instance_label` (`:836`), `runtime_status` (`:837`), `description` (`:843`), `tools` (`:844`), `permission_footprint` (`:845`), `current_context_tokens` (`:846`), `max_context_tokens` (`:847`), `paused_manually` (`:848`), `time_since_last_query` (`:851`), `current_task` (`:852`).
- Consequence in the DOM: Description is always the em-dash (`:843` `e.description ?? ''` → `:1524`), Tools is always `0` (`:844` `e.tools ?? []` → `:1538`), the permission-pill block always early-returns (`:845` `e.permission_footprint ?? {}` → `:1967` `if (permEntries.length === 0) return null;`), ctx tokens never render (`:1780`), the manual-pause badge never renders (`:1763`), the current-task strip never renders (`:1890` `w.current_task`).
- The data the panel expects exists on the thread/definition but is not projected: `tools/workspace/worker_thread.py:3024` `self.current_task: Optional[str] = None`, `:3033` `self.last_query_at: Optional[str] = None`, `:3030`–`:3031` comment "``paused_manually`` is derived from ``_manual_only_pause``", `:3253` `def get_current_context_tokens(self) -> int:`; description/tools/permission_footprint live on `WorkerDefinition` (`web_ui/backend/workspace_routes.py:948` `_normalise_blueprint`, `:956` `model_dump()`).
- Only two live consumers of the route, both reading the emitted subset: `WorkerManagementPanel.jsx:823` and `SessionSidebar.jsx:130` (`SessionSidebar.jsx:137`–`:141` maps `e.worker_name ?? e.name`, `e.instance_id ?? null`, `e.status ?? 'unknown'`).
- Frontend tests pass only because they inject the missing keys themselves: `__tests__/WorkerManagementPanelActiveInstances.test.jsx:56`–`:64` fixture carries `instance_label`, `tools`, `current_context_tokens`, `max_context_tokens`, `time_since_last_query`, `paused_manually`; `WorkerManagementPanelQueueAndTermination.test.jsx:61` `tools: ['bash'],`; `WorkerManagementPanel.loadError.test.jsx:62` `tools: ['bash', 'file'],`.
- Docstring is honest about the 10-key surface and therefore documents the gap: `web_ui/backend/workspace_routes.py:895`–`:898` "Each handle carries ``{worker_name, instance_id, status, elapsed, name, session_id, last_heartbeat, container_id, queued_query_count, queued_query_ids}`` … Template definitions are served by ``GET /api/workspace/{ws_id}/workers`` instead."

DELTA (panel key ← payload key):

| key read by panel (jsx:line) | emitted by `_worker_active_entry`? |
| --- | --- |
| `worker_name` `:831` | yes — `workspace_routes.py:792` |
| `name` `:831` | yes — `:796` |
| `instance_id` `:832` | yes — `:793` |
| `status` `:837`,`:838` | yes — `:794` |
| `elapsed` `:839` | yes — `:795` |
| `session_id` `:840` | yes — `:797` |
| `last_heartbeat` `:841` | yes — `:798` |
| `container_id` `:842` | yes — `:799` |
| `queued_query_count` `:849` | yes — `:776` |
| `queued_query_ids` `:850` | yes — `:776` |
| `instance_label` `:836` | NO — synthesized `\`${name}#${instanceId}\``; pinned absent `test_active_workers.py:121`–`:123` |
| `runtime_status` `:837` | NO — falls back to `e.status`; pinned absent `:122` |
| `description` `:843` | NO — renders `—` at `:1524` |
| `tools` `:844` | NO — renders `0` at `:1538`; pinned absent `:121` |
| `permission_footprint` `:845` | NO — pill block never renders (`:1967`) |
| `current_context_tokens` `:846` | NO — line never renders (`:1780`) |
| `max_context_tokens` `:847` | NO — line never renders (`:1783`) |
| `paused_manually` `:848` | NO — badge never renders (`:1763`) |
| `time_since_last_query` `:851` | NO — falls back to `last_heartbeat` (`:1789`–`:1797`) |
| `current_task` `:852` | NO — task strip never renders (`:1890`) |

WHAT REMAINS:
- `web_ui/backend/workspace_routes.py::_worker_active_entry` (`:779`–`:809`) — emit `description`/`tools`/`permission_footprint` from the stored definition (`_load_worker_blueprints`/`_normalise_blueprint`, `:948`–`:956`) and `current_task`/`current_context_tokens`/`max_context_tokens`/`paused_manually`/`time_since_last_query` from the thread (`worker_thread.py:3024`, `:3033`, `:3253`, `_manual_only_pause`).
- `tests/test_active_workers.py:115`–`:123` — invert the exact-set assertion (and the "template_key not in entry" block) once the keys exist.
- Or, if the payload is meant to stay runtime-only, delete the ten dead reads at `WorkerManagementPanel.jsx:836`–`:852` and the affordances they gate (`:1524`, `:1538`, `:1763`, `:1780`, `:1890`, `:1965`).

## Findings that were in no dispatch

- **The host git hook guard is narrower than its claim.** The probe is `.githooks/pre-commit` only (`tools/git_info_tool.py:1423`, guard `:1420-1431`), so `.git/hooks/*`, `commit-msg` and `prepare-commit-msg` are silently bypassed rather than refused. Any text that says the guard covers "commit hooks" should say which hook, or the probe should be widened.
- **The permission ladder lives in `security/resource_catalog.py`**, at `GRANT_LEVEL_RANKS` (`:170-181`) and `WORKSPACE_CEILING_LEVELS_RANKS` (`:195-207`). `security/security_gate.py:212-216` is a comment restating them. A prior note cited the gate; the source of truth is the catalog.
- **`docs/*` being a gitignore catch-all is not a footnote, it is a delivery hazard.** It has already produced silently untracked deliverables; four dispatch items touch docs.
- **The `|DSML|` delimiter exists in prose only** - 26 hits across 8 files, none in `.py`/`.ts`/`.tsx`/`.js`. It is a recorded observation, not a live producer, and should stop being cited as an open code defect.

## Decisions needed before code

- **D1 - the hook hole.** Widen the probe to `.git/hooks` and the message hooks, or document `.githooks`-only as the enforced contract. The first is a behaviour change; the second is a doc change that makes a weaker claim true.
- **D2 - audit fail-closed (T2.3).** Making `_write_audit` raise would refuse host execution when no audit destination resolves. Measured blast radius: only `host_bash_tool.py:326` passes an `audit_dir`, and with the env unset the path falls back to `get_log_root()`, which does not raise - so it is rare, not default, but not impossible in a headless or read-only-log-root run.
- **D3 - permission axis storage (T3).** Either add a policy table beside the existing ordinal ranks in `security/resource_catalog.py`, or replace the ordinals - the second changes the `effective_permissions` wire shape at `web_ui/backend/workspace_routes.py:1213`.
- **D4 - the 10 missing worker fields (W5).** Emit them (which inverts `tests/test_active_workers.py:115-123`) or delete the 10 dead reads in the panel. One is a feature, the other is honesty about scope.
- **D5 - KB mode scope (K2).** Whether `MODE_CATEGORIES` also gates `health`/`status`/`summary`, which currently return `[]` (`tools/knowledge_base.py:367-373`).
- **D6 - MCP (T2.1) is parked by the operator.** Do not act; the doc in `docs/GUARANTEES.md` names the hole instead of closing it.
- **D7 - A9, prompt injection with a compliant agent.** Named residual in the threat model, or declared out of scope. The prior engineer recommended naming it.

## What I would build first (a recommendation, not a decision taken)

Slice 1 is the completion notice: in `_on_worker_completed` (`web_ui/backend/bridge.py:1833`), after the existing forward, put a completion notice on the queue the turn loop already blocks on (`:4278`), gated so it is only accepted when the session matches and the worker was explicitly detached by this session. It is purely additive: no existing path changes behaviour, join keeps polling, and if the notice is dropped the machine is no worse than today. The test is a bridge-level one that detaches a worker, lets it complete, and asserts the notice reaches the queue; the falsification is to delete the put and watch it fail. Slice 2 adds `notify`/`completions_unread` to `JobRegistry.complete()` (`:246-295`) so a caller can ask "what did I miss" without racing the queue. Slices 3 and 4 (resumable join, the 10 fields) are behaviour-changing and wait for D4 and the operator's word.
