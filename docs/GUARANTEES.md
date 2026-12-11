# Guarantees

These are the claims we are willing to make to someone outside the project, each with the evidence that exists today, not the evidence we intend to write.

Three bands, in order of what they are worth:

- **PROVEN** — a numbered contract, a test that can fail, and a declared mutation that proves the test bites. The declarations live in the mutation registry, `scripts/mutation_specs.py:49-83`.
- **ENFORCED AND TESTED** — implemented and pinned by a test, but with no declared mutation, so nothing yet proves the test would fail if the code regressed.
- **ASPIRATIONAL** — implemented, or intended, but no falsifiable test exists. These are not guarantees yet.

## Proven today

- **Contract 3.** When no runtime mode is selected, a worker cannot be served by anything other than the process substrate: the default mode is `process`.
  Evidence: Contract 3 is `docs/CONTRACTS.md:161`; the default is asserted as a literal at `tests/test_worker_is_a_real_process.py:343` and `:349`; the mutation `contract-3-default-mode` is declared at `scripts/mutation_specs.py:51`. Band: PROVEN, because contract, falsifiable test and declared mutation all exist.

- **Contract 8.** When a session is paused, a stop cannot be reported, and when a real stop arrives with a stale pause reason still set, the pause cannot soften it.
  Evidence: Contract 8 is `docs/CONTRACTS.md:347`; the three tests are `tests/test_tool_executor.py:985`, `:1008`, `:1028`; the two mutations `contract-8-pause-announced-as-stop` and `contract-8-stop-softened-by-a-stale-pause-reason` are declared at `scripts/mutation_specs.py:59` and `:70`, both anchored on the exact source string `if stop_signal == 'PAUSED':`, which is the branch at `agent/core/tool_executor.py:445` (the registry matches source text, not line numbers, so the mutation cannot silently drift off its target; the line number this document used to quote, `:401`, is a blank line today). Band: PROVEN. Two caveats, both visible in the registry: three declared mutations cover 2 distinct guard sites, because two of them rewrite the same anchor line, and a sweep of zero mutations is itself refused as a pass (`scripts/mutation_specs.py:10-14`).

## Enforced and tested (no mutation)

- **Host execution.** When the session grant does not allow host execution, a tool call cannot run on the operator's host through the host port.
  Evidence: `security/security_gate.py:1072`, `:1133`, `:1223`; `tests/test_tool_host_execution_gate.py:1`. What that covers: tool-invoked host execution goes through `thoughtmachine/host_port.py:557`, where `host_bash` executes only on an `allow` grain (`:83` — an `ask` grant cannot authorize it, because the port has nowhere to prompt) and the workspace kill switch is consulted at `:656-669`. Band: ENFORCED AND TESTED. The named exception: the stdio MCP client starts its child with a bare `subprocess.Popen` rather than through the port (`tools/mcp_client.py:239-247`), so the port's grant check, kill switch and audit do not cover that launch, and `tests/test_mcp_client_uses_host_port.py:200-225` currently pins that shape. What would close it is `host_run_async` (`thoughtmachine/host_port.py:854-881`) ceasing to be a signature-only stub. The registry's three mutations are Contract 3's and Contract 8's (`scripts/mutation_specs.py:51`, `:59`, `:70`), so no mutation demonstrates this test would fail if the refusal regressed.

- **The hardened recipe.** When a container is created by the hardened recipe, it cannot reach the network, cannot gain privileges, and its root filesystem is read-only.
  Evidence: `tests/test_container_create_spec.py:252-268` asserts `network_mode == 'none'`, `cap_drop == ['ALL']`, `security_opt == ['no-new-privileges:true']`, `read_only is True`, `mem_limit == DEFAULT_MEM_LIMIT` and `mounts == []`; the default memory limit is `'2g'` (`agent/config/defaults.py:273` `FREE_USE_MEM_LIMIT`, `:277` `DEFAULT_MEM_LIMIT = FREE_USE_MEM_LIMIT`, asserted at `tests/test_container_create_spec.py:259`, `:273-284`), with `512m` surviving only as the git-resource ceiling (`:151`) and the visual-render cap (`:158`); and the hardened recipe is recorded, not merely requested (`tests/test_container_record_hook.py:416-423`). Band: ENFORCED AND TESTED, no declared mutation.

- **A weaker recipe at exec time.** When a running container's hardening is weaker than the requested recipe, the command cannot run.
  Evidence: `tests/test_container_exec_hardening_drift.py:197-247` — decision `deny`, `exit_code` 126, empty stdout, reason `hardening_drift`, and `exec_calls == []`. Band: ENFORCED AND TESTED, no declared mutation.

- **Git.** When git is invoked for a workspace, it runs in a container when the execution catalog says so, and when a container cannot be obtained, it cannot fall back to the host silently.
  Evidence: git defaults to containerized and neither legacy config keys nor workspace metadata can opt it onto the host (`tests/security/test_git_execution_mode.py:36-37`, `:46-53`, `:55-61`); host is reached when there is no workspace id (`:63-68`) and host mode wins when the execution catalog selects it (`:39-44`), the `"host"` return being `tools/git_info_tool.py:417-424`; once on the host, the call is gated by `_host_execution_denied_reason` (`tools/git_info_tool.py:552-592`, which requires a bound workspace id and `allow_host_resources: true`) and by the hook handling on that path: every host git invocation carries `core.hooksPath=/dev/null` (`:1437-1452`) and commits add `--no-verify` (`:1455-1456`), so configured hooks are neutralised rather than run; a `commit` is refused outright when `.githooks/pre-commit` is present (`:1423`, guard `:1420-1431`), and an OSError while probing fails closed - but that refusal only sees `.githooks/pre-commit`, so a `commit-msg` or `.git/hooks/*` hook is silently ignored instead of refused, which is narrower than the surrounding comment's stated intent to fail closed whenever hooks are configured; the container path is really used, with the hooks path injected and no `--no-verify` (`:118-129`); an unavailable or degraded container raises `containerized git execution unavailable` with `exec_host.calls == []` (`tests/test_git_write_tool.py:254-277`, `:283-309`). Band: ENFORCED AND TESTED, no declared mutation — and note the limit of what is proven: these git tests are mock-based, requiring no real git binary and no docker daemon (`tests/security/test_git_execution_mode.py:19`), so they pin the routing decision and the argv handed to the container, not a real container run.

- **A failed worker spawn.** When a worker spawn is refused, it cannot leave a registration behind.
  Evidence: `security/security_gate.py:808-834`; `tests/test_boot_sweep_registry_fail_closed.py`; the claim is Contract 7, `docs/CONTRACTS.md:311`. Band: ENFORCED AND TESTED, no declared mutation.

## Aspirational

- **Pause latency.** When a session is paused, the worst-case time to honour it cannot be stated.
  Evidence: the pause envelope and the skip semantics are pinned, but the audit records the worst case as unbounded (`docs/audit-pause-stop-timeout.md:602`), and the `19 s` figure that circulates is one observed window, not a bound (`docs/2026-12-01_gen70-engineer-report.md:11`, `:24`). Band: ASPIRATIONAL, because no falsifiable test limits the latency.

- **The authority surface.** When the agent is told what it may do, that answer cannot yet be shown to agree with the store, the gate and the grant.
  Evidence: the advertised tool list is built once and rebuilt only when `enabled_tools` changes (`enabled_tools` is an `AgentConfig` field, `agent/config/models.py:381`; the advertised list is built once at `agent/core/agent.py:674`, `:684`, rebuilt on a hot swap only when `enabled_tools` differs at `:1062-1067`, and a full respawn rebuilds unconditionally at `:1221-1224`), and nothing compares it to `session_permissions`. Band: ASPIRATIONAL, because nothing tests the agreement.

- **The six named contexts.** When six contexts are named as ones the repo proposes to gate, those names cannot be relied on.
  Evidence: the names are proposed and not enforced by the ruleset (`docs/BRANCH_PROTECTION.md`, the `PROPOSED_NOT_ENFORCED` table). Band: ASPIRATIONAL, because the ruleset does not carry them.

- **Tool wrapping.** When a tool declares a narrow set of categories, that declaration cannot yet be relied on to describe what a call will be allowed to do: a helper that accepts another tool's name and instantiates it runs under the helper's categories, not the callee's.
  Evidence: the paginate helper executed `ContainerRemoveTool` and `HostBashTool` from a filesystem-only profile (`docs/ARCHITECTURE_MACHINE_MODEL.md:286-295`; three attempts at remediation, `8aa17e0d`, `0c125856`, `4a4bd692`, recorded at `:300-315`). The guard that would make this mechanical is parked, not enforced: `.thoughtmachine/knowledge/project/PRIORITIES.md:518`; the guard itself, `.thoughtmachine/working_docs/tool_no_wrapping_guard.py`, sits outside `tests/` and is not collected (`pyproject.toml:51-52`); its activation home, `tests/test_tool_no_wrapping.py`, has never existed on `dev` (`.thoughtmachine/knowledge/project/PRIORITIES.md:524`). Violation counts are deliberately not quoted here: the guard's header says 13 sites and '3 of 4 tests fail' (`:13-16`), while `PRIORITIES.md:525-527` records five tests and a static scan of 12 x rule (a), 0 x (b), 1 x (c). Band: ASPIRATIONAL, because the only guard today is convention and review.

## Contracts not assessed here

Contracts 1, 5 and 6 exist in `docs/CONTRACTS.md` (headings at `:29`, `:226`, `:283`) and are not labelled in this document, because the evidence for them was not gathered.
