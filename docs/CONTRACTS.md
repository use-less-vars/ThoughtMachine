# Contracts — the invariants this machine names, and what pins each one

This ledger names the invariants the machine actually guarantees, each with the exact code site that
enforces it and a test that fails when the behaviour it pins is broken — proved by hand, where it has
been proved, and marked GAP where it has not. Every test it names is run by
the fast contract gate (`.github/workflows/contract-gate.yml`), which runs more than it names: the gate
enumerates thirty-four test files today and this ledger cites twenty-three of them, because
`tests/test_contracts_ledger_parity.py` enforces *cited ⊆ run* rather than equality, and the uncited
extras are gate-only additions explained in that workflow's own header. Parity with the other ledger —
the invariant list in `.thoughtmachine/knowledge/project/architecture_invariants.md` — is enforced by
`tests/test_invariants_ledger_parity.py`, so every numbered invariant there must name a contract here
or an explicit gap. What the gate does is re-run these tests and fail the job when one is red; it does
not mutate the code to show that a test *can* fail — that job mutates nothing, while the workflow's
separate `mutation-gate` job mutates exactly the guards declared in `scripts/mutation_specs.py`, whose
reach is stated below — so a green gate states that the named tests passed, which is a statement about
the tests, not a proof about the control. It does not claim the wider suite is worthless — it claims that
the invariants this ledger names are the merge-blocking ones: Contract Gate is among the contexts
`dev` requires (measured; see *What CI actually runs — and what this document does not claim* below),
so a change that turns one of the thirty-four files red cannot merge — provided the named test detects
the break, which is the verdict column's claim and not the gate's — and a change that breaks anything
else is still caught by the main matrix.

Verdict vocabulary: **ENFORCED** — the code site enforces it and a named test fails when that behaviour
is broken; removal was tried by hand only where this document records that it was tried, and the gate
itself never mutates anything.
**PARTIAL** — enforced, but at least one part of the invariant is not pinned by the tests named here.
**GAP** — a part of the invariant has no detecting test at all.

## Contract 1: The permission boundary — a caller-supplied session id is unrepresentable

**Invariant:** No tool's model-visible JSON schema advertises `session_id`, and a `session_id` supplied
by the caller (the model hallucinating one, or an attacker injecting one into the arguments) never
reaches the tool as an authority fact.

**Enforcement site:** `tools/base.py::ToolBase` — `ToolBase.session_id` (with the C68 comment at
`:77-84`), the reader that consumes the fact at
`tools/base.py::ToolBase._resolve_registry_workspace`
(`session_id = getattr(self, 'session_id', None)`, then a `SessionRegistry` lookup), and the authority
pair in `agent/core/tool_executor.py` that makes a caller-supplied value unreachable: the discard at
`agent/core/tool_executor.py::ToolExecutor._execute_single_tool` (`tool_args.pop('session_id', None)`,
before validation) and the injection at `:818` (`tool_args['session_id'] = session_id`, from the
executor's own authenticated value):

```python
    session_id: SkipJsonSchema[Optional[str]] = Field(
        default=None,
        exclude=True,
        description="Session ID injected by ToolExecutor",
    )
```

`SkipJsonSchema` removes the field from `model_json_schema()` and therefore from
`model_to_openai_tool`; the value is an authority fact injected by `ToolExecutor` (popped out of the
caller's arguments before validation), never an argument.

**Mutation-proof test:** `tests/test_worker_security.py` — `120 assert "session_id" not in properties,
sorted(properties)` (replacing `SkipJsonSchema` with plain `Optional[str]` makes the field reappear in
the schema and this assertion fail), plus `84 assert recorded["session_id"] == AUTHENTICATED, recorded`
and `92 assert recorded["session_id"] != CALLER, recorded` (injection precedence). Also
`tests/tools/test_tool_schemas.py` — `74 assert worker.session_id == "sess-injected"` and
`80 assert "session_id" not in dumped` (the `exclude=True` half).

**Verdict:** ENFORCED — both halves are asserted: the field cannot be advertised, and a caller value
cannot win.

Note: the design brief's tests/test_identity_injection.py does not exist in this tree, so no such file
is cited here; the property is covered by the two real files above.

## Contract 2: The trust boundary fails closed

**Invariant:** When the permission store cannot be read (missing, corrupt, or raising), the effective
permission profile is the deny-all shape rather than a permissive default; and every allow/deny
decision denies on an unknown category, on a value the session does not grant, and on ASK with no
interactive approver.

**Enforcement site:** `security/security_gate.py::get_effective_permissions` — whose disk-mode
exception handlers force the deny-all sentinels (`1210-1212` for the unreadable-store handler, its
unreadable-grant twin at `1240-1241`, and the unusable-ceiling handler at `1276-1293`, which denies
rather than keeping an un-capped, fail-open session):

```python
            fail_closed_reason = f"{type(exc).__name__}: {exc}"
            session = _DISK_FAIL_CLOSED_SESSION
            workspace_permissions = _DISK_FAIL_CLOSED_CEILING
```

plus the allow/deny deciders `check_required_categories`
(`security/security_gate.py::check_required_categories`), `check_atomic_operation`
(`security/security_gate.py::check_atomic_operation`) and `check_requires_resource`
(`security/security_gate.py::check_requires_resource`):

```python
        allowed = effective.get(category)

        if allowed is None:
            return False, f"Permission denied: Unknown category '{category}' required by tool."

        result = _value_satisfies(required_value, allowed)

        if result is False:
```

`_denial_layer_label` (`security/security_gate.py::_denial_layer_label`) is NOT an enforcement point:
it returns denial-message text and is called only from `_denial_clause`
(`security/security_gate.py::_denial_clause`, the call at `:762`). It can
neither allow nor deny a call and must not be cited as the trust boundary.

**Value direction — which way an unusable ceiling fails.** `apply_workspace_ceiling`
(`security/security_gate.py::apply_workspace_ceiling`) answers two questions that are easy to conflate. An unknown ceiling
**value** on a KNOWN resource — a level token outside that resource's vocabulary, or a value of the
wrong type for it — is fail-**CLOSED**: it is logged and the grain is denied outright (`banned`, or
`False` for the boolean `container` grain) via `_ceiling_fail_closed_value`
(`security/security_gate.py::_ceiling_fail_closed_value`, used at `:457`, `:491` and `:504`), so a typo in a security
ceiling can never silently mean "no restriction". An unknown ceiling **resource** key stays
fail-**OPEN** (warn and ignore, `:355-362`), because a workspace map written by a newer build must not
break session resolution; the *mapping-missing* case is no longer silent either (`:363-377`, see
Known gap 6). Unreadable on-disk configuration is fail-closed — Contract 2's first half.

**Precedence inside the cap.** The evaluation order in `apply_workspace_ceiling` is part of the
invariant, not an implementation detail: (1) unknown resource key → warn, ignore (`:355-362`); (2) a
recognised resource with no session-side mapping → warn, skip (`:363-377`); (3) `host_bash` is
intercepted onto its own scale `banned < ask < allow` before generic rank normalisation (`:390-433`),
so an `ask` ceiling over an `allow` grant caps to `banned` instead of fabricating a prompt level;
(4) legacy ceiling values are read by `normalize_ceiling`
(`security/permission_axis.py::normalize_ceiling`)
subject to a two-way legality guard — translated only when the raw token is NOT already legal *and*
the target IS (`:471-479`) — so `full` caps to `write` on `git`/`filesystem`/`network` while a legal
`full` on `mcp` is untouched; (5) vocabulary membership, else fail closed (`:480-492`); (6)
`_WORKSPACE_CEILING_LEVELS` rank lookup, else fail closed (`:496-505`); (7) rank ≥ 4.0 is unlimited
(`:506-507`); (8) otherwise the more restrictive rank wins (`:509-535`).

**Mutation-proof test:** `tests/test_security_gate_disk.py` for the fail-closed source —
`139`, `156`, `174`, `189`, `228`, `341` and `399` each assert `eff == ALL_BANNED` for missing session
record, corrupt sidecar, missing config, corrupt config, present-config-without-`permissions`,
schema-invalid ceiling and the unknown-I/O policy; `85 assert eff["filesystem"] == "read"  # capped by
ceiling` dies if the ceiling cap is dropped; `258 assert disk == legacy` pins disk/legacy parity;
`404 assert getattr(eff, "_fail_closed_reason", "") != ""` dies if the reason is not recorded. For the
deciders, `tests/trust/test_gate_contract.py` — `601 assert ok is True, ...`, `613 assert ok2 is False,
msg2` and `614 assert "denied" in msg2.lower()` (a worker footprint narrowing write→read must deny the
write; returning `True` or a non-denial message fails). For the ceiling direction, three files:
`tests/test_ceiling_value_fail_closed.py` — `27 assert result == {"filesystem": "banned"}` (an
unknown level denies instead of leaving the grant standing), `51 assert result == {"filesystem":
"write"}` (an unknown *resource* still fails open), `92`/`98` (a stray `full` caps to `write` where
that level is legal) and `115` (a legal `full` on `mcp` is untouched); loosening any of them back to
fail-open turns exactly those assertions red. `tests/test_ceiling_map_completeness.py` — `25 assert
missing == []` (every recognised ceiling resource has a session mapping) and `48 assert
apply_workspace_ceiling({"ci": "banned"}, {"ci": "read"}) == {"ci": "banned"}` (the historical `ci`
no-op is closed). `tests/test_permission_hierarchy.py` — `208 assert got == _expected(grain, session,
ceiling)` across the full grain × session × ceiling matrix, `255 assert got == "banned"` (a denied
ceiling beats the most permissive session), `272 assert got == "banned", "an ask ceiling must never
emit a prompt level"` (host_bash) and `274 assert got == "ask"` (the ask-legal grains, where the ask
ceiling resolves to the ceiling level itself).

**Verdict:** ENFORCED for `get_effective_permissions` and for `check_required_categories` as exercised
by those two files (verified in this tree: 11 passed and 43 passed respectively), and now also for the
ceiling direction itself — the three ceiling files fail if an unknown ceiling value is loosened back
to fail-open, if any catalog resource loses its session mapping, or if the grain × session × ceiling
matrix drifts. `check_atomic_operation`
and `check_requires_resource` are not imported by either cited file — see Known gaps.

## Contract 3: Worker process isolation

**Invariant:** With `WORKER_RUNTIME_MODE` absent, the resolved worker runtime mode is
`DEFAULT_RUNTIME_MODE = MODE_PROCESS`, and process mode is answered by a real OS child process, not by
the calling interpreter.

**Enforcement site:** `tools/workspace/worker_runtime.py::DEFAULT_RUNTIME_MODE`
(`DEFAULT_RUNTIME_MODE = MODE_PROCESS`, resolver at
`tools/workspace/worker_runtime.py::resolve_runtime_mode`) and the substrate in
`tools/workspace/worker_runtime_process.py::ProcessWorkerRuntime.start`:

```python
        process = context.Process(
            target=worker_runtime_main,
            args=(child_sock, self._spec),
            kwargs={"worker_factory": self._worker_factory},
            name=(
                f"worker-runtime-{self._spec['worker']}-{self._spec['instance']}"
            ),
            daemon=False,
        )
        process.start()
```

**Mutation-proof test:** `tests/test_worker_is_a_real_process.py` — `109 assert reply_pid != parent_pid`
and `115 assert child_process_exists` for the honest handle, mirrored by `123 assert reply_pid ==
parent_pid` / `128 assert not child_process_exists` so the branch cannot pick the vacuous side;
`258 assert not _owns_a_real_child_process(handle)` and `269 assert "process" in str(excinfo.value)`
reject a handle that declares `process` but answers in-process; `169 assert result.get("spawned") is
True` dies if the production spawn path stops building a handle; `157` asserts the env flag is really
absent, so the default is the thing under test; and `343 assert DEFAULT_RUNTIME_MODE == "process"` /
`349 assert resolve_runtime_mode({}) == "process"` spell the default out as a literal, so a one-token
flip of the constant is a red test rather than a green one.

**Mutation gate:** the claim is not left to a human reading `assert` lines. The mutation is declared in
`scripts/mutation_specs.py`, data rather than a test, and run by `scripts/mutation_gate.py`; the registry
declares three mutations, one of them for this contract:
`contract-3-default-mode` — the exact substring `DEFAULT_RUNTIME_MODE = MODE_PROCESS` rewritten to
`DEFAULT_RUNTIME_MODE = MODE_THREAD` in `tools/workspace/worker_runtime.py` — with
tests/test_worker_is_a_real_process.py as the file whose greenness the contract stands on:

```text
MUTATION contract-3-default-mode: KILLED
GATE_SUMMARY declared=3 ran=3 killed=3 survived=0 refused=0 restore_failed=0 exit=0
```

That block is this contract's verdict line plus the whole-registry summary it was printed with; the
other two subjects in the run are Contract 8's.

The verdict flip is the evidence: before the literal-pinning test existed, the same declaration came
back SURVIVED (exit 1) with all three named tests green — Known gap 1 reproduced by the gate itself —
and KILLED afterwards (the gate also refuses an anchor that is absent or ambiguous, a node id it
cannot collect, and a red baseline, so SURVIVED and KILLED are both earned).

**Verdict:** ENFORCED — the substrate law ("the mode is a fact about where the code runs") is
mutation-proven, and the literal default is now pinned instead of compared against itself: the two
remaining self-comparisons at `297 assert handle.mode == DEFAULT_RUNTIME_MODE` and `304 assert
resolve_runtime_mode({}) == DEFAULT_RUNTIME_MODE` were true and stayed true across the flip, which is
exactly why `343` / `349` assert the value outright. Scope, stated honestly: the gate is a script
(`python3 scripts/mutation_gate.py`) that a job runs — the `Mutation gate (contracts)` job in
`.github/workflows/contract-gate.yml` runs it on every pull request against `dev`, so Contract 3 is
enforced wherever that command runs and never by `pytest` alone. Running in CI is not the same as
blocking a merge: requiredness is a property of the branch ruleset on `dev`, which the workflow file
cannot state and this document does not verify.

## Contract 5: An unreadable permission is UNKNOWN, never assurance

**Invariant:** When a permission value cannot be read, every surface renders it as unknown. A failed
read must not become a claim in either direction — not "host resources are forbidden, this workspace
can withstand untrusted content", and not a purpose preset published as the agent's effective grant. It
must not change the SHAPE of a permission table either: an empty panel and an em-dash both make no
claim, while a table resized out of synthesised unknowable rows is still a fabricated surface.

**Enforcement sites:** `web_ui/frontend/src/components/workspace/WorkspaceDetailPage.jsx:583` —
`const hostResourcesKnown = typeof summary?.allow_host_resources === 'boolean'`; both the security-posture
string and the host-execution card are gated on it, and the unknown branch carries its own
`wdp-posture-unknown` class instead of the green `-safe` or amber `-host` colour that would read as a
verdict. `web_ui/frontend/src/store/workspaceStore.js:416` — `permissions = []` in the
`fetchWorkspaceConfig` else-branch; the `else if (purpose)` fallback that published
`purpose.defaults.permissions` as `effective` (with a ceiling fabricated from a hard-coded table, the since-deleted `PERMISSION_CEILINGS`) is
deleted, and the truthful branch keeps
`ceiling: Object.prototype.hasOwnProperty.call(wc, name) ? wc[name] : undefined` so an absent ceiling
stays undefined and the panel renders its em-dash.

**Mutation-proof tests:** `web_ui/frontend/src/components/workspace/WorkspaceDetailPage.unknownPosture.test.jsx`
— three cases: `allow_host_resources` absent, `allow_host_resources: null`, and a failed summary fetch.
The first two assert `queryByText(POSTURE_SAFE)` and `queryByText(POSTURE_HOST)` are both null and that
the unknown string renders with `wdp-posture-unknown`, so neither side of the branch is vacuous: restoring
"unknown → the forbidden string" turns both red (measured by hand, 2 failed). The third case dies if a
failed fetch ever starts rendering a posture claim. `web_ui/frontend/src/store/__tests__/workspaceStore.unknownEffective.test.jsx`
— an HTTP 500 and a throwing fetch, each asserted at the store (no permission row carries a defined
`effective` or `ceiling`) and at the rendered sidebar (the empty state appears and none of the preset's own
values `write`/`banned`/`ask`/`read` appears anywhere). Restoring the preset fallback turns both red
(measured by hand, 2 failed).

**Verdict:** ENFORCED for these two surfaces, BY MANUAL MUTATION — NOT BY A GATE. No mutation
configuration exists for these suites: no Stryker config, no `mutation` script in
`web_ui/frontend/package.json`, and the tree's Python mutation gate (`scripts/mutation_gate.py`, fed by
`scripts/mutation_specs.py`) declares no JS subject, so it cannot see them. The two mutation proofs
recorded in this contract's commit message are hand measurements, not a CI check, and nothing will
re-run them.
`.github/workflows/contract-gate.yml` is pytest-only over a hand-enumerated list of thirty-four files under
`tests/`, so it cannot run these JS suites — which is also why the JS paths above are cited without the
backticked repo-relative form that `tests/test_contracts_ledger_parity.py` parses. What does run them is
`platform-matrix.yml`'s `web-ui-frontend-suite` job (vitest over `src`), which cannot detect a mutation.

**Deferred — unreadable-value lies this contract does not yet cover. Each is a named follow-up, not a
pass:**

1. `web_ui/frontend/src/components/SessionWorkspaceTab.jsx` — the capability pills are labelled as
   *merged* capabilities, so a pill cannot say which resource granted it; a merged value reads as a
   direct one.
2. `web_ui/frontend/src/data/permissionVocab.js` — `effectivePermissionLabel('ask')` prints a
   deferral ("ask") inside the column that reports an outcome, so a question is rendered as an answer.
3. `web_ui/frontend/src/components/ConfigPanel.jsx` — `if (!sessionPerms) return;` makes a save a
   silent no-op: nothing is written and nothing is said, so an unreadable permission surface produces a
   success-shaped silence.
4. `web_ui/frontend/src/store/workspaceStore.js:457` with
   `web_ui/frontend/src/components/SessionSidebar.jsx:340` — a container read that failed (`tryGet`
   returns null) becomes `[]`, and an HTTP 200 empty payload renders identically: "No containers for this
   workspace." An unreadable set and an empty set are the same pixels.

## Contract 6: A synchronous dispatch's terminal job status is the reply's status, never a default

**Invariant:** When a synchronous dispatch ends, the status the job record is closed with is the status
the reply itself claims. A reply that says its wait was interrupted must be recorded as `interrupted` —
with the record saying the work may still be running — and never as a completed job; no default may
stand in for a status the reply already carries.

**Enforcement sites:** `tools/workspace/worker_thread.py::_reply_terminal_status` — the module-level
helper that reads the reply envelope (a JSON *string*, so the vocabulary rides inside the text) and
returns `"interrupted"` when the payload says `status: "interrupted"` or `interrupted: true`, else
`None`; the synchronous dispatch call site in the same file, which closes the job with
`_reply_terminal_status(result.get("response")) or "completed"` instead of a hardcoded literal;
`tools/workspace/worker_thread.py::_close_sync_dispatch_job` — whose `work_may_still_be_running=(status
== "interrupted")` puts the WAIT-ended-not-work-ended fact on the record; and
`tools/workspace/job_registry.py::WorkerJobRegistry.terminalize`, whose keyword
`work_may_still_be_running: bool = False` writes that key (`True`) onto the record **only** when True, so
every other terminal status keeps the record's shape unchanged.

**Mutation-proof test:** `tests/test_worker_dispatch_job_registry.py` — a synchronous dispatch whose
reply is interrupted asserts the terminal record reads `interrupted` and carries
`work_may_still_be_running`, so the two halves cannot drift apart. Restoring the old hardcoded
`"completed"` literal at the dispatch call site reddens that test (the record then reads `completed` and
lacks the flag); re-applying the fix re-greens it. Measured by hand in this tree, not by the gate.

**Verdict:** ENFORCED — the helper, the call site, the close helper and the registry keyword are one
chain, and the named test asserts the end of it (the recorded status) rather than the shape of any
single link.

## Contract 7: A spawn the fence refuses leaves no registration behind

**Invariant:** When a spawn's dispatch is refused by a stale-worker fence — the one failure that proves
no body started — the registration the spawn already wrote is undone before the failure envelope is
returned, so a worker that never ran leaves no phantom instance behind: not drawn by the UI, not
counted by anything, not stoppable by anyone, and not gone until restart. Every other failure (a
timeout, a transport error, a lost runtime) deliberately keeps its registration, because it cannot
prove no child started, and a registration that cannot be disproved is less harmful than tearing one
out from under a caller whose worker may be running.

**Enforcement sites:** `tools/workspace/worker_thread.py::Worker._release_failed_spawn_registration` —
the undo, keyed by the same `(session_key, worker_name, instance_id, epoch)` the spawn wrote: it drops
the registry entry through `WorkerRegistry.unregister_worker` and the published handle through
`unregister_runtime_handle`, each leg separately guarded so cleanup on a failure path can never mask
the failure that brought it there. The epoch record is *retained*, raised to the spawn's epoch rather
than erased, so no later stale register or unregister can touch a key a newer incarnation may own; and
the `except` branch around the spawn's own dispatch inside
`tools/workspace/worker_thread.py::Worker._action_spawn` calls that helper **only** when
`isinstance(exc, StaleWorkerFence)`. That guard is half the contract, not a formality: the fence fires
before the request is delivered, which is what makes the registration provably stale — so a refusal
that cannot prove it keeps its entry, and an entry that stays stays visible and stoppable by `reset`.

**Mutation-proof test:** `tests/test_worker_spawn_failure_registry_cleanup.py` — drives the real
`Worker._action_spawn` with a fake thread class and a `dispatch_query` that raises `StaleWorkerFence`,
then asserts the call returned its error envelope *and* that the registry and the runtime-handle store
read exactly as they did before it ran. Neutering the `_release_failed_spawn_registration` call at
that site reddens the leftover-registration assertion; re-applying it re-greens it. Measured by hand in
this tree, not by the gate.

**Verdict:** ENFORCED — the guard, the helper and its two unregister legs are one chain, and the named
test asserts the registry state a refused spawn leaves behind rather than the shape of any single
link. Scope, stated honestly: it covers the writes the spawn path itself makes before it dispatches —
the registry entry and the runtime handle — for a dispatch the fence refuses; every failure that
cannot prove no body started keeps its registration on purpose, which is a decision this contract
records rather than a hole in it.

## Contract 8: A pause is not a stop — the skip envelope names the state the agent is in

**Invariant:** When the cooperative `stop_check` fires between tool calls, the envelope written for
every remaining call names the state the agent is actually in. A pause gets the resumable pause
envelope — `status: "interrupted"`, `interrupted: true`, `reason: "paused"`, `skipped: true` — and
only a real stop gets the terminal stop text. The *signal* decides, not a reason left behind by an
earlier pause: a pause is resumable, so announcing it in stop vocabulary tells the caller to give up
on work that is still there.

**Enforcement sites:** `agent/core/tool_executor.py::_paused_tool_content` — the module-level
producer of the one pause shape, taking a `message` so both sites that need it can say which skip
this was; `agent/core/tool_executor.py::_stopped_tool_content` — the terminal stop shape,
byte-identical to the literal it replaced, so the stop phrase has one producer; the early exit in
`ToolExecutor.execute_tool_calls`, which reads
`stop_signal = stop_check() if callable(stop_check) else None` and then branches on *which* signal it
is — `if stop_signal == 'PAUSED':` → `_paused_tool_content("Not run: the session was paused before
this tool could run.")`, `else:` → `_stopped_tool_content()` — writing one result per pending call
id, because a provider rejects an assistant `tool_calls` message whose ids are not all answered:
skipped calls are padded, never dropped. The pre-existing interrupted-entry site further down the
same loop now calls `_paused_tool_content()` too, and so returns that one envelope byte for byte. The
supplier is `agent/controller/__init__.py:715-724`: `should_stop` answers the truthy string `'PAUSED'`
for a pause and `True` for a stop, and the string is load-bearing where the controller parks the run
(`agent/controller/__init__.py:828` compares it by value). Both answers are truthy, so truthiness is
not the invariant — the value is.

**Mutation-proof test:** `tests/test_tool_executor.py` — `TestPauseIsNotAnnouncedAsAStop` pins all
three directions. `test_a_paused_signal_is_reported_as_paused` hands the executor `'PAUSED'` and
asserts the pause envelope, with the stop phrase absent;
`test_a_real_stop_is_not_softened_by_a_stale_pause_reason` hands it `True` while `restriction_reason`
still reads `'pause'`, and asserts both results are the stop text byte for byte
(most-restrictive-wins: the signal outranks a stale reason);
`test_a_real_stop_still_reads_worker_stopped_before_tool_execution` pins the stop phrase itself, which
now has a consumer. Both directions are declared mutations in `scripts/mutation_specs.py` —
`contract-8-pause-announced-as-stop` and `contract-8-stop-softened-by-a-stale-pause-reason` — and
`scripts/mutation_gate.py` reports each KILLED: collapse the branch to the stop shape and the pause
test dies, let a stale `'pause'` reason outrank the signal and the stop test dies. Those verdicts are
the gate's own measurement, not a hand one; whether the gate's job blocks a merge is a property of
the ruleset on `dev`, not of this file.

**Verdict:** ENFORCED — the supplier, the branch and the two content producers are one chain, and the
named tests assert the envelope a paused and a stopped agent are handed rather than the shape of any
single link. Scope, stated honestly: it covers the between-calls skip path in
`ToolExecutor.execute_tool_calls`. The turn-start checkpoint in `agent/core/agent.py:1712` still
upgrades the same truthy signal — `'PAUSED'` included — into a terminal `{'type': 'stopped'}` event
and a `log_agent_end('stopped', ...)` record, so a paused agent's *event stream* still reads as
stopped at that surface; this contract does not claim otherwise.

## Contract 9: A credential value reaches a child process only through a grant-checked, name-audited resolution

**Invariant:** Four things hold together, and each one fails closed.

1. *No resolution without a grant, and none before the call.* The host port spends `credential` as
   a port parameter and requires `normalize_session_grant("credential", ...).get("use", "deny") ==
   "allow"` before it resolves a `credential_ref` (`thoughtmachine/host_port.py::_preflight:1319-1339`);
   the tool-argument placeholder path requires `credential:use` through the gate and refuses when
   the gate cannot answer (`agent/core/tool_executor.py:1068-1093`). `credential` is deliberately
   not a row of the port's `AUTHORIZED_VALUES`: it is spent through a parameter, never named by a
   caller. Resolution and injection happen at call time only, inside the host port
   (`thoughtmachine/host_port.py::_credential_env:1042-1116`), which takes ONE credential NAME or
   the SEQUENCE of NAMES a definition declares and resolves them all or nothing; an absent,
   unreadable or unresolvable vault entry refuses the call rather than reaching the child
   (`thoughtmachine/host_port.py:1092-1101`, `agent/credentials/injector.py:99`).
   The agent's own `{{credential:<name>}}` api_key placeholder is gated by the SAME fail-closed
   `credential:use` check: `Agent._resolve_credential_placeholder` calls the gate with
   `required=['credential:use']` before the vault is read and refuses when the gate answers no
   (`agent/core/agent.py:1202-1290`), and a gate that cannot be imported, or whose effective
   permissions never resolve, is a denial rather than an allow
   (`agent/core/agent.py::_resolve_credential_placeholder:1278-1390`).
2. *No value in argv, the audit trail, a log or an exception.* The port writes key NAMES only —
   `credential_names` (declared order), `credential_key_names` (sorted), `stripped_env_keys` —
   into its PRE row (`thoughtmachine/host_port.py:1425-1428`), and promises in its own docstring that env values are
   never written to the audit trail, a log or an exception message, key names only
   (`thoughtmachine/host_port.py:1513-1514`). The tool path emits one `CREDENTIAL_USE` per name
   with payload `{credential_name, tool_name, session_id}` (`agent/core/tool_executor.py:1117-1138`).
   Resolving the agent `api_key` placeholder emits one `CREDENTIAL_USE` event per resolved name,
   with the credential NAME in the payload and the value never on the bus
   (`agent/core/agent.py:1304-1323`).
   git's credential reaches git only through the environment, argv credential-free
   (`tools/git_write_tool.py:2047-2054`), through exactly one carrier key
   (`thoughtmachine/git_auth_env.py:50`) whose token lives in exactly one value
   (`thoughtmachine/git_auth_env.py:75-146`, `tools/git_write_tool.py:2088-2094`).
3. *No ambient credential-shaped env.* A caller env key matching `CREDENTIAL_SHAPED` is refused by
   name unless `credential_inject=True` (`thoughtmachine/host_port.py:1281-1292`); otherwise every
   inherited matching key is deleted from the child's environment copy and recorded by name
   (`thoughtmachine/host_port.py:1382-1386`); under `credential_inject=True` every value must be an
   exact `str`, so a `Secret` cannot stringify to `***`
   (`thoughtmachine/host_port.py:1299-1308`). The sandboxed door is hermetic by default
   (`security/sandboxed_execution.py:37-46`, `security/sandboxed_execution.py::_build_env:301-349`).
   `_build_env` applies the same rule 7 to its own child environment: every inherited key matching
   `CREDENTIAL_SHAPED` is deleted from the base env, and a caller-supplied `extra_env` key matching
   it is REFUSED (`ValueError`) except the one audited askpass carrier `ASKPASS_SECRET_ENV`, using
   the imported pattern and carrier rather than copies
   (`security/sandboxed_execution.py::_build_env:301-349`, `security/sandboxed_execution.py:30-31`).
   The credential NAME is shape-checked too: `CredentialInjector._validate_key` refuses any key that
   does not fullmatch the ONE audited `thoughtmachine.validation.CREDENTIAL_NAME_RE`, naming the
   allowed shape and the offending name
   (`agent/credentials/injector.py::_validate_key:165-203`, `agent/credentials/injector.py:193-203`,
   `thoughtmachine/validation.py:63-67`).
4. *A reference is a pointer, not a value and not a grant.* The reference body must be exactly one
   `{name: non-empty str}`, so a body carrying a `value` field is a 422
   (`web_ui/backend/workspace_routes.py::_reference_body_value:4111-4149`); the value is never
   accepted, stored or returned (`thoughtmachine/workspace_references.py:9-16`); a dangling
   reference is listed as dangling and is never usable
   (`thoughtmachine/workspace_references.py:33-43`). File tools cannot read the credential
   directory (`thoughtmachine/security.py:74-81`), and the one writer of a vault credential goes
   through an audited route (`web_ui/backend/global_routes.py:359-361`,
   `web_ui/backend/global_routes.py:379-405`).

**Enforcement site:** `thoughtmachine/host_port.py::_credential_names:964-1039`,
`thoughtmachine/host_port.py::_credential_env:1042-1116`,
`thoughtmachine/host_port.py::_preflight:1319-1339`, `thoughtmachine/host_port.py:1281-1308`,
`thoughtmachine/host_port.py:1382-1428`, `agent/core/tool_executor.py:1068-1093`,
`agent/core/tool_executor.py:1117-1138`,
`agent/core/agent.py::_resolve_credential_placeholder:1278-1390`, `agent/credentials/injector.py:73-99`,
`agent/credentials/injector.py::_validate_key`, `thoughtmachine/validation.py:63-67`,
`security/sandboxed_execution.py:37-46`, `thoughtmachine/git_auth_env.py:50`,
`tools/git_write_tool.py:2047-2054`, `web_ui/backend/workspace_routes.py:4111-4149`,
`thoughtmachine/workspace_references.py:9-16`, `thoughtmachine/security.py:74-81`,
`web_ui/backend/global_routes.py:379-405`.

**Mutation-proof test:** `tests/test_credential_grain_seam.py` — a banned `credential` grain refuses
the placeholder outright: no `success` key, the result is `unresolved`, the injector is never
constructed, no injection happens and no `CREDENTIAL_USE` event is written
(`tests/test_credential_grain_seam.py:300-304`); `tests/test_host_solver_credentials.py` — a caller
cannot hand a credential-shaped variable to the solver (the tool has no `env` field, and a direct
port call with one is refused under `credential_inject=False` with no PRE row and no child), and
an inherited credential-shaped variable is stripped from the child's copy with only its NAME in the
PRE row's `stripped_env_keys` and its value nowhere in the audit file
(`tests/test_host_solver_credentials.py:1-13`).
`tests/test_credential_contract_holes.py` pins all three closed holes
(`tests/test_credential_contract_holes.py:107-171` HOLE 1, the agent `api_key` placeholder: a granted
resolve emits exactly one `CREDENTIAL_USE` event whose payload never carries the value, and a denied,
unimportable or unresolved gate refuses naming `credential:use` with the injector never constructed;
`tests/test_credential_contract_holes.py:174-269` HOLE 2, the sandboxed `_build_env`: an inherited
credential-shaped key is dropped, a credential-shaped `extra_env` key is refused naming rule 7 with
the value never echoed, and the audited askpass carrier stays allowed;
`tests/test_credential_contract_holes.py:272-369` HOLE 3, the credential-name shape: the injector
holds the imported regex object itself, a conforming name passes, and a non-conforming name is
refused naming the shape through `resolve` and `inject` as well as `_validate_key`).

**Verdict:** **ENFORCED** for the narrowed claim — no credential value reaches a child's argv, the
audit trail, a log or an exception except through a grant-checked, name-audited resolution. The grant
check, the names-only audit and the credential-shaped strip are enforced on the host port, on the
tool placeholder path and on the agent's own `api_key` placeholder; the sandboxed door scans its own
child environment; the vault reader shape-checks the name; and the git askpass carrier is single and
env-only. The three holes measured against the earlier row are CLOSED by #852 (`b7aafd0d`), each now
with a test that detects its return: the agent `api_key` placeholder resolved with neither a
`credential:use` check nor a `CREDENTIAL_USE` event and is now gated and audited
(`agent/core/agent.py::_resolve_credential_placeholder:1278-1390`,
`tests/test_credential_contract_holes.py:107-171`); the sandboxed door applied no credential-shaped
scan and now drops inherited matching keys and refuses a matching `extra_env` key
(`security/sandboxed_execution.py::_build_env:301-349`,
`tests/test_credential_contract_holes.py:174-269`); and the vault reader applied no
`CREDENTIAL_NAME_RE` and now refuses a non-conforming name
(`agent/credentials/injector.py::_validate_key:165-203`,
`tests/test_credential_contract_holes.py:272-369`). The residuals are kept, not hidden: the grant is
also coarse — `credential` has exactly one entry, `use`
(`security/resource_catalog.py:209`, `security/resource_catalog.py:202-212`), so `credential:use`
authorises any vault-resolvable name; per-name policy is [PLAN], not built. `needs.credentials` is
shape-checked at import by REGEX only — the loader takes no vault name list, reads no vault entry
and resolves no value, so a declared name the vault does not hold is admitted there and refused at
call time by the port (`thoughtmachine/resource_definitions/loader.py:391-396`,
`thoughtmachine/host_port.py:1092-1101`). It spends no grant in production today: the one
declaration in the tree is the shipped solver's empty list
(`tools/host_solver_tool.py::_declared_needs_credentials:199-216`).
Scope, stated honestly: this contract does not claim a credential value never reaches the model's
context — a value the model is handed is outside what these sites can see — and it assumes the
host-trusted process is honest, because a child may read its own environment and exfiltrate what it
was given; the OS user owning the vault is the trust anchor. A container placement has no
credential injection path at all, and the git askpass carrier is a named, audited carrier
(`thoughtmachine/git_auth_env.py:50`), not a proof that no other carrier can appear.

## Contract 10: A user-declared resource can only name authority the vocabulary already has

**Invariant:** Four things hold together, and each one fails closed.

1. *A definition in the vault is not authority until the operator imports it.* The one ladder that
   exists is global definition → workspace import → pinned revision: a resource is declared once in
   the global layer, and a workspace reaches it only by a bare, revision-pinned import held in the
   workspace config key `resources` (`tools/resource_registry.py::resolve_resource:137-193`,
   `tools/resource_registry.py:48`); every refusal names the layer that refused
   (`tools/resource_registry.py:40-42`). An operator-only import is the sole path from a
   user-authored definition to authority, so nothing a session writes into the vault is authority
   on its own.
2. *A user resource cannot widen the entry vocabulary or the workspace ceiling.* The vocabulary is
   the closed `ENTRY_VOCAB` from which the ceiling is derived
   (`security/resource_catalog.py::ENTRY_VOCAB:155`), the loader's placements and workspace
   switches are closed constants (`thoughtmachine/resource_definitions/loader.py::PLACEMENTS`,
   `thoughtmachine/resource_definitions/loader.py::WORKSPACE_SWITCHES`), and the grant is read
   through the one reader (`security/resource_catalog.py::normalize_session_grant:523`). A user
   resource spends an EXISTING grain — `ee_solver:use` — so it is an instance, never a new grain.
3. *No shadowing of a builtin name.* A workspace-scope definition may not redeclare a name the
   global layer already declares; the load refuses it naming the layer rather than letting a
   workspace-authored file stand in for a shipped definition.
4. *A definition edited after the import is refused, not honoured.* The definition is pinned by a
   16-hex content revision (`tools/resource_registry.py::definition_revision:51-63`); a mismatch
   refuses naming the revision layer and the definition is never re-resolved silently.

**Enforcement site:** `thoughtmachine/resource_definitions/loader.py::load_definitions:125-162` and
`thoughtmachine/resource_definitions/loader.py::_validate:183-267` (schema, closed
`PLACEMENTS`/`WORKSPACE_SWITCHES`, `needs.credentials` shape-checked by regex only — no vault is read at import);
`tools/resource_registry.py::resolve_resource:137-193` (the ladder and its three named refusal
layers), `tools/resource_registry.py::definition_revision:51-63` (the pin),
`tools/resource_registry.py::global_definition:66-75` (the global layer);
`tools/host_solver_tool.py::SolverDefinition.build_argv:139-175` (declared argv only) and
`tools/host_solver_tool.py::HostSolverTool.execute:588-781` (grant, switch, placement order, and
the declared `needs.credentials` passed to the port as its `credential_ref`),
with `tools/host_resource_policy.py::workspace_allows_host_resources:61-74` and
`security/resource_catalog.py::normalize_session_grant:523`; the spawn itself is the one host door
(`thoughtmachine/host_port.py`).

**Mutation-proof test:** `tests/test_resource_definitions_single_source.py` — the loader's
credential-name rules are pinned: an ill-shaped `needs.credentials` name refuses
(`tests/test_resource_definitions_single_source.py:204-208`), the loader's name regex is the
port's own (`tests/test_resource_definitions_single_source.py:211-215`), a matching name is
admitted whether or not the vault holds it, since no vault data is read at import
(`tests/test_resource_definitions_single_source.py:218-227`), an unknown `needs` key refuses
(`tests/test_resource_definitions_single_source.py:235-239`) and a duplicate name refuses
(`tests/test_resource_definitions_single_source.py:242-249`). The refusals this invariant names for a
workspace-scope definition — shadowing a builtin name, a `container` placement, a foreign
`workspace_switch`, a revision mismatch — have no test because the code they would pin does not
exist.

**Verdict:** GAP — nothing in the tree can make a definition outside the shipped set into
authority. There is no generic invocation tool: the host executors are `host_solver` and
`host_bash` (`tools/host_solver_tool.py::SOLVER_DEFINITIONS:234-236`, `tools/host_bash_tool.py`),
so a user resource would have to be a declared solver; the global layer the ladder resolves is the
Python constant `SOLVER_DEFINITIONS`, never a definition file
(`tools/resource_registry.py::global_definition:66-75`), so no vault-authored definition can
resolve at all; and the loader's one optional rule input is unused, the single call passing
neither a directory nor `tool_declarations`
(`security/resource_catalog.py:135`, `thoughtmachine/resource_definitions/loader.py:125-162`), so
the definition directory is the package directory
(`thoughtmachine/resource_definitions/loader.py::DEFINITIONS_DIR`) and `needs.credentials` spends
no grant in production: the one declaration in the tree is the shipped solver's empty list
(`tools/host_solver_tool.py::_declared_needs_credentials:199-216`). Two hand-authored catalogues coexist — the definitions shipped under
`thoughtmachine/resource_definitions/` and `agent/config/resource_catalog.json` — and are not
derived from one another; placement and needs are derived at request time
(`web_ui/backend/server.py::_solver_declared_credentials:5104-5121`), so a user resource has no UI
row without a per-workspace read. Approved slice-1 defaults, NOT built: a workspace-scope
definition directory in the vault, operator-only import, `runs.tool` limited to `HostSolverTool`,
and host placement only. Scope, stated honestly: this row claims nothing today. The two refusals it
names that do exist — declared argv and the pinned revision — belong to the solver path and would be
inherited by a user resource, not newly proved, and the loader's schema closure is the loader's own
shape check, not a workspace-scope shadowing refusal.

## Contract 11: Host execution has seven doors in three kinds — and the inventory says so

**Invariant:** Every module in the scanned trees that reaches a host process is either an inventoried
door or an exception justified in the census — and that inventory is stated in two places that must
agree in BOTH directions: the normative `INVENTORY | <kind> | <module> | <reason>` block in the
`thoughtmachine/host_port.py` docstring (`thoughtmachine/host_port.py:16-22`) and the `DOORS` table in
`tests/test_host_execution_door_inventory.py`. The docstring may not re-state the refuted single-door
claim (`the single host-execution port`, `the ONLY module in`, `exactly ONE door`), and the sentence
that summarises the table must count the table: seven doors, three kinds.

**Enforcement sites:** the docstring inventory block at `thoughtmachine/host_port.py:16-22`, whose
form is documented at `thoughtmachine/host_port.py:11-14` and whose summary sentence sits at
`thoughtmachine/host_port.py:3-4`; the authoritative table is `DOORS` in
`tests/test_host_execution_door_inventory.py` (seven entries; `KINDS` = gated chokepoint, fixed argv
internal, ungated at spawn), and the census it may not contradict is
`tests/test_host_port_kill_switch.py` — its `SCAN_ROOTS`, `SANCTIONED_MODULES` and `ALLOWED_OFFENDERS`
are read by AST rather than restated, so the same fact is not accounted for a third time.

**Mutation-proof test:** `tests/test_host_execution_door_inventory.py` — `TestPredicate` pins the
scanner (each predicate shape found, prose, comments and strings not counted as calls, a `shell=True`
handed to a non-subprocess call still a hit, unparseable source raising, and a non-vacuity floor of
eight spawn sites); `TestAttribution` pins attribution per file, so a brand-new module calling
`os.system` and a second spawn inside an already-listed module are both visible rather than absorbed;
`TestData` pins the table itself — kinds from the vocabulary, non-stub justifications, no duplicates,
every door existing on disk, every door still spawning, every door known to the census;
`TestDocstringParity` pins docstring ↔ data module for module and kind for kind in both directions,
and bites on the defect it was written for (the pre-fix sentence claiming three doors over an
eight-door inventory yields exactly one claim of `3`, and `3 != len(DOORS)` is asserted, not assumed)
— and `TestKnownGapsAreNamed` pins the surfaces named as outside the inventory and that the three
caller modules (`tools/host_bash_tool.py`, `tools/workspace/worktree_defaults.py`,
`tools/mcp_client.py`) are not inventoried as doors. No mutation spec is declared for this contract in
`scripts/mutation_specs.py`; the drift it guards is hand-reversible in both directions, and
`tests/test_contracts_ledger_parity.py` fails if this file is cited here and left out of the gate.

**Verdict:** ENFORCED — the inventory covers the scanned trees completely and its two copies cannot
drift silently in either direction. Scope, stated honestly: this contract is about the inventory, not
about what any door enforces. The named test never executes `host_run()` and never asserts the
per-call kill switch, the effective-grant check, the credential-shaped env strip, the cwd containment,
the argv typing or the fail-closed audit — those live in `tests/test_host_port_kill_switch.py` and
`tests/test_tool_import_declaration_match.py` — and it derives no kind label from code, so
`gated chokepoint` is a data string whose accuracy is a reading claim, as is the docstring's note
that the sandboxed-execution door does NOT call `host_run()`. The invariant in
`.thoughtmachine/knowledge/project/architecture_invariants.md` §2 still reads GAP for the chokepoint
itself, and this contract does not close it.

## Contract 12: A bounded-sync tool call resolves within a bounded deadline — and a denied container call touches no Docker client

**Invariant:** A bounded-sync tool call resolves within a bounded deadline to a result, a timeout
refusal naming the blocker, or a job handle — and makes no Docker client call when the container
permission or ceiling does not allow it. Five mechanisms hold it up.

1. *Every registered tool belongs to exactly one signal class, and there is NO default.* The
   vocabulary is closed — `bounded_sync`, `cooperative_long`, `async_job`
   (`agent/core/tool_signal_classes.py::SIGNAL_CLASSES`) — and the classification itself lives in one
   map keyed on the registered class name
   (`agent/core/tool_signal_classes.py::SIGNAL_CLASS_TABLE`, built from three frozensets by one
   builder that raises when a name is declared twice rather than picking a winner). A class that
   declares neither a `signal_class` ClassVar nor a table row is UNCLASSIFIED: `signal_class_for`
   raises `UnclassifiedToolError` (`agent/core/tool_signal_classes.py::signal_class_for`,
   `agent/core/tool_signal_classes.py::UnclassifiedToolError`) and `unclassified_tool_names` reports
   it (`agent/core/tool_signal_classes.py::unclassified_tool_names`). A declared `signal_class`
   outside the vocabulary is left alone where it belongs to another guard, and such a class is still
   a hard error if the table does not classify it — nothing is inferred, so a new tool cannot
   silently inherit "the executor will wait forever for me".
2. *A `bounded_sync` call is bounded by a wall-clock deadline, and the timeout refusal names the
   blocker.* The ceiling is read on every call
   (`agent/core/tool_signal_classes.py::bounded_sync_deadline_seconds`), defaulting to
   `DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS` = 120.0s
   (`agent/core/tool_signal_classes.py::DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS`) with the operator
   override `DEADLINE_ENV_VAR` = `TM_BOUNDED_SYNC_DEADLINE_SECONDS`
   (`agent/core/tool_signal_classes.py::DEADLINE_ENV_VAR`); an unreadable, empty or non-positive
   value falls back to the default, so the bound never degrades into "wait zero" or "wait forever".
   On expiry `ToolDeadlineExceeded` is raised with the tool name, the deadline, and the sentence that
   container or resource state may still be pending
   (`agent/core/tool_signal_classes.py::ToolDeadlineExceeded`), and the executor returns that
   exception's own `failure_reason` (`tool_timeout`)
   (`agent/core/tool_executor.py:1366-1381`). `cooperative_long` and `async_job` tools run INLINE and
   are never abandoned.
3. *A container-category call the effective grant denies is refused FAST, from the grant, with the
   container manager's own wording, touching no container client.* `container_denial_refusal` makes
   no docker call at all: it refuses only when the tool requires a container category and
   `effective['container'] is False` (`agent/core/tool_signal_classes.py::container_denial_refusal`,
   `agent/core/tool_signal_classes.py::requires_container_category`). Its detail text is the
   manager's own constant, imported rather than copied
   (`infra/resource_container_manager.py::CONTAINER_POLICY_DENIED_DETAIL`), resolved through the
   manager's own `_container_policy_denied`
   (`infra/resource_container_manager.py::ResourceContainerManager._container_policy_denied`), with
   `FALLBACK_CONTAINER_DENIED_DETAIL` as the drift-guard copy used only when the import fails
   (`agent/core/tool_signal_classes.py::FALLBACK_CONTAINER_DENIED_DETAIL`). The call site is the ONE
   gate path for a call, checked after the grant is resolved and before the category gate and any
   client is touched (`agent/core/tool_executor.py::ToolExecutor._gate_verdict_for_call`,
   `agent/core/tool_executor.py:844`).
4. *Every `success:False` result carries a `failure_reason`.* Each error return in the executor
   carries one: the `ToolDeadlineExceeded` handler returns `e.failure_reason`, the
   `UnclassifiedToolError` handler returns `e.failure_reason`, and invalid arguments, gate refusals,
   credential refusals and generic errors name literals
   (`agent/core/tool_executor.py::ToolExecutor._execute_single_tool`).
5. *Resource provisioning is itself bounded.* `ensure_resource` dispatches the unbounded state
   machine on a daemon worker thread and joins for at most its ceiling, defaulting to 300.0s
   (`TM_RESOURCE_PROVISIONING_TIMEOUT_SECONDS`); on expiry the caller gets the fail-closed
   `mode='unavailable'` result with `failure_reason='provisioning_timeout'`
   (`infra/resource_container_manager.py::ResourceContainerManager.ensure_resource`,
   `infra/resource_container_manager.py::ResourceContainerManager._resource_provisioning_timeout_seconds`,
   `infra/resource_container_manager.py::ResourceContainerManager._ensure_resource_unbounded`).

**Enforcement sites:** `agent/core/tool_signal_classes.py::SIGNAL_CLASSES`,
`agent/core/tool_signal_classes.py::SIGNAL_CLASS_TABLE`,
`agent/core/tool_signal_classes.py::DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS`,
`agent/core/tool_signal_classes.py::DEADLINE_ENV_VAR`,
`agent/core/tool_signal_classes.py::bounded_sync_deadline_seconds`,
`agent/core/tool_signal_classes.py::signal_class_for`,
`agent/core/tool_signal_classes.py::unclassified_tool_names`,
`agent/core/tool_signal_classes.py::ToolDeadlineExceeded`,
`agent/core/tool_signal_classes.py::UnclassifiedToolError`,
`agent/core/tool_signal_classes.py::container_denial_refusal`,
`agent/core/tool_signal_classes.py::requires_container_category`,
`agent/core/tool_signal_classes.py::FALLBACK_CONTAINER_DENIED_DETAIL`;
`agent/core/tool_executor.py::ToolExecutor._run_under_signal_class:1397-1453` (the daemon thread and
its join), `agent/core/tool_executor.py::ToolExecutor._gate_verdict_for_call` with the
`container_denial_refusal` call site at `agent/core/tool_executor.py:844`,
`agent/core/tool_executor.py:1333` (the one call through `_run_under_signal_class`),
`agent/core/tool_executor.py:1366-1381` (the `ToolDeadlineExceeded` and `UnclassifiedToolError`
handlers) and `agent/core/tool_executor.py::ToolExecutor._execute_single_tool` for the
`failure_reason` on every `success:False` return;
`infra/resource_container_manager.py::ResourceContainerManager.ensure_resource`,
`infra/resource_container_manager.py::ResourceContainerManager._resource_provisioning_timeout_seconds`,
`infra/resource_container_manager.py::ResourceContainerManager._ensure_resource_unbounded`,
`infra/resource_container_manager.py::CONTAINER_POLICY_DENIED_DETAIL`,
`infra/resource_container_manager.py::ResourceContainerManager._container_policy_denied`.

**Mutation-proof test:** `tests/test_bounded_sync_contract.py` — six tests, one per mechanism, each
one failing when its mechanism is removed.
`test_container_denied_refusal_is_fast_and_uses_the_real_wording`
(`tests/test_bounded_sync_contract.py:50`) tripwires `docker.from_env`, `docker.DockerClient`,
`subprocess.Popen` and `subprocess.run`, then calls `container_denial_refusal` with
`effective={'container': False}` and asserts the refusal carries the container manager's wording and
that no tripwire fired. `test_bounded_sync_tool_call_is_bounded_and_names_the_timeout`
(`tests/test_bounded_sync_contract.py:96`) sets `TM_BOUNDED_SYNC_DEADLINE_SECONDS=0.1`, drives a
30-second tool through the real `_run_under_signal_class`, and asserts the call returns in under 5s
with `failure_reason == 'tool_timeout'` naming the tool.
`test_every_registered_tool_declares_a_signal_class`
(`tests/test_bounded_sync_contract.py:128`) checks the LIVE registry — with a non-vacuity floor of
40 classes and four named tools required present — and then the classifications the contract exists
for (the Docker-daemon tools and the git/file tools BOUNDED, the cooperative tools COOPERATIVE_LONG,
the job starters ASYNC_JOB). `test_parity_check_rejects_an_unclassified_tool`
(`tests/test_bounded_sync_contract.py:174`) is the guard of the guard: a class declaring nothing must
raise `UnclassifiedToolError` and must be listed by `unclassified_tool_names`.
`test_every_error_return_carries_a_failure_reason`
(`tests/test_bounded_sync_contract.py:236`) walks `agent/core/tool_executor.py`'s AST and fails any
`success: False` return whose `failure_reason` is missing, empty, or not carried by a known
exception class, with a non-vacuity assertion that at least one error return was found.
`test_ensure_resource_is_bounded` (`tests/test_bounded_sync_contract.py:287`) swaps in a 30-second
`_ensure_resource_unbounded` and asserts `ensure_resource` returns `mode='unavailable'` with
`failure_reason='provisioning_timeout'` in under 5s. `tests/test_contracts_ledger_parity.py` keeps
this row honest in the same pull request: it enforces *cited ⊆ run* against the gate's
hand-enumerated list (`test_every_cited_test_file_exists`,
`test_every_cited_test_runs_in_the_contract_gate`), so citing `tests/test_bounded_sync_contract.py`
here requires the list to run it in the same diff.

**Verdict:** **ENFORCED** — a bounded-sync tool call resolves within a bounded deadline to a result, a
timeout refusal naming the blocker, or a job handle, and makes no Docker client call when the
container permission or ceiling does not allow it; the mechanisms above are enforced on Linux and in
the container, and the six tests named above fail when they are removed. The part that was
**PARTIAL** was the git error path, and it is closed: `tools/git_info_tool.py::GitReadTool._run_git_raw`
has no host fallback any more. When the git resource is unavailable or degraded, the call is
REFUSED — naming the container layer and its `failure_reason` — with the message
`GitReadTool: containerized git execution unavailable: <detail> (failure_reason: <reason>)`,
defaulting the reason to `container_unavailable` when the manager gave none, and the workspace
ceiling `allow_host_resources` is never consulted on that path. What survives is a config-selected
host mode, not an error fallback: the host backend runs where the resource catalog's `git` entry
selects it (`tools/git_info_tool.py::GitReadTool._use_container_mode`), fail-closed on the
workspace host-resource kill switch (`tools/git_info_tool.py::GitReadTool._host_execution_denied_reason`),
and every result carries the per-call trailer `execution_mode: <containerized|host|unavailable>`
with `failure_reason: <reason|none>` (`tools/git_info_tool.py::GitReadTool._with_mode`), so the
routed mode and the reason are receipts rather than claims. The image-readiness cache is dropped
after a Docker-layer failure — the reasons in
`infra/resource_container_manager.py::_DOCKER_LAYER_FAILURE_REASONS` (`build_failed`,
`container_create_failed`, `fallback_used`, `provisioning_error`) — through
`infra/resource_container_manager.py::_invalidate_resource_image_cache`, so a pruned or replaced
image cannot be trusted from a stale `True`; policy denials, unknown resources and
`provisioning_timeout` keep the cache, because they say nothing about the image.
`tests/test_git_host_fallback.py` pins the refusal and the no-fallback rule behind a
Docker/subprocess tripwire (no container client and no host process is touched), and
`tests/docker/test_resource_ensure.py` pins the cache invalidation and each reason that must NOT
invalidate it; both are hermetic — no Docker daemon, no host process, no network — and both run
in the contract gate. Windows is operator-reported, not re-run here: at this commit, on the Windows
host, a paused Docker daemon produced the refusal naming the blocker and a commit against a running
Docker succeeded with `failure_reason: none`; the note recording that smoke is a gitignored vault
working doc, .thoughtmachine/working_docs/windows-bounded-sync-smoke-2026-12-29.md, which is in no
clone. The residuals are kept, not hidden: the deadline is a WAITER-side bound on a
daemon thread — Python cannot kill a thread, so an expired call is ABANDONED, not interrupted, and a
child process it started may still be running (or be a zombie) while the caller has already been
returned `failure_reason='tool_timeout'`; Docker daemon state may still be pending for the same
reason, which the exemption text states in its own words; and `ensure_resource` has the same shape,
so a provisioning attempt that timed out may still complete in the daemon. Scope, stated honestly:
this row claims the bound and the fast denial, not that the abandoned work was cancelled. Three of
these mechanisms are also reachable only through the registry the parity test reads, so a tool
registered dynamically after import is bounded only by the class the table names. No mutation spec
is declared for this contract in `scripts/mutation_specs.py`: a wall-clock deadline is the one guard
a code mutation would make flaky rather than red, and the gate list in
`.github/workflows/contract-gate.yml` carries this contract's test file from this same change.

## Known gaps

1. **Contract 3 — the literal default is unproven (CLOSED).** No test in the tree asserted
   `DEFAULT_RUNTIME_MODE == "process"`; every reference compared against the constant — in the cited
   file at `297`/`304`, and in tests/test_worker_runtime_protocol.py at `840-842`, `864`, `1007-1008`
   and tests/test_worker_runtime_seam.py at `242` — so flipping the constant to `MODE_THREAD` was a
   one-token change the entire named set would still pass. The literal is now asserted outright at
   `tests/test_worker_is_a_real_process.py:343` and `:349`, and the flip is a declared mutation
   (`contract-3-default-mode`) that `scripts/mutation_gate.py` reports KILLED. The other files named
   here are still comparisons against the constant and still would not notice the flip; what stops
   them from mattering is that one literal, which is the file the mutation declaration names. What
   remains open is requiredness, not presence — the `mutation-gate` job in
   `.github/workflows/contract-gate.yml` runs on every pull request against `dev`, so the mutation is
   re-executed, but whether a KILLED verdict blocks a merge is a property of the GitHub ruleset on `dev`
   and not of the workflow, which cannot inspect its own requiredness. Contract 3 is cited
   as ENFORCED for exactly this reason.
2. **Contract 2 — two of the three deciders are unproven by anything named here (GAP).**
   `tests/trust/test_gate_contract.py` imports only `check_required_categories` (its line 25); neither
   `check_atomic_operation` (`security/security_gate.py::check_atomic_operation`) nor
   `check_requires_resource` (`security/security_gate.py::check_requires_resource`) is imported or
   called by `tests/test_security_gate_disk.py`
   or `tests/trust/test_gate_contract.py`. Their `ASK`-is-denied, unknown-resource and
   malformed-`operation_required` branches have no detecting test in this ledger.
3. **Contract 2 — `_denial_layer_label` is untested (GAP, cosmetic).** Correctly not cited as
   enforcement; it has no test at all, so a regression there is a wrong *message*, never a wrong
   decision.
4. **Contract 2 — the ceiling-value fail-OPEN asymmetry (CLOSED).**
   An unknown workspace-ceiling *value* used to be fail-open in `apply_workspace_ceiling`; it is now
   fail-CLOSED (binary-ceiling guard `security/security_gate.py::apply_workspace_ceiling:335-341`, rank
   guard `:496-505`, deny value
   `security/security_gate.py::_ceiling_fail_closed_value`) and pinned by `tests/test_ceiling_value_fail_closed.py`
   and `tests/test_permission_hierarchy.py`, both cited above and both run by the gate. Only the
   unknown-*resource* side stays fail-open, and that is a deliberate forward-compatibility choice,
   not a lingering asymmetry.
5. **Contract 1 — coverage is split across two files, and the cited name from the brief is absent.**
   Schema advertising is asserted in `tests/test_worker_security.py`, `model_dump` exclusion in
   `tests/tools/test_tool_schemas.py`. A future refactor that moves the field to a new base class could
   drop one half without the other noticing.
6. **Contract 2 — the `ci` ceiling was a silent no-op (CLOSED).** `ci` was a recognised ceiling
   resource with no entry in `_WORKSPACE_RESOURCE_MAP`, so a configured `ci` ceiling applied nothing
   and logged nothing. The mapping now exists (`security/security_gate.py::_WORKSPACE_RESOURCE_MAP`), a
   mapping-less resource warns instead of skipping silently
   (`security/security_gate.py::apply_workspace_ceiling:363-377`), and
   `tests/test_ceiling_map_completeness.py` fails if any catalog resource loses its mapping.
7. **The design spec is not citation-checked (GAP, tracked).** Every citation in this ledger is now
   machine-checked: the gate runs `scripts/verify_doc_citations.py --doc docs/CONTRACTS.md`. The
   narrative design spec `docs/design-worker-lifecycle.md` is not yet checked, and it has 76 failing
   citations today — 1 missing file (a backticked negative mention the parser reads as a citation), 20
   out-of-bounds line numbers and 55 shorthand references that name no file in their own section. It is
   therefore a tracked known gap rather than a silent omission, and the checker already accepts
   `--doc docs/design-worker-lifecycle.md` for whoever closes it.

## How this document stays honest

Every test path in this document is written inside backticks and is parsed by
`tests/test_contracts_ledger_parity.py`, which fails if a named path does not exist on disk, and fails
if a named path is not present in the pytest invocation of `.github/workflows/contract-gate.yml`. That
is what stops this ledger from rotting into a list of files that moved or that the gate no longer runs.
Deliberately, a path mentioned as *non-existent* (see the note under Contract 1) is written without
backticks, so the parser cannot mistake a negative mention for a citation.

## What CI actually runs — and what this document does not claim

Added by the onboarding documentation pass. Every line below was read off the six workflow files under
`.github/workflows/` in the working tree — not from a CI run and not from the GitHub API, since no
`gh` call and no `git fetch` was possible in the environment where this section was written.

Eighteen jobs across six workflows. **Gating** here means one thing only: *a failure fails that
workflow's run*. That is a statement about the workflow file, not about branch protection — see the
open item below.

| Workflow file | Jobs | Gating | Advisory (`continue-on-error: true`) |
| --- | --- | --- | --- |
| `.github/workflows/contract-gate.yml` — "Contract Gate" | `contract-gate` | 1 of 1 | — |
| `.github/workflows/cross-platform-smoke.yml` — "Cross-Platform Smoke" | `linux-install`, `windows-smoke`, `macos-launcher` | 3 of 3 | — |
| `.github/workflows/first_start_ci.yml` — "First-Start CI" | `first-start` | 1 of 1 | — |
| `.github/workflows/platform-matrix.yml` — "Platform Matrix" | `ubuntu-suite`, `linux-install-smoke`, `linux-e2e-auth`, `windows-import-smoke`, `windows-thin-pytest`, `web-ui-backend-suite`, `web-ui-frontend-suite` | 7 of 7 | — |
| `.github/workflows/platform-matrix-macos.yml` — "Platform Matrix (macOS)" | `macos-suite`, `macos-install-smoke` (`macos-docker-probe` removed 2026-12-24; none is a required PR check — informational on PRs, nightly 03:30 UTC, `workflow_dispatch`, PR labelled `run-macos`) | 2 of 2 | — |
| `.github/workflows/python-version-matrix.yml` — "Python Version Matrix" | `unit-tests` (matrix over `python-version`), `installer-contract`, `windows-python-314` | 3 of 3 | — |

The advisory column is empty as of this revision: no job in any of the six files carries
`continue-on-error`. The macOS jobs (two, since the Docker probe was removed 2026-12-24) did until their job-level mask was removed; that suffix
went with the mask, so the check-run contexts are plain job names, not a claim that the jobs can be
ignored. The workflow's own display name carried it too until 2026-12-01, when it was dropped at
`.github/workflows/platform-matrix-macos.yml:57` - the file name still says `-macos`, which is what
it is.

What the trigger blocks and job names add to that table:

- `.github/workflows/contract-gate.yml` runs on `pull_request` targeting `dev`, on `push` to `dev`
  (that trigger was added 2026-12-27, commit `fd327e646`) and on `workflow_dispatch`. It is the only
  one of the six that does not also run on `push` to `master`. Those five run on `push` to `dev` and
  `master` and on `pull_request`.
- `contract-gate` is the only workflow with any relationship to this document, and that relationship is
  manual. It runs `python -m pytest -q -p no:cacheprovider` over a **hand-enumerated list of thirty-four
  test files** — no glob, no `-m` expression. Two consequences worth knowing: a new test that proves a
  contract does not join the gate by existing (it must be added to the workflow *and* cited here), and
  the parity check described in the previous section is itself one of the thirty-four, so it fails the
  gate it is part of. Note the direction: the gate runs thirty-four files and this ledger cites twenty-three of
  them, because the parity check enforces *cited ⊆ run*, not equality. The job carries
  `timeout-minutes: 10` and separately reports wall time against a stated 120-second budget; that
  budget is observed, not enforced.
- `platform-matrix.yml`'s `linux-e2e-auth` job skips itself unless auth-relevant files changed, and the
  change detection is written to *run* rather than skip when it cannot decide. A skip in that job is
  therefore not evidence that the auth path was exercised.
- No advisory surface is left in the workflow text. `.github/workflows/platform-matrix-macos.yml`
  was the last one: all three of its jobs carried `continue-on-error: true`, so those three of the
  eighteen could not fail their run. The mask is gone — no job in any of the six files carries
  `continue-on-error` — so all eighteen fail their own workflow run on a red result. What remains is
  protection, not masking: none of the three macOS check names is in `REQUIRED_CHECKS`, so
  a red macOS job fails the `platform-matrix-macos.yml` run without blocking a merge.
  `.github/workflows/platform-matrix.yml`'s `web-ui-backend-suite` job was the fourth advisory job
  until C91 made it BLOCKING (no `continue-on-error`, and its name no longer carries the
  "(advisory)" suffix).

**RESOLVED — measured, and the stored count is not the in-tree count.** The operator read the live
`dev` ruleset with admin credentials on 2026-11-19: it stores **twelve** required-check entries, of
which **eleven** are unique check contexts — `Unit tests - Python 3.12` is stored twice — and
**Contract Gate is among the required set**. This is no longer an attribution: it is re-derivable by
anyone with `gh`, which is what makes it a measurement. That supersedes the count this section
previously carried. The nineteen contexts enumerated from the tree (13 enforced, 6 proposed)
(`scripts/apply_branch_protection.sh:103-120`, `ENFORCED_CHECKS`; `:129-136`, `PROPOSED_NOT_ENFORCED`; `docs/BRANCH_PROTECTION.md` — the declared-contexts
table) are what the script *declares*, not what the server stores. Historical, and kept rather than
deleted because it is not reconstructible from the checkout: the push rejections at `a869255d` and
`544bd407` reported
`remote: Bypassed rule violations for refs/heads/dev: - 10 of 10 required status checks are expected.`
The eleven context names, and the seven names the old `REQUIRED_CHECKS` array asked for that the ruleset did not
enforce, are recorded in `docs/BRANCH_PROTECTION.md` alongside the command that produced them. Still
open: whether the ruleset blocks the *merge button* — a bypassable direct push is a different rule.
The operator's raw paste is quoted verbatim, in stored order with its duplicate intact,
in `docs/BRANCH_PROTECTION.md` — the membership there is a transcript, not a subtraction.

**Superseding reading (same ruleset, later).** The counts above are the measurement of record for
their date and are kept rather than edited. A later reading of ruleset 24214086 (operator, `gh api`)
returns **thirteen** stored entries and **twelve** unique contexts — `web-ui-frontend-suite` has
been added — while the ruleset page renders **twelve rows**, because the UI de-duplicates the
repeated `Unit tests - Python 3.12`. Two views of one ruleset disagree by exactly one row; only the
API reading is authoritative. **"Require branches to be up to date before merging" is checked** on
this ruleset, and that is worth writing down twice over: every merge into `dev` invalidates every
open pull request until it takes `dev` back in, and the same setting is what would have exposed
#425's red as **inherited** rather than as a regression in the branch under review.

**Instrument.** The enforced list is a `gh` call, not a reading of the tree:

```
gh api repos/:owner/:repo/rulesets/24214086 --jq '.rules[] |
  select(.type=="required_status_checks") |
  .parameters.required_status_checks[].context'
```

`docs/BRANCH_PROTECTION.md` owns the list; this file cites it rather than keeping a
second copy that can drift.

### OPEN ITEM (revised) — required checks: what the push rejection settles, and what it does not

This section previously concluded that required checks "cannot be determined from this repository". That conclusion is retired above. The evidence it rested on is preserved here, because none of it is reconstructible from the checkout (the *enforced* list is no longer in that category — see the instrument above), and one of the two notes rests on an inference the push rejection contradicts.

Two knowledge-base notes, quoted below as whole lines so a later reader can verify them with `sed -n '<line>p'` rather than trusting this document:

```
.thoughtmachine/knowledge/project/operator_observations.md:314
- **CAUTION:** This is about how the CLI reports merge eligibility, NOT about Edge 8. Edge 8 was about required checks being configured. Edge 8 stands; the ruleset + required checks held (13 rows ran, 13 succeeded). Do NOT conflate. Do NOT reopen Edge 8.

.thoughtmachine/knowledge/project/working_agreements.md:127
Required checks only, not the unfiltered set. Attempted form `gh pr checks <PR> --required --watch` returns "no required checks reported" in this repo — branch protection has no required checks configured, so every check is advisory and --required gates on the empty set. Operative form: filter the check list by name. The repo suffixes advisory checks with "(advisory)".
```

The push rejection at `544bd407` settles the underlying fact that EDGE 8 disputed — required status checks do exist on `dev`, 10 of them (eleven unique contexts measured since — see above) — so the first note's premise holds. It does **not** refute the second note, whose subject is narrower: both notes distinguish the configuration of required checks from what the CLI reports about merge eligibility, and `operator_observations.md:314` warns about that conflation in its own words. What is falsified is only the second note's *inference* (`branch protection has no required checks configured`); what it actually measured is that `gh pr checks --required` reports no required checks **by name** in this repo. That is a reporting gap, not an absence of protection. `.thoughtmachine/knowledge/project/working_agreements.md:127` should still be corrected in a follow-up, so it stops asserting the inference.

Counts still do not have to reconcile: run rows are per-job, per-matrix-leg and per-workflow (§ above enumerates eighteen jobs), so "13 rows", "10 required checks" and the eighteen enumerated jobs are three different tallies of three different things.

`CI_PROCESS.md:66-69` reproduces both notes above with different punctuation and backticking — a third rendering of the same two facts. Reconciling it with the files' actual bytes is a follow-up: that file is a hashed bundle member, so any edit to it requires regenerating `HANDOFF.md` in the same pass.

## Entry template — receipts, not citations (CDD method change, 2026-12-29)

Additive: four fields per row, and none of the nine rows above is rewritten; a row that carries
none of them is admitted as *unrowed*, never skipped. A receipt is not a softer citation — a
citation asks whether the line still exists, a receipt asks whether the guarantee still holds. The
four markers are written below inside backticks so a mechanical reader cannot mistake a definition
for a row.

- `**Path set:**` — the code files a row's enforcement claim actually lives in, named down to the
  symbol where the claim is about one. Falsified when the file disappears, or when the pinned line
  no longer carries the symbol.
- `**Coverage receipt:**` — the test(s) that detect a regression in each named branch. Falsified by
  running the named test against the mutated branch, or by the test file dropping out of the gate
  list — which is why `test-backed` requires the test to be in `.github/workflows/contract-gate.yml`'s
  hand-enumerated list, not merely collected by a glob.
- `**Migration reader receipt:**` — a removal claim is a statement about the tree and needs a reader
  that fails while the string is still on disk, or an explicit note that the row makes no removal
  claim.
- `**Entry class:**` — one of `test-backed`, `mutation-backed`, `doc-only`, `gap`.

A tolerance is never asserted as a requirement; a receipt pins the invariant, not the fallback.

### E1 — class: test-backed guarantee (no contract clause)

**Guarantee:** the tree has seven host-execution doors in three kinds (gated chokepoint, fixed argv
internal, ungated at spawn), and the operator kill switch is fail-closed on JSON `true` only.

**Path set:** `thoughtmachine/host_port.py` (`:3-4` summary sentence, `:16-22` `INVENTORY`,
`:1205-1207` kill switch), `tools/host_resource_policy.py` (`:61`, `:74`).

**Coverage receipt:** `tests/test_host_execution_door_inventory.py`.

**Migration reader receipt:** none yet — `docs/CAPABILITIES.md:133-135` still asserts
`allow_host_resources` is REMOVED; that claim needs a reader.

**Entry class:** `test-backed`.
