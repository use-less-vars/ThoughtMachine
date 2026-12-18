# Host Port: the single chokepoint for host access

**Status: shipped, with one deferral.** `thoughtmachine/host_port.py`
exists, exports `host_run`, `host_run_async`, `HostRunResult`, `HostRunHandle`,
`AUTHORIZED_VALUES` and `CREDENTIAL_SHAPED`, and is the only module in `thoughtmachine/`
and `tools/` that may import `subprocess` without a pinned exception; every other
importer in those roots is on the scan's exception list (section 5), each with a
named reason. The scan's roots are those two directories; modules in other roots
are not yet covered. `tools/host_bash_tool.py`
and the `event_log` read in `tools/workspace/check_system.py` are migrated. One stdio
spawn in `tools/mcp_client.py` is still deferred (section 11) -- the async primitive it
was waiting on has shipped, so that migration is unblocked work now, not a wait. The
inherited-environment hole is closed in the default path: with `credential_inject=False`
the port strips credential-shaped keys inherited from the parent environment and audits
their names only (section 7).

This document describes what the code does today. Where it disagrees with a comment in
the source, the code and this document win, and the comment is a bug.

**Ruled by:** Main Gen 39, 2026-10-24 (design pass). Implementation wave: `host_port.py`
plus the migrations in section 11.

## 1. The claim

> Safety does not depend on tools being programmed correctly; it depends on the
> execution boundary refusing at the point of action. The host port is the boundary for
> host access.

> This is the first time the machine has a single chokepoint for host access that checks
> the kill switch at the point of action. Every prior guarantee about host access
> depended on the tool being honest at the gate. This one doesn't.

`host_run()` is *a* door to host execution, not the only one; the tree's door inventory
is normative in the `thoughtmachine/host_port.py` module docstring, pinned by
`tests/test_host_execution_door_inventory.py`. Where a caller does pass through it, the
check happens at the point of action instead of at the point where each tool's author
remembered to write it.

The port's guarantee is: every site is either through the chokepoint or enumerated in ALLOWED_EXCEPTIONS with a named reason. Not 'every site is through the port.' The pinning is the win; the migration is the follow-up.

Two qualifications belong here rather than in a footnote, because both are things a
reader will otherwise overestimate:

1. **CI enforces the convention in the honest case only.** `tests/test_tool_import_declaration_match.py`
   is an AST scan: any `import subprocess` outside `thoughtmachine/host_port.py` fails
   unless the module is on a pinned exception list. That list holds seven entries today:
   one documented deferral (`tools/mcp_client.py`, section 11) and six pre-existing
   importers marked out of scope for this wave -- `thoughtmachine/doctor.py`,
   `tools/ci_read_tool.py`, `tools/git_info_tool.py`, `tools/git_write_tool.py`,
   `tools/mcp_server_connect.py` and `tools/workspace/worker_execution.py`. Six of the
   seven spawn a host process; `tools/mcp_server_connect.py` imports the module only to
   catch `subprocess.TimeoutExpired` and launches nothing. `PINNED_IMPORTERS` pins the
   literal set of eight modules that import `subprocess` anywhere in the scanned roots.
   It catches the four static import forms -- module-level, `as`-aliased,
   `from subprocess import ...`, and function-local.
   It cannot catch reach built at runtime (`getattr(subprocess, "run")`,
   `importlib.import_module("subprocess")`); section 12 says so plainly.
2. **The port checks authority, not intent.** A caller that legitimately holds
   `host_bash:allow` and asks for something harmful is inside the envelope. Review and
   the red team are the controls for that shape (section 12).

## 2. The signatures

```
host_run(command, *, workspace_id, session_id, grain, shell=False, timeout=60,
         cwd=None, env=None, credential_inject=False, credential_ref=None,
         network_allowlist=(), client_type=None, effective_permissions=None,
         audit_dir=None) -> HostRunResult

host_run_async(command, *, workspace_id, session_id, grain, shell=False, timeout=60,
               cwd=None, env=None, credential_inject=False, credential_ref=None,
               network_allowlist=(), client_type=None, effective_permissions=None,
               pause_event=None, stop_event=None, audit_dir=None) -> HostRunHandle
```

`command` is what runs on the host, in the form that will actually be executed. It is
recorded verbatim in the audit line's `argv` field, so a pre-expansion form would produce
an audit line that does not describe what ran.

`shell=False` (the default) is **list form only**: passing a string with `shell=False` is
a `TypeError`, not a convenience, because `"echo a;b"` silently splitting on the shell
metacharacter is exactly the injection this port exists to prevent. `shell=True` accepts a
command string or an all-string sequence. This validation raises `TypeError`; it is not a
refusal and writes no audit line (section 4, step 9).

`workspace_id` identifies the workspace the call is attributed to and whose
`config.json` supplies both the kill switch and the cwd root. It must be a non-empty
string.

`session_id` is the calling session; it supplies the grants resolved in step 5 and the
attribution every audit line carries. It must be a non-empty string.

`grain` is the caller's declared host-execution grain -- a **category name**, not a
`category:value` pair (section 4). Passing it explicitly is what keeps the port from
needing to know which tool called it: the tool states the authority it believes it holds,
and the port checks that statement against the session's effective permissions.

`timeout` is in seconds and is enforced by the port, not by the caller (section 8).

`cwd` is the working directory on the host; `None` means the workspace root (section 6).
`env` is merged over the inherited environment and is the only point at which a caller can
add variables (section 7).

`credential_inject` (default `False`) is the credential path's explicit opt-in, and it
gates **both** sides of the credential boundary. At the default, a caller-supplied
credential-shaped `env` key is refused (step 7) and credential-shaped keys *inherited*
from the parent environment are stripped before the child is spawned (section 7). When it
is `True` both are forwarded instead, every `env` value must be an exact `str` (step 7b),
and the PRE audit line records `credential_inject: true` so the bypass is auditable.

`credential_ref` (default `None`) names **one** vault credential entry, and that entry's
name is also the child's env key: the port does not invent a variable name, so a name that
is not a usable env key (`^[A-Z][A-Z0-9_]*$`) is refused rather than renamed. The entry is
resolved **in the port** -- per call, the workspace scope first then the global one, never
cached -- and not by the caller or by the tool adapter that declared it; the resolved value
is merged into the child environment and nowhere else, so it is never audited, never
returned and never quoted in a refusal message. It requires the `credential` grain's `use`
level (step 7c). `network_allowlist` (default `()`) is the placement layer's declaration: a
host child's network is the host's and this placement has no per-destination control, so
any non-empty list is refused (step 10). `host_run_async` takes both parameters and runs
the same checks.

`client_type` is only consulted for `grain="mcp"` (step 6). `effective_permissions` is the
test/executor injection point that lets a caller supply its own authority map instead of
having it resolved from the vault. `audit_dir` overrides where the audit line lands
(section 9).

`HostRunResult` carries `exit_code`, `stdout`, `stderr`, `duration_ms`, `timed_out`,
`argv`, `grain`, `paused` and `stopped`, plus an `ok` property that is true only for
`exit_code == 0 and not timed_out and not paused and not stopped`. `exit_code` is typed
`Optional[int]` because the pause receipt has no exit status: a timed-out run reports
`exit_code == -9`; a paused run reports `paused=True` and `exit_code is None` (the wait
was abandoned on the caller's `pause_event` and the child was NOT killed -- it is still
running on the host); a stopped run reports `stopped=True` with the child's real exit
status (the caller's `stop_event` killed the process group). None of the three may be
read as success.

`host_run_async` returns a live `HostRunHandle` (section 11): `poll()` is the
non-blocking liveness check, `wait()` blocks (and honours the `pause_event` /
`stop_event` the start accepted, in slices of `PAUSE_SLICE_SECONDS`), `kill()`
terminates the process group, and the child's live `stdin` / `stdout` / `stderr` are the
handle's own streams -- the port never reads or closes them, so an async result's
`stdout` / `stderr` are empty strings. A pause abandons the wait WITHOUT signalling the
child; `kill()` on a paused handle reaps that child. A stop kills the process group. The
audit trail is one POST row per run, written by whichever of `poll` / `wait` / `kill`
first observes the child finish: a paused run's POST row carries `"paused": true`, a
stopped row `"stopped": true` (never both), and a paused handle that is killed later
writes NO second POST row -- the paused row stands.

## 3. What `host_run` checks, in order

The order is the implementation, not a description of it: each step is only safe given the
ones before it, and a version that performs them in another order is a different design.
Everything before step 10 is a refusal or a raise, never a silent widening.

1. **Grain must be a known category.** `grain not in AUTHORIZED_VALUES` -> refuse
   ("unknown permission grain ..."). This stops a caller naming a category the port has no
   value scale for -- there is no default grant and no fallthrough.
2. **Identity must exist.** `workspace_id` then `session_id` must be non-empty strings ->
   otherwise refuse ("host execution has no authority without a workspace/session").
3. **The session must belong to this workspace.** `_check_identity` asks the session
   registry for `session_id` and refuses when the row names a different workspace. An
   *unknown* session is acceptable only when the caller injected `effective_permissions`
   (an id-less/test caller carrying its own authority); otherwise the port has nothing to
   resolve grants from and fails closed.
4. **The operator's kill switch must be on.** `_workspace_config(workspace_id)` reads
   `<vault>/workspaces/<id>/config.json`, and `config.get("allow_host_resources") is not
   True` -> refuse, naming that path. `is not True` is deliberate: a missing file, a
   string `"true"`, or any other truthy value is off. This is the check no tool-level gate
   can make on the operator's behalf, and it is why the port exists.
5. **The session must actually hold the declared grain.** `_resolve_permissions` returns
   the effective map -- injected `effective_permissions` win, otherwise the grants are
   resolved from the vault for `(workspace_id, session_id)` through the security gate's
   disk mode, and **any** failure there is a refusal, never a default. The grant for
   `grain` must then be a string present in `AUTHORIZED_VALUES[grain]` (section 4). The
   `host_bash` refusal carries an extra sentence: the port cannot prompt -- no event bus,
   no queue, no interactive user -- so a session `ask` grant has nowhere to go and can
   never authorise a host command.
6. **`mcp` calls must come from an MCP client.** `grain="mcp"` with `client_type != "mcp"`
   -> refuse. Otherwise `mcp:connect` would be a general host-execution grain.
7. **No credential-shaped key in caller-supplied `env`** -- unless
   `credential_inject=True`. Any key matching `CREDENTIAL_SHAPED`
   (`TOKEN|SECRET|PASSWORD|KEY|PAT|CREDENTIAL`, case-insensitive) -> refuse, with a
   message pointing at the opt-in. The opt-in does not weaken the default: with it
   `False` the refusal is unconditional, so no caller can smuggle a credential-shaped key
   past the check by omission. Section 7 covers the inherited half of the boundary.
7b. **`credential_inject=True` demands plain-`str` `env` values.** Anything that is not an
   exact `str` raises `TypeError`, because `Secret` is a `str` subclass whose `__str__`
   returns `***` -- coercing it would hand the mask to the child. A raise, not a refusal,
   so it writes no audit line.
7c. **A declared `credential_ref` needs the `credential` grain's `use` level.** With a
   `credential_ref` supplied, the port reads a vault entry and hands it to the child, which
   is the `credential` grain's `use` tier and nothing else: any effective grant other than
   `use` refuses (the retired `credential: read` level no longer exists; a stored one folds
   to `banned` on load) and `ask` has nowhere to go -- the port cannot prompt. `credential`
   is deliberately **not** a row of `AUTHORIZED_VALUES` -- it is spent through a port
   *parameter*, never through a caller-named `grain`.
8. **cwd must be inside the workspace root.** `_resolve_cwd` returns the workspace root
   for `cwd=None`, and for an explicit `cwd` resolves symlinks and requires the result to
   equal the root or sit beneath it; otherwise refuse (section 6).
9. **argv must be well-formed.** `_build_argv` normalises the command and raises
   `TypeError` on an insane `shell`/`command` pair.
10. **`network_allowlist` must be empty.** A host child inherits the host's network and
   this placement has no per-destination control, so a non-empty allowlist is refused by
   name rather than silently ignored; only the empty list (the default) is admitted. The
   refusal lands before the PRE audit row, so a refused call leaves one `refused` line and
   no child.

The vault read for a `credential_ref` (section 7) happens after these checks and **before**
the PRE audit row, so a missing entry refuses with no `allow` line standing for a call that
never ran.

Refusals raise `PermissionError` with the reason as the message, and are audited on a
best-effort basis: one `refused` line when an audit destination resolves, nothing when it
does not (section 9.1). They do not return a typed result -- the earlier design sketch in
this document proposed one, and the shipped code chose an exception so that a refusal
cannot be mistaken for a result by a caller that forgets to check. A permitted call
proceeds to audit-PRE, spawn, audit-POST when a destination resolves; with none it is
executed unrecorded (section 9.1), because a missing destination never fails a call.

## 4. The grain is a category name

`AUTHORIZED_VALUES` is the whole authorization surface, and it is four rows:

| grain | values the port accepts | catalog levels |
|---|---|---|
| `host_bash` | `allow` | `banned / ask / allow` |
| `mcp` | `connect`, `full` | `banned / connect / full` |
| `network` | `outbound`, `write` | `banned / ask / write / outbound` |
| `git` | `write`, `write_on_feature_branch` | `banned / ask / read / write / write_on_feature_branch` |

A `grain` is a **key of this mapping** -- a resource in `security/resource_catalog.py`
(`host_bash`, `mcp`, `network`, ...) -- never a `"category:value"` pair. The value comes
from the session's effective permissions; the caller only names the category. Two
consequences worth stating:

- `network` deliberately has no `full` level in the catalog, which is why the port does not
  list one. A caller-written `"network:full"` string would be refused at step 1 anyway,
  because it is not a key of `AUTHORIZED_VALUES`.
- Because the port cannot prompt, `ask` is never an authorized value for any category here.
  In particular `host_bash` accepts only `allow`; a session sitting at `ask` is refused,
  not escalated and not prompted.
- `git` accepts the write tier only, and that is the fail-closed choice rather than an
  oversight: the port never sees the subcommand, so accepting `read` would let a
  read-only session spend the grain on an arbitrary host git subcommand. The one host
  git call the runtime makes is the per-session `git worktree add --detach` bootstrap in
  `tools/workspace/worktree_defaults.py`, which is a write. A below-write session is
  refused (and that bootstrap falls back to the workspace root), not widened.

## 5. What the port does not do about the taxonomy

The primitive-to-family mapping does not appear in this document, and its absence is the
design. It lives as named constants in `tests/test_tool_import_declaration_match.py`, next
to the scan that enforces them: one place, versioned, reviewable in the same diff as the
behaviour it constrains. A mapping restated here would be a second authority from the
moment it was written, and the scan's constants would drift from it silently.

The scan's rules, as pinned today:

1. `thoughtmachine/host_port.py` may import `subprocess` unconditionally; it is the
   positive control proving the scan actually finds imports.
2. Every other importer must be on `ALLOWED_EXCEPTIONS` with its reason, and that list is
   pinned by exact membership -- no duplicates, and no entry whose module no longer exists
   on disk (a stale allowlist is how these guards rot).
3. `tools/mcp_client.py` is on the list *only* as the documented deferral: it must still
   carry its deferral markers (`host_run_async`, `HostRunHandle`, `NotImplementedError`),
   so the exception cannot outlive its explanation.
4. `tools/host_bash_tool.py` and `tools/workspace/check_system.py` -- the two modules
   migrated in this wave -- must import no `subprocess` at all.

The scan's roots are the eight source trees that ship Python which can spawn --
`agent/`, `infra/`, `mcp_examples/`, `scripts/`, `security/`, `thoughtmachine/`, `tools/`
and `web_ui/`. Two gaps are named rather than implied: `tests/` is the deliberate
exclusion (spawning is the thing under test there, so a fixture that runs a subprocess is
doing its job), and the five top-level `*.py` files at the project root sit outside a
directory-only tuple. `import subprocess` does exist in both uncovered places today.

That last rule is the reason the migration is checkable rather than merely claimed: the
scan fails if a migrated module regrows the import.

## 6. cwd containment

`cwd` defaults to the workspace root, taken from the `root` key of
`<vault>/workspaces/<id>/config.json` and passed through `os.path.realpath`. One config
read serves both the kill switch and the root, so the two can never disagree.

- No usable `root` -> refuse. Not "fall back to the process cwd": a workspace that cannot
  say where it is gets no host execution.
- Explicit `cwd` -> `os.path.realpath(cwd)` must equal the root or start with
  `root + os.sep`. Symlinks are therefore resolved *before* the comparison, so a symlink
  planted inside the workspace cannot be used to reach outside it.
- Anything else -> refuse, naming both the requested path and its resolution.

**Behaviour change worth knowing:** before the port, `host_bash` ran in whatever directory
the agent process happened to inherit. Now it runs at the workspace root unless the caller
asks for a path inside it. A command that relied on the inherited cwd will now fail or, if
it is lucky, produce output relative to a different directory.

## 7. Environment and credentials

Credentials must reach a host child through `env`, never through `argv`: arguments are
visible in `ps`, in the audit line, and in whatever the child logs. The port is the only
code that constructs the child environment, so the rule can be asserted there once for
every caller.

What is enforced today, exactly:

- A **caller-supplied** `env` key matching `CREDENTIAL_SHAPED` is refused (step 7). No tool
  can hand a secret-value-shaped variable to a host child through `env=` and have it look
  routine.
- The child environment is `os.environ.copy()` merged with the caller's `env`. With
  `credential_inject=False` (the default), keys **inherited from the parent environment**
  that match `CREDENTIAL_SHAPED` are **stripped before the child is spawned**, and only
  their *names* are recorded in the PRE audit line under `stripped_env_keys`. If the agent
  process itself is running with `GITHUB_TOKEN` set, the host child no longer sees it.
- With `credential_inject=True` both halves are forwarded instead -- the caller's
  credential-shaped keys and the inherited ones. The PRE line records
  `credential_inject: true`, so the bypass is auditable rather than invisible.
- A declared `credential_ref` makes the **port** read one vault credential entry -- the
  workspace scope first, then the global one, per call and never cached -- and merge it into
  the child environment. The entry's **name is the child's env key**: the port does not
  guess a variable name, so a name that is not `^[A-Z][A-Z0-9_]*$` is refused rather than
  renamed as `something_else`. The read is gated at step 7c (`credential:use`); a missing
  entry, or any other credential-store error, refuses. The value reaches the child
  environment and nowhere else: it is never written to the audit trail, never returned on
  `HostRunResult`, and never quoted in a refusal message -- the PRE line records the entry
  **name** only (`credential_ref`, `credential_key_names`). The tool adapter declares the
  name and never resolves it: the gate, the read and the record all sit in the port.

The inherited-environment hole was real and it is closed in the default path; the code
labels the fix "the F-A closure" (W3a). Two limits belong next to that claim so it is not
overread. First, `CREDENTIAL_SHAPED` is a name-shaped regex, not an allowlist: a credential
exported under a name that matches nothing in it -- a connection string like
`DATABASE_URL`, whose *value* embeds a password -- is still forwarded and is not stripped.
Second, this covers environment variables only: a credential passed in `argv` is still
visible in `ps`, in the audit line and in whatever the child logs, which is why the rule at
the top of this section is about `env`. Anyone reading the constant as "the port never
forwards credentials" is reading a claim the code does not make; the accurate claim is
"the port does not forward credential-*shaped* names unless the caller opts in, and audits
the opt-in when it happens."

The port covers every host execution path that has been migrated to it. Git's `_exec_host_raw` is not yet migrated; the credential strip, kill switch, and audit do not govern git today. Git's git:read / git:write authorization continues on SandboxedExecution, unchanged. Container execution (`_exec_container_raw`) is likewise on its own path — filed as hygiene/git-exec-container-raw-not-port-audited.

## 8. Timeout semantics

The timeout is owned by the port. `subprocess.Popen(..., start_new_session=True)` puts the
child in its own process group; on timeout the port sends `SIGTERM` to that **group**, waits
`_KILL_GRACE_SECONDS` (5.0s), and sends `SIGKILL` to the group if it is still alive. A
timed-out call reports `exit_code == TIMEOUT_EXIT_CODE` (`-9`), `timed_out=True` and
`duration_ms` equal to the timeout in milliseconds.

The grace window exists because a well-behaved child that is told to stop should be allowed
to flush and exit; the `SIGKILL` exists because a child that ignores `SIGTERM` must not be
able to extend its own lifetime by refusing. Killing the group rather than the pid matters
because for a host command the process that matters is usually the one the shell started,
not the shell itself -- `subprocess.run(timeout=...)` alone would leave it running.

## 9. The audit trail

There are **two independent trails**, and they are not the same file:

### 9.1 `host_port_audit.jsonl` -- the port's own

Written by `_write_audit`, one JSON object per line, appended, best-effort by contract
(auditing failures never fail a call). Location resolution order: the `audit_dir`
argument, then `HOST_PORT_AUDIT_DIR`, then the log root from `agent._log_root.get_log_root()`.
If none resolves, nothing is written -- the port does not silently write to cwd.

Three record shapes:

```json
{"timestamp": "...", "event": "pre", "workspace_id": "ws-1", "session_id": "sess-1",
 "grain": "host_bash", "argv": ["ls"], "shell": false, "timeout": 60,
 "cwd": "/path/to/workspace", "decision": "allow"}
```

```json
{"timestamp": "...", "event": "post", "workspace_id": "ws-1", "session_id": "sess-1",
 "grain": "host_bash", "argv": ["ls"], "exit_code": 0, "duration_ms": 12}
```

```json
{"timestamp": "...", "event": "refused", "workspace_id": "ws-1", "session_id": "sess-1",
 "grain": "host_bash", "decision": "deny", "reason": "...", "argv": ["ls"]}
```

A permitted call therefore leaves **two** lines (PRE before the child exists, POST after it
returns); a refused call leaves **one**. The split is what makes a hung or killed call
traceable: the PRE line names the command, the workspace, the session, the grain, the shell
mode, the timeout and the resolved cwd before anything ran, and the POST line is a note
added to a record that already exists. On a refusal, `argv` is present only when the port
could build a best-effort preview; the record always carries `decision: "deny"` and
`reason`, which is the field to read when reconstructing why a call was stopped.

### 9.2 `host_bash_audit.jsonl` -- the tool's own

`HostBashTool` keeps its own six-field record: `timestamp`, `workspace_id`, `session_id`,
`command` (env values of length >= 6 redacted), `outcome` (`allow` / `deny` / `timeout` /
`allow` with an error note), `reason`. It writes `host_bash_audit.jsonl` in the same
directory the port uses when `audit_log_path` is supplied, so an operator sees both files
side by side -- but they are separate records written by separate code. The tool's line
says what the tool decided; the port's lines say what the boundary permitted.

### 9.3 Named exclusions -- execution paths outside the port's audit

Two execution paths are named exclusions from the port's coverage, so neither writes a
`host_port_audit.jsonl` record:

- **Git remote transport.** `GitReadTool._exec_host_raw` (`tools/git_info_tool.py`) runs git
  on the host through `SandboxedExecution`, not through `host_run`: git's remote traffic is
  not port-audited, and the port's credential strip, kill switch and audit do not govern it
  (section 7). Git's own `git:read` / `git:write` authorization is unchanged.
- **Container execution.** `GitReadTool._exec_container_raw` runs git inside the workspace
  resource container, likewise on its own path — filed as
  `hygiene/git-exec-container-raw-not-port-audited`.

Both are enumerated exclusions with a named reason, which is exactly the guarantee the port
makes (section 1); they are not oversights.

## 10. Error surfaces

- Refusal: `PermissionError`, message = reason, one `refused` audit line.
- Malformed `command`/`shell` pair: `TypeError` from `_build_argv`, no audit line (nothing
  was permitted or refused -- the call was never well-formed).
- Timeout: not an exception. A result with `exit_code == -9` and `timed_out=True`.
- Non-zero exit: not an exception. A result with `ok == False`.

## 11. Honest status: what is migrated, what is not

**Migrated and pinned by tests.**

| Site | What changed |
|---|---|
| `tools/host_bash_tool.py` | Calls `host_run(...)` instead of spawning directly; declares `host_bash:allow`; keeps its own six-field audit line on top of the port's. |
| `tools/workspace/check_system.py` (`event_log`) | The `tail -n 500` subprocess is gone; the event log is read in-process from `EventLogger.instance().file_path`, still fail-closed without a session scope and still filtered to attributable records. |

**Migrated in part.**

| Site | What is done | What is missing |
|---|---|---|
| MCP tool permission gating (`tools/mcp_manager.create_tool_class`) | stdio server classes declare `mcp:connect`; HTTP/SSE classes declare `network:outbound`. A session holding neither can no longer drive a stdio MCP server. | -- |
| MCP stdio spawn (`tools/mcp_client.StdioMCPClient.start`) | Nothing. It still calls `subprocess.Popen(...)` directly and therefore still bypasses the port. | The spawn itself is unmigrated. The blocker named here is gone: `host_run_async` / `HostRunHandle` now spawn and drive a live long-lived child (an MCP stdio child is long-lived, so the sync `host_run` still cannot express it). This is unblocked work, not a wait. |

The deferral is documented in a comment at the Popen site and pinned twice: the import scan
requires the deferral markers to stay while the import stays, and
`tests/test_mcp_client_uses_host_port.py` pins both the markers and the continued presence
of the `subprocess` import and the `Popen` call. The effect today is that this deferral is
a known, listed, tested exception -- not an oversight. It is not the only unaudited host
launch in the tree: five of the six pre-existing importers listed in section 1 also launch
outside the port, and section 9.3 names the execution paths the port does not audit at all.
(The sixth, `tools/mcp_server_connect.py`, imports `subprocess` only to catch
`subprocess.TimeoutExpired`; it never spawns a process. Counting all seven
`ALLOWED_EXCEPTIONS` entries plus `host_port.py` itself, `PINNED_IMPORTERS` holds eight.)

**Behaviour changes introduced by the migration.**

- `host_bash` runs at the workspace root, not in the agent's inherited cwd (section 6).
- A call with no resolvable identity, or with the workspace kill switch not exactly `true`,
  is refused. Tools that previously spawned first and checked later (or not at all) now see
  `PermissionError` before any side effect.
- A malformed `command`/`shell` pair raises `TypeError` instead of being passed to `Popen`.

**Known gaps, not fixed in this wave.**

1. The inherited environment is filtered by **name shape**, not by an allowlist
   (section 7): `credential_inject=False` strips credential-shaped inherited keys and
   audits their names, but a credential exported under a non-matching name is still
   forwarded.
2. The stdio MCP spawn (`tools/mcp_client.StdioMCPClient.start`) still calls
   `subprocess.Popen` directly. The async door it was blocked on has shipped; the
   migration itself has not been done (section 11).
3. Runtime-obfuscated reach defeats the import scan (section 12).

## 12. What the port does not cover

Two exclusions, stated so the next seat does not claim more than the port delivers.

**Obfuscated access.** Reach constructed at runtime -- `getattr(subprocess, "run")`, a
primitive fetched from a string, `importlib.import_module("subprocess")` -- defeats the AST
scan, and a tool that wraps such a call after migration is not caught by the port either.
The controls are review and the red team. This is a real hole and it is named as one.

**A tool with legitimate `host_bash:allow` used maliciously.** The port checks a grain it is
told; a caller that legitimately holds that grain and then asks for something harmful is
inside the envelope, and no boundary check at this layer distinguishes it from a harmless
call by the same caller. The controls are review and the red team.

Both are outside the port because the port is a boundary on authority, not a judge of
intent.

## 13. Guidance for the next module that needs the host

1. **Call `host_run`, do not shell out.** If you are writing `import subprocess`, you are
   writing the code the import scan fails on.
2. **Pass the grain as a category name** -- `"host_bash"`, `"mcp"`, `"network"` -- never
   `"host_bash:allow"`. The value is not yours to assert; the port reads it from the
   session's effective permissions and only checks that it is in the scale for the category
   you named.
3. **Pass real `workspace_id` and `session_id`.** They are the attribution on every audit
   line and the key the grants are resolved from. If you have no session, you have no host
   authority -- that is the design, not a bug to work around with `effective_permissions`
   outside a test.
4. **Do not assume the inherited cwd.** Ask for `cwd=` explicitly if you need a directory,
   and expect the workspace root if you do not.
5. **Do not assume the inherited environment is safe.** At the default
   (`credential_inject=False`) the port refuses credential-shaped keys *you* pass and
   strips credential-shaped keys it *inherited*, auditing their names. That is a filter on
   name shape, not an allowlist, so a credential whose variable name matches nothing in
   `CREDENTIAL_SHAPED` is still forwarded. Pass secrets as credentials through
   `credential_inject=True`, never as ordinary `env` values (section 7).
6. **A long-lived child needs the async door.** `host_run` is synchronous: it waits,
   enforces the timeout and returns. A child whose pipes stay open for the session (an
   MCP stdio server, an interactive process) uses `host_run_async` + `HostRunHandle`,
   which work today: `poll()` for liveness, `wait()` to block (honouring `pause_event` /
   `stop_event`), `kill()` for the process group, and the child's own live `stdin` /
   `stdout` / `stderr` on the handle. Pause abandons the wait without killing the child;
   the caller must `kill()` a paused child to reap it.
7. **Do not copy the `mcp_client` deferral pattern.** A comment explaining why a direct
   spawn is temporarily acceptable, plus two tests pinning the comment, is what the
   exception list looks like when it is honest. `ALLOWED_EXCEPTIONS` is not a fix -- it is
   a register of exceptions that already exist: seven entries, six of them pre-existing
   importers marked out of scope for the host-execution wave (section 1). Adding an eighth
   is a regression against the migration, not a way to ship. If your call blocks on the
   async primitive, say so in the wave that owns the async primitive rather than spawning
   directly.

## 14. Filed

2026-10-24, Gen 49, ruled by Main Gen 39. Taxonomy confirmed (Main, 2026-10-24).
`host_port.py` and the two migrations shipped after the design pass. `credential_inject`
shipped in W3, including the inherited-environment strip (W3a) that section 7 used to
describe as an open hole. `host_run_async` and `HostRunHandle` have since shipped -- the
async door is live today, including the `pause_event` / `stop_event` hooks -- so the
stdio MCP spawn is the one deferral still live.
