# The Intention Machine — resources the user brings, declared once and gated

Status: design note, 2026-12-31. Proposals are marked `[PLAN]`.
Measurements are on dev `75e6a1b3`; line numbers drift between commits and
between worktrees, so re-measure a cite before relying on one. This note
invents no path and no symbol that is not cited; where a symbol does not exist
yet that is said, and it is not cited.

Evidence classes: `[MEASURED]` read out of the tree at dev `75e6a1b3`;
`[PLAN]` proposed and not built; `[UNVERIFIED]` asserted but not measured in
this tree (an open PR, for instance); `[INFERRED]` a conclusion drawn from the
measurements rather than a line read; `[REFUTED]` a claim this window disproved.

Label: none.

---

## 1. What we are building — the Intention Machine

**The machine ships no fixed toolset.** The user states an intention — "sort
this list", "open a PR", "solve this model" — and the user **brings the
resources** that make it possible: an EE solver, a CI system, GitHub, an MCP
server, a TTY, a host program, a container. The machine's job is to offer the
agent the smallest thing that intention needs, not everything the product
happens to know how to do.

For every resource the user declares three things, once:

| Declaration | The question it answers |
|---|---|
| **verbs**, and the permission grain each verb maps to | what may be asked of it |
| **where it runs** — `container`, `host`, or `disabled` | where that work happens |
| **credentials** — `needs.credentials`, env-var NAMES only | what it may be given at call time |

- The agent reaches a resource **only** through its declaration and the gate.
  What the runtime offers the model is derived from the gate, not baked into an
  image: `agent/core/agent.py::_gate_offered_tool_names:694` is the offered
  tool-name set. `[MEASURED]`
- The agent and worker images therefore have **no git and no arbitrary host
  tool** of their own. Their tools *are* declared resources; an image that
  shipped git would be an undeclared second path to the host.
- The declaration vocabulary is already closed at the loader: placements
  `thoughtmachine/resource_definitions/loader.py::PLACEMENTS`, workspace
  switches `thoughtmachine/resource_definitions/loader.py::WORKSPACE_SWITCHES`,
  `needs.credentials` as the one legal `needs` key
  (`thoughtmachine/resource_definitions/loader.py::_NEEDS_KEYS:97`), and
  credential NAMES matching `thoughtmachine/resource_definitions/loader.py::CREDENTIAL_NAME_RE:92`.
  `[MEASURED]`
- **Authority is the user's declaration, expressed once** — not the outcome of a
  fallback chain in code. Today one resource is exactly such an outcome: a git
  call whose container is unavailable falls through to the host backend and
  records the routed mode as `host_fallback`
  (`tools/git_info_tool.py::GitReadTool._run_git_raw:1264`). `[MEASURED]`
  Replacing that chain with a recorded declaration is §5.

## 2. Threat model — a host subprocess is an arbitrary surface

A host process is not "a tool call that happens to be local". It runs **with
the user's own OS privileges**: every file the user can read, every socket the
user can open, every program the user can start.

**Git is the sharpest case.** The host port can check the grain, the kill switch
and the grant before it spawns a process
(`thoughtmachine/host_port.py::_preflight:1134-1443`) `[MEASURED]`, and none of
that constrains what the spawned process then does. A `git` run in a repository
the user does not control can execute code through hooks, `clean`/`smudge`
filters, `fsmonitor`, aliases and the pager. `[INFERRED]` — that follows from
git's own configuration surface, not from a line in this tree.

So the question to ask is **"what boundary holds this call"**, never "did we
pass the right flag". A flag suppresses one surface and leaves the rest (§7).

**If nothing holds the call, the user must have said yes twice**: once that this
workspace may reach the host at all (the kill switch, §3), and once that *this
resource* is placed on the host (§5). A resource placed `host` in a workspace
whose switch is off does not run. A `container`-placed resource does not become
a host resource because the container was missing.

**Least privilege is the design rule.** A solver that does arithmetic is not a
shell: it is a declared argv list built from validated arguments, and there is
no way to run an undeclared executable
(`tools/host_solver_tool.py::SOLVER_DEFINITIONS:234-236`,
`tools/host_solver_tool.py::SolverDefinition.build_argv:139-175`) `[MEASURED]`.
The same reasoning is why declared verbs are narrow: a GitHub resource offers
`pr_create`, not "run `gh`".

**Credentials are resolved at call time.** The workspace names an env-var NAME;
the port resolves NAMES into the environment at the call
(`thoughtmachine/host_port.py::_credential_names:964`), and a caller-supplied
credential-shaped env value is refused before the spawn
(`thoughtmachine/host_port.py::CREDENTIAL_SHAPED:168-170`). `[MEASURED]` A
credential never travels in argv, and never enters the model's context.

## 3. The kill switch: `allow_host_resources` (one question, stated verbatim)

The workspace switch `allow_host_resources` answers exactly one question:

> **Is anything in this workspace allowed to reach the host at all?**

- **OFF** — nothing in this workspace can touch the host, ever: not a built-in,
  not a user-declared resource, not whatever a session asks for. There is no
  fallback that goes around it. The reader admits one enabling value, JSON
  `true`: `tools/host_resource_policy.py::workspace_allows_host_resources:61-74`,
  and the port reads the same workspace config itself at
  `thoughtmachine/host_port.py::_workspace_config:495`. `[MEASURED]` Git's host
  backend is refused by
  `tools/git_info_tool.py::GitReadTool._host_execution_denied_reason:578`.
  `[MEASURED]`
- **ON** — the host is a permitted **category**, not permission for any
  particular resource. Whether *this* resource runs on the host is its placement
  (§5). ON says "the host is on the table"; it never says "put this on the
  table".

The switch name lives in the loader's closed set
(`thoughtmachine/resource_definitions/loader.py::WORKSPACE_SWITCHES`, read at
`thoughtmachine/resource_definitions/loader.py:87-89`) `[MEASURED]`, beside
`allow_docker` and `None`.

**It is not a fallback grant.** That is the misreading this window corrected.
The #926 branch read the switch as permission to fall through: with the switch
on, a git call whose container was unavailable or had degraded ran on the host
anyway (`tools/git_info_tool.py::GitReadTool._run_git_raw:1264`,
`tools/git_info_tool.py::GitReadTool._exec_host_raw:1509`). `[MEASURED]`

PR **#935** removes that branch: head `281deb97`, based on dev `75e6a1b3`. It is
not on dev, so it is described in prose here and **not cited** `[UNVERIFIED]`.
With #935 in, an unavailable git container is a **refusal naming its layer**,
never a promotion to the host.

**Four authorities, and none implies another.** Every authority that applies
must permit:

| Question | Authority | Scope |
|---|---|---|
| May this workspace reach the host at all? | kill switch `allow_host_resources` | workspace |
| Where does this resource run, or is it disabled? | placement (§5) | resource, per workspace |
| Is this grain within what this workspace permits? | workspace ceiling — `security/security_gate.py::apply_workspace_ceiling:264-426` | workspace |
| Did this session ask for this entry, and with what policy? | session grant — `security/resource_catalog.py::normalize_session_grant:523-640` | session |

`[MEASURED]` The composition is **narrowing, never widening**: the ceiling
narrows the grant, the grant is deny-by-absence, the switch is JSON `true` only,
placement narrows the resource's declared placement. An invocation runs exactly
when every authority that applies allows it — and the refusal names the first
authority that said no. Nothing in this note lets one authority answer another's
question.

## 4. Three classes of where code runs (do not conflate them)

Only one of the three is a sandbox. The words matter, because "it runs in the
sandbox" has been said of all three.

**(a) A Docker container — the strongest boundary.** Namespaces, cgroups and
mounts are enforced by the kernel, not by our code. The container's *envelope*
(which image, which mounts, which envelope settings) is a **birth certificate,
not a setting**: it is fixed at create time, and changing it means a different
container rather than a reconfigured one. `[INFERRED]` What decides whether a
container may exist at all is a fail-closed admission step
(`docs/CAPABILITIES.md:98-101`). `[MEASURED]`

**(b) A subprocess on the host, through the host port — no kernel boundary.**
Same kernel, same uid, same filesystem view as the user's own session. The only
boundary is **who was allowed to open the door**. The port checks, in order
(`thoughtmachine/host_port.py::_preflight:1134-1443`):

1. the grain is one the port accepts;
2. a workspace id and a session id are both present;
3. the identity is consistent with the effective permissions;
4. **the workspace kill switch is JSON `true`** — a missing or non-boolean value
   refuses fail-closed;
5. the effective grant for this grain permits the call;
6. no credential-shaped environment value was passed by the caller;
7. the cwd is contained;
8. the argv is typed.

`[MEASURED]` `thoughtmachine/host_port.py::host_run_async:1705-1834` shares
that preflight, so the synchronous and asynchronous doors cannot drift.
`[MEASURED]` Steps 4 and 5 are two of the four authorities of §3, checked in
that order, so the refusal names the first authority that said no — not the
last — and nothing was spawned. One door means one audit row per call:
`thoughtmachine/host_port.py::_write_audit_or_refuse:592`,
`thoughtmachine/host_port.py::_write_audit_after_run:600`,
`thoughtmachine/host_port.py::AUDIT_FILENAME:173`. `[MEASURED]` Where host doors
exist at all is an inventory rather than a claim: Contract 11 counts seven of
them in three kinds, and a new one must be added there
(`docs/CONTRACTS.md:593`). `[MEASURED]` Git on this class is severe (§2). A
user-written solver on this class is *designed* safe: narrow verbs, its own
input, no shell.

**(c) In-process Python file tools — the "jailed host".** Our own Python, on the
host, with the user's privileges, confined by a **path check written in
Python**. The trust anchor is code, not the kernel:
`tools/read_file_confined_tool.py` refuses absolute paths, refuses a `..`
component lexically even when it would resolve back inside the root
(`tools/read_file_confined_tool.py:135-140`), and refuses a symlink escape by
comparing realpaths (`tools/read_file_confined_tool.py:144-150`,
`tools/read_file_confined_tool.py::ReadFileTool._within:84-86`). `[MEASURED]`
It is thorough and it is still a check-then-open: the `realpath` and the `open`
are two separate calls
(`tools/read_file_confined_tool.py::ReadFileTool._read:96`,
`tools/read_file_confined_tool.py:190`), which is a TOCTOU gap no Python
confinement closes. `[INFERRED]` Call this class what it is — a jailed host — so
nobody mistakes it for the sandbox in (a).

## 5. The placement model: `{container | host | disabled}`, per resource, per workspace

**One stored key, not a resolution.** `[PLAN]` The workspace config
(`<vault>/workspaces/<workspace_id>/config.json`, the same file
`thoughtmachine/host_port.py::_workspace_config:495` reads) gains
`resource_placement.<resource>`, a JSON object whose values are one of three
words: `container`, `host`, `disabled`. It is a **stored fact** — written when
the operator sets it, read when a call is considered — not the outcome of a
chain that decides at call time. The write path that validates a workspace's
stored permissions is
`agent/config/resource_catalog.py::validate_workspace_permissions:236-331`.
`[MEASURED]`

- **Orthogonal to the other three.** Placement says *where*, or that the
  resource is not usable here at all; the ceiling, the session grant and the
  kill switch say *whether* it may be used at all. **Both sides must permit**,
  and neither implies the other. `disabled` is a denial in itself and is named
  as its own layer in the refusal.
- **Behaviour-neutral by default.** `[PLAN]` An absent key resolves to today's
  implicit placement, so landing the key changes nothing: git is declared
  `container` (`thoughtmachine/resource_definitions/git.json:10`, and its tool
  catalogue `execution_mode` at `agent/config/resource_catalog.json:3`), the EE
  solver is declared `host`. The default is derived from the declaration, so
  there is one source of truth rather than a new one.
- **Two catalogues today, and they are not derived from one another.**
  `thoughtmachine/resource_definitions/*.json`, read by
  `thoughtmachine/resource_definitions/loader.py::load_definitions:125-162`,
  carries `placement`, the entry map and the workspace switch;
  `agent/config/resource_catalog.json:3` is a twelve-entry list carrying
  `execution_mode`, `required_workspace_switch`, `permission_grain_set` and the
  tool names. Both name the same twelve resources — `ci`, `container`,
  `credential`, `ee_solver`, `filesystem`, `git`, `host_bash`, `jtag`, `mcp`,
  `network`, `tty`, `visual` — and neither is generated from the other. The
  declared placements are four `container` (`container`, `filesystem`, `git`,
  `visual`), six `host` (`ci`, `credential`, `ee_solver`, `host_bash`, `mcp`,
  `network`) and two display-only with no placement at all (`jtag`, `tty`,
  refused those fields by
  `thoughtmachine/resource_definitions/loader.py::_DISPLAY_ONLY_FORBIDDEN:100`).
  `[MEASURED]` The definitions are pinned against the security constants they
  replace (`tests/test_resource_definitions_single_source.py:3`) `[MEASURED]`;
  what is **not** pinned is `placement` against `execution_mode`, which agree
  today by inspection only. Deriving the default from the declaration is what
  keeps the new key from becoming a third opinion.
- **A fourth value exists in the loader and is not part of this model.** The
  loader's closed set also admits `sandbox`
  (`thoughtmachine/resource_definitions/loader.py::PLACEMENTS`, at
  `thoughtmachine/resource_definitions/loader.py:80`). `[MEASURED]` This note
  does not silently absorb it: it is recorded as an open question below, and a
  stored value outside `{container, host, disabled}` is refused, never mapped
  onto one of the three.
- **Served, so the agent and the UI read the same value.** `[PLAN]`
  `thoughtmachine/resource_definitions/loader.py::resource_catalog_view:463` is
  today's catalogue view; the effective placement is served with it, so the
  operator's screen and the agent's offered set cannot disagree.
- **The UI must say what `host` MEANS.** `[PLAN]` Wherever a resource is offered
  under a host placement, the surface says in plain words: *runs as your OS
  user: can read your files and start programs*. A control that reads like its
  container sibling is a permission state the operator cannot evaluate. The
  selector itself is an operator surface and comes after slice 1.
- **Refusal wording, per branch.** Each branch names its layer, so the reader
  knows which authority to go and change:
  - switch off → names `allow_host_resources`;
  - container unavailable → names the **container** layer; there is no fallback
    (#935, §3);
  - `disabled` → names the placement;
  - an unknown or garbled stored value → **refuses and names the value** it
    read. Never default-to-allow, and never a silent `container`.
- **Migration of a legacy stored value.** `[PLAN]` `execution_mode` has been
  stored per workspace for git and read by
  `tools/git_info_tool.py::GitReadTool._git_execution_mode:1813-1828` (which
  returns `container` unless the stored value is exactly `host` or `container`)
  `[MEASURED]`. That stored value migrates once into
  `resource_placement.<resource>`, and after migration the legacy key is no
  longer consulted.

**Open questions, recorded rather than absorbed `[PLAN]`:**

1. Is the loader's `sandbox` value ever a placement a workspace may store, or a
   synonym that should go? This note refuses it instead of mapping it.
2. Does an absent key for a *user-declared* resource mean `disabled` (the
   fail-closed reading) or the declared placement? Contract 10's own slice-1
   note is "Slice 1 is HOST placement only"
   (`docs/design/contract10-user-resources-2026-12-26.md:4`). `[MEASURED]`
3. Does `disabled` stay a placement, or become a ceiling denial? This note keeps
   it in placement: it is a statement about the resource, not about a session's
   grain.
4. Does the placement decision belong to the gate or to the resource layer? The
   gate knows the ceiling and the grant; the resource layer knows the container.
   This note proposes only that it is decided once.

## 6. Four examples that fix the vocabulary

**(a) The mother on Windows: "sort this list".** She brings a solver, declared
with its verbs and placed `host`; she brings nothing else — no git resource, no
shell. The agent is offered that one tool, the call goes through the host port,
and she gets a sorted list. Two things this fixes: the switch is *her* answer to
"may this workspace reach the host at all", and she must never be told that it
means "the agent can use my PC" — what she is shown is the sentence in §5 about
the resource she brought, running as her OS user. On Windows there is no host
uid to borrow: `agent/config/defaults.py::host_user:214` returns `None` and the
container create sites supply `user="0:0"` instead
(`docs/CAPABILITIES.md:106-112`). `[MEASURED]` A security argument that reads
"this runs as a non-root container user" does not hold on Windows.

**(b) A doctors' office under GDPR.** Patient data may only go to allowed
destinations. That is a **destination** question — an allowlist over outbound
targets — and it is a different axis from placement: `host` does not mean "any
destination", and `container` does not mean "a safe destination". Placement does
not answer it at all. There is no destination allowlist to point at today: the
Contract 10 design's port receipt says a non-empty `network_allowlist` is
*refused* — the field exists as a refusal, not as a control
(`docs/design/contract10-user-resources-2026-12-26.md:216`). `[MEASURED]` Out of
scope for this arc (§8), and named here so nobody believes placement covered it.

**(c) The EE solver as a host resource.** Verbs `solve` and `validate`, placement
`host`, no credential — the shipped solver declares an empty
`needs.credentials` list
(`tools/host_solver_tool.py::_declared_needs_credentials:199-216`) — and a
narrow surface: a declared argv list, not a shell
(`tools/host_solver_tool.py::SolverDefinition.build_argv:139-175`, entered
through `tools/host_solver_tool.py::HostSolverTool.execute:588`). `[MEASURED]`
One switch, one placement, one resource, no widening.

**(d) GitHub.** Verbs `pr_create`, `pr_status`, `pr_comment`, through **one**
generic invoking tool that runs them through the host port. `[PLAN]` The agent
sees one tool with declared verbs — not three tools, and not a shell with `gh`
in it; each verb is an entry that gates separately. `GH_TOKEN` is named in
`needs.credentials` (a NAME, per
`thoughtmachine/resource_definitions/loader.py::CREDENTIAL_NAME_RE:92`) and
resolved at call time (`thoughtmachine/host_port.py::_credential_names:964`).
`[MEASURED]` Every call writes one audit row
(`thoughtmachine/host_port.py::_write_audit_or_refuse:592`). Observing CI is not
a blocking call: it is polling the job (§7).

## 7. Pushbacks that stand (kept, dated 2026-12-31)

- **`--no-verify` is a mitigation, not a fix.** Hooks are one of the surfaces a
  host `git` call reaches, not the only one: `clean`/`smudge` filters,
  `fsmonitor`, aliases and the pager all still run. The only boundary that holds
  them is the OS user — which is why placement and the kill switch are the
  controls (§2). `[INFERRED]`
- **Host attestation is prose, not a checkbox.** To assert "this host resource
  is safe" somebody writes down what it can reach and why that is acceptable. A
  tick in a UI attests nothing.
- **GDPR destination allowlisting is its own axis** (§6b) — not solved by
  placement, and out of scope here.
- **Async = poll first, wake later.** Call the verb → a job handle → a bounded
  `wait_for_job` → on timeout **poll** the status. Never an unbounded block,
  never fire-and-forget. The executor's own axis is duration, not placement:
  every tool belongs to exactly one signal class
  (`agent/core/tool_signal_classes.py:35-39`), there is no default
  (`agent/core/tool_signal_classes.py:19`), the bounded-sync deadline is 120
  seconds (`agent/core/tool_signal_classes.py:42`) with an operator override
  (`agent/core/tool_signal_classes.py:44`), and the deadline is a WAITER-side
  bound, not a syscall interrupt
  (`agent/core/tool_signal_classes.py:24-31`). `[MEASURED]` Placement never
  changes a tool's class: a `bounded_sync` tool placed on the host still expires
  at the wall-clock deadline.

## 8. Scope of this arc

**In.**

1. **Placement control, slice 1** `[PLAN]` — the stored key
   `resource_placement.<resource>`, served with the resource catalogue, and
   enforced once on the way in. Behaviour-neutral: an absent key means today's
   implicit placement (§5).
2. **The GitHub resource** `[PLAN]` — a definition file carrying
   `needs.credentials`, its verbs, and its placement.
3. **The generic invoking tool through the host port** — **one** tool, verbs
   gated per entry, one audit row per call, credential resolved at call time.
   That is Contract 10's receipt 4 (*gate*: a verb the effective grant denies is
   not offered, and a call that arrives anyway refuses naming the layer,
   `docs/design/contract10-user-resources-2026-12-26.md:215`) and receipt 7
   (*call*: define → import → call a verb end to end,
   `docs/design/contract10-user-resources-2026-12-26.md:218`). `[MEASURED]` The
   contract itself is `docs/CONTRACTS.md:519`, and its own verdict today is GAP:
   there is no generic invocation tool in the tree. `[MEASURED]`
4. **One PR cycle end to end** `[PLAN]` — an agent opens the PR and then
   observes its CI by polling the job (§7).

**Out.**

- No new sandbox class, and no kernel work: the container boundary of §4a is
  used as it is.
- No destination allowlist (§6b).
- No fifth authority: the ceiling, the session grant and the kill switch keep
  the questions they already answer (§3).

## 9. What this window taught us (dated 2026-12-31; measured vs inferred)

- **A UI badge without a ledger row is a lie.** If the surface claims a
  capability, check the contract ledger row that proves it; a badge is not a
  receipt. `[INFERRED]`
- **Guard polarity.** A guard that reads the wrong branch of a condition is
  worse than a missing guard: it looks like enforcement and answers the opposite
  question. `[INFERRED]`
- **The kill-switch semantics of §3.** #926 read `allow_host_resources` as
  permission to fall through to the host; #935 removes the fallback. The switch
  is a category permission, never a fallback grant. `[MEASURED]` on dev; the
  #935 side `[UNVERIFIED]`.
- **`execution_mode` is the ROUTED mode — what actually happened — not the
  declared placement.** At dev a git call records `host_fallback` when its
  container could not be used
  (`tools/git_info_tool.py::GitReadTool._run_git_raw:1264`). `[MEASURED]` That
  is exactly why §5 adds a **stored** placement: a routed mode is a report, not
  a policy.
- **The offered toolset is a frozen seam.** What the model can see is computed
  once for the runtime tool list from the gate
  (`agent/core/agent.py::_gate_offered_tool_names:694`), so a capability added
  later stays invisible until the offered set is re-derived. `[MEASURED]`
- **The tm-exec pid path.** A docker exec behind a pidfile is addressed by a
  token-keyed path, `<pid_dir>/.tm-exec-<token>.pid`: the prefix is
  `infra/container_exec_kill.py:125` and the path is built by
  `infra/container_exec_kill.py::pidfile_path:186`. `[MEASURED]`
- **uid 0 on Windows.** On Windows there is no host uid to borrow:
  `agent/config/defaults.py::host_user:214` returns `None`, and the create sites
  supply `user="0:0"` instead (`docs/CAPABILITIES.md:106-112`). `[MEASURED]`
- **Delivered defaults vs stored config.** A workspace seeded with
  `{"name": "", "email": ""}` has a key the UI can edit and no identity: the
  seed is a delivered default, not stored config
  (`infra/container_env.py:80`,
  `infra/container_env.py::workspace_git_identity:65`). `[MEASURED]` Read stored
  config as "the operator said so" only when it is non-empty.
- **The limits of `--no-verify`** (§7). `[INFERRED]`
- **The file-tool trust anchor is code.** The jailed host of §4c is a path check
  — lexical `..`, then a realpath symlink comparison, then an `open`
  (`tools/read_file_confined_tool.py::ReadFileTool._read:96`,
  `tools/read_file_confined_tool.py:190`): a check-and-open gap, not a kernel
  boundary. `[MEASURED]` for the three sites, `[INFERRED]` for the gap.

**How this note stays honest.** Every `file:line` above was measured on dev
`75e6a1b3` in one tree in one session; line numbers move, so re-measure a cite
before relying on one (`docs/ARCHITECTURE_SPINE.md:172`). The #935 branch is
described in prose because it is not on dev. Where a proposal names a module or
a symbol that does not exist yet, it says so instead of citing it. When this
note and a contract in `docs/CONTRACTS.md` disagree, the contract wins while the
code agrees with it, and the note is wrong.
