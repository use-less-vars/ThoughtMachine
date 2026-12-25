---
tier: 2
title: O3 - MCP tool-call-time spawn, and the host_run_async spec
owner: infra
last_verified: 2026-12-26
verified_against: [thoughtmachine/host_port.py, tools/mcp_client.py, tools/mcp_manager.py, tests/test_mcp_client_uses_host_port.py, tests/test_tool_import_declaration_match.py]
expires_when: never
---

## Status 2026-12-26 — the design shipped; the citations below are the 2026-12-16 baseline

[MEASURED] This pass was written against branch `docs/s2-m2-m3-d1` on 2026-12-16, and
every line number in it cites that baseline. The design it specifies has since
been implemented, so read the body as the record of that pass, not as a
description of today's code:

[MEASURED] O3 (section 1) landed the same day: #710 (`611850dd`, 2026-12-16 20:04)
added a live `host_run_async` to `thoughtmachine/host_port.py` and migrated the
stdio MCP child onto it. `tools/mcp_client.py` no longer imports `subprocess`;
`StdioMCPClient.start` calls `host_run_async(..., grain="mcp", client_type="mcp")`
through `thoughtmachine.host_port`. The three pins of section 3 are therefore
already inverted, and `tests/test_mcp_client_uses_host_port.py` asserts the
inverted state (`test_mcp_client_no_longer_imports_subprocess`,
`test_mcp_client_no_longer_builds_the_child_with_popen`,
`test_mcp_client_start_spawns_through_host_run_async`,
`test_mcp_client_imports_the_host_port_and_not_the_sync_entry_point`).

[MEASURED] Section 2's stub is gone: `host_run_async` is a real function with its
own spawn that returns a live `HostRunHandle`, and `thoughtmachine/host_port.py`
is 1834 lines today against the 963 cited below.

[MEASURED] Section 1's cited precedent no longer exists. `tools/mcp_server_connect.py`
was deleted by #867 (`9192474e`, 2026-12-25 23:59, "delete the orphan MCPServerConnect
tool"), and the normative INVENTORY no longer carries a `tools/mcp_client.py` row
at all — that file is named only in the prose below the block, as a caller that is
"not a door". The name `MCPServerConnect` survives only in two tests
(`tests/test_session_grants_canonical_pins.py`, `tests/test_host_port_kill_switch.py`).
Read that precedent paragraph as the shape the migration was modelled on.

[MEASURED] Still as described below: grain `mcp` is in the vocabulary and the port
still refuses `grain="mcp"` with `client_type != "mcp"`; `tools/mcp_manager.py`
still holds the module-global singleton path (`register_mcp_tools` -> daemon thread
-> `get_mcp_manager` -> `MCPManager.start_all`) and has additionally gained the
session teardown `release_session(workspace_id, session_id)` in #726 (2026-12-17).
`tests/test_host_execution_door_inventory.py` exists and reads the INVENTORY block
through `docstring_doors()`.

[MEASURED] Commits since the baseline touching the cited files:
`thoughtmachine/host_port.py` — #719, #727, #777, #783, #787, #803, #822, #840, #858;
`tools/mcp_client.py` — #803; `tools/mcp_manager.py` — #726, #822, #867;
`tests/test_mcp_client_uses_host_port.py` and `tests/test_tool_import_declaration_match.py`
— #822, #867.

[MEASURED] Every line number below was read on branch docs/s2-m2-m3-d1. This design carries NO contract id: `docs/CONTRACTS.md` holds only C68 and C91, C83-C85 appear in no file (`docs/onboarding/NEW_ENGINEER_HANDBOOK.md:1065` says the dump has no C81-C85), and C86 is "Process-Mode Observability (State Seam)" (`.thoughtmachine/knowledge/project/HANDOFF.md:67`), not MCP. The only O3/MCP text is `.thoughtmachine/knowledge/personal/bugs_and_fixes.md:570-597`, whose doors are A = `host_port.host_run`, B = `security/sandboxed_execution.py:145`, C = `tools/mcp_client.py:239`.

## 1. O3 - spawn the stdio child at tool-call time, with truthful identity

[MEASURED] Today the stdio MCP child is a bare `subprocess.Popen` (`tools/mcp_client.py:239-247`) started by `StdioMCPClient.start()` (217), and it is started by a module-global singleton: `register_mcp_tools()` fast-paths when `mcp_config.json` is absent (355) and otherwise spawns a daemon thread (376-377) that calls `get_mcp_manager()` (322-339) -> `MCPServerManager.start_all()` (261-299) -> `create_mcp_client` (276-284) -> `client.start()` (286). No identity travels that path: the client holds no `workspace_id`/`session_id` (209-215), the factory takes none (461-505), the manager takes none (256-259), and the generated tool's `execute()` calls `client.call_tool(tool_name, arguments)` with no identity either (`tools/mcp_manager.py:206-221`, call at 216) even though it declares `required_categories = ["mcp:connect"]` for stdio (223-227) and `network:outbound` for HTTP/SSE (230-234).

[MEASURED] The chokepoint is already shaped for this child: `thoughtmachine/host_port.py:18` lists `tools/mcp_client.py` as `ungated at spawn` in the normative INVENTORY, `host_port.py:109` grants grain `mcp` (`frozenset({"connect", "full"})`), and `host_run` refuses `grain="mcp"` unless `client_type == "mcp"` (782-791), so attribution is enforced by the port rather than promised by the caller. `grain="mcp"` is therefore a live grant with no user today.

[MEASURED] The precedent is `MCPServerConnect`: `required_categories = ["mcp:connect"]` (57), a `workspace_id` field injected by ToolExecutor (63-68), `SandboxedExecution(session_permissions=..., workspace_id=...)` (93-97), `executor.run(..., required_category="mcp:connect")` (99-105) and `PermissionError` left to propagate fail-closed (108). The injection machinery already exists: `tools/base.py:85-97` (the `session_id` field), 109, 111-116, 118-124 (`pinned_workspace_id`), with the executor popping a caller-supplied `session_id` (645-651), pinning `workspace_id` (661-662, 956-964) and injecting `session_id` only when the tool declares the field (`agent/core/tool_executor.py:952-954`).

[PLAN] O3: delete the singleton spawn (mcp_manager.py:322-339, 341-377) and give the generated MCP tool class the same injected `session_id` / `pinned_workspace_id` as every other tool; on the first call, spawn through `host_run_async(command, workspace_id=..., session_id=..., grain="mcp", client_type="mcp", ...)` and key the live client on (workspace_id, session_id, server). Kill the client with the session.

[REFUTED] O1 (attribute the child to whoever happens to spawn it first) is a false attribution and is rejected for that reason; O4 (handing `effective_permissions` to the spawn site) is a forbidden bypass - `host_port._resolve_permissions` (450) is the only resolution path and a caller-supplied grant is not a grant.

[INFERRED] Under O3 the server is no longer warm before the first tool call, so `start_all()` (261-299) either becomes discovery-only (`list_tools` over a short-lived connection under the same grain) or is deleted entirely.

[PLAN] `tests/test_host_execution_door_inventory.py` parses the INVENTORY block referenced at `host_port.py:11-15`; the `ungated at spawn | tools/mcp_client.py` row (line 18) must move to `gated chokepoint` in the same commit that removes the Popen.

## 2. host_run_async - what the implementation wave must build

[MEASURED] The stub is `thoughtmachine/host_port.py:936-963` (the file is 963 lines; the brief's 936-960 is stale): the signature is final and matches `host_run` (639-653) keyword for keyword, the docstring (951-958) requires `credential_inject` to be applied exactly as `host_run` does, and the body raises `NotImplementedError` naming the missing owning wave (959-963). `HostRunHandle` (188-215) declares `poll()` (196-201), `wait(timeout=None)` (203-208) and `kill()` (210-215), all raising.

[PLAN] The implementation must (a) run the same fixed-order checks as `host_run` - grain vocabulary (694-704), non-empty `workspace_id` / `session_id` (707-716), the kill switch, the effective grant (762-779), `client_type == "mcp"` for grain `mcp` (782-791), credential-shaped caller env (799) - BEFORE any process exists; (b) write the PRE audit row first and refuse the run when `_write_audit_or_refuse` (325) cannot write, mirroring the PRE row the sync path builds at 861-877; (c) spawn with `start_new_session=True` as at 881-891 so `_signal_group` (609) reaches the whole group; (d) emit the POST row from the outcome (916-929 pattern) including `exit_code` / `duration_ms`; (e) surface `stdin` / `stdout` / `stderr` on the handle so a stdio MCP client can drive its JSON lines, with `wait()` reporting `TIMEOUT_EXIT_CODE` (-9, line 157) after `_KILL_GRACE_SECONDS` (154) - i.e. the client's `_send_request_impl` (266-272) and `_read_loop` (274-288) move onto the handle, and `stop()` (256-264) becomes `kill()`.

[INFERRED] After the migration no module other than `host_port.py` may hold a `Popen`: that is exactly what the second pin below asserts today, inverted.

## 3. The three pins to invert

[MEASURED] `tests/test_mcp_client_uses_host_port.py:200-203` pins that `tools/mcp_client.py` imports `subprocess` (module import set, plus `mcp_client.subprocess is subprocess`); 206-209 pins a `subprocess.Popen` call inside `StdioMCPClient.start` (via `_popen_call_in_start`, 78-90), and 212-225 pins the non-migration - `"host_run"` and `"host_run_async"` absent from the module's calls and no imported name starting with `thoughtmachine`. The grain pin at 153-162 (stdio -> `["mcp:connect"]`, http -> `["network:outbound"]`) is correct and stays.

[MEASURED] Three further tests pin the same deferral and must move in the same commit: `test_deferral_comment_sits_directly_above_the_stdio_popen_call` (170-190) and `test_deferral_markers_exist_in_the_mcp_client_source` (193-197) in the same file; `tests/test_tool_import_declaration_match.py:247` (`DEFERRAL_MARKERS = ("host_run_async", "HostRunHandle", "NotImplementedError")`, with the mcp_client allowlist note at 104-109); and `tests/test_host_port_kill_switch.py:254`, which names "subprocess.Popen at line 239". The comment block itself sits at `tools/mcp_client.py:226-238` and tells the wave what to do: migrate the call to `host_run_async(..., grain="mcp", client_type=<mcp transport>)` and delete the comment.

[PLAN] Inverted pins: (1) `subprocess` is NOT imported by `tools/mcp_client.py`; (2) `StdioMCPClient.start` contains no `subprocess.Popen` call - it consumes a `HostRunHandle`; (3) `tools/mcp_client.py` imports `thoughtmachine.host_port` and calls `host_run_async` with `grain="mcp"` and `client_type="mcp"`, while `host_run` still appears nowhere in it.

[MEASURED] `subprocess` occurs in `tools/mcp_client.py` at only line 11 (the import) and 239 (the Popen) today; the remaining occurrences are docstrings (5, 198, 204, 218, 257, 291).
