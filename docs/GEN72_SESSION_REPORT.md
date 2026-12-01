# Generation 72 — session report on dispatch 022

Written after the fact, from the branch itself and from the commits on it. Every
`file:line` below was re-read in the tree before it was written down; where a
number in `docs/DISPATCH_022_MEASURED.md` no longer matches the tree, the tree
number is given here and the difference is stated in the last section.

Shape of the work: `#537` is one squash (`37b2e7d`, 16 files, 1689 insertions,
57 deletions) carrying eight branch commits. The branch is
`fix/dispatch022-lifecycle-observability`; it lands behind the seven commits of
the gen-72 batch (`#521` … `#535`).

## What landed

Three fixes, one measurement document, one knowledge-base batch, and one
follow-up test commit that exists because CI caught what the branch's own bands
did not.

1. **A corpse is never removed unread.** The exited-container sweep now writes a
   `container.exited` receipt before it destroys anything (`332ab83d`).
2. **The 5 s poll stops entering the container.** `status()` grew a depth
   argument, shallow by default (`cdfe3193`).
3. **A paused session's last state frame says `PAUSED`.** Three broadcast sites,
   one helper (`1537ff80`).
4. **`docs/DISPATCH_022_MEASURED.md`** — 273 lines, `.gitignore` carries a
   negation so it is tracked.
5. **C128 and C129 filed** in the knowledge base (`e440da05`).
6. **Slice D** — the read-only startup receipt sweep plus its alarm
   (`dc738c1c`), and the doc corrected to describe it as implemented
   (`db2806df`).
7. **`eb9cf914`** — the CI red, fixed in tests only.

Each of the three code changes was made red-first: the new behaviour was
neutered, the failure observed, the file restored from a workspace backup and
verified byte-identical by sha256.

## The retraction this dispatch asked for

Dispatch 022 asked whether container deaths were kernel OOM kills. The answer in
`docs/DISPATCH_022_MEASURED.md` is no, and the reason is that our own instrument
says so.

`State.OOMKilled` is already read (`infra/container_manager.py:4063`, in the
same `attrs["State"]` dict the status path already inspects) and already mapped
to the display state `"oom"` (`web_ui/backend/server.py:5281`, inside
`_map_container_view_state` at `:5266`). So the product has an OOM receipt. It
has no positive instance. The only death evidence on record is `exitcode=137`
with `OOMKilled=false` (`docs/container-lifetime-investigation.md:1600`, `:1649`),
and a live cgroup read in a container of this class gives
`memory.max = 536870912` with `memory.events` at `oom 0 / oom_kill 0` (`:1605`).

`137` is `128 + 9`. A cgroup OOM kill is what *sets* `OOMKilled=true`. A SIGKILL
with `OOMKilled=false` is the signature of a kill from **outside** the
container. So either these deaths are not OOMs, or the receipt cannot fire — and
both of those are bugs.

The second one is provable, which is why the work went that way. `auto_remove`
appears nowhere in the tree, so Docker keeps the corpse with its `State` intact —
but the sweep read only `finished_at` and then called `remove(force=True)`. We
were deleting the evidence before reading it.

## The measurement that justified the biggest change

The 5 s dashboard poll was not cheap. Measured on this branch, in the container
sandbox, before the change:

| probe | cost |
|---|---|
| `pip list --format=json` | 720–820 ms, 38.1 MiB peak child RSS (7.4 % of the 512 MiB cap) |
| `du -sh` over a 6.0 GB tree | 2,096–2,913 ms |
| total per poll, per container | 2.8–3.7 s |

`ContainerListPanel.jsx:214` sets `LIST_POLL_MS = 5000` and `:573` is the timer.
At N=10 containers that is 56–75 % of one core, continuously, to render a list.
The fix keeps the deep probe for the one caller that documents it and makes the
poll shallow: `status(deep=False)` reads the daemon and `top()` only, every
exec-derived field comes back `None` with a reason in
`deep_probe: {performed, cached, reason}` — never `[]`, never `0`, because an
empty list is a claim that we looked and found nothing.
`CONTAINER_DEEP_PROBE_TTL_SECONDS = 30` (`agent/config/defaults.py:272`,
imported at `infra/container_manager.py:196`) caches the deep result keyed by
`(container id, State.StartedAt)` so a restart cannot serve a stale probe, and
`exec()` and `_stop_container()` invalidate it.

The one deliberate exception is `tools/container_control.py:756`, which calls
`manager.status(self.container_id, deep=True)`. That tool is the agent's
explicit on-demand query, not a poll, and its documented contract promises
`installed_packages` / `disk_usage` / `recent_commands`.

## The test that was green on the wrong tree

`tests/test_wave10a_status_no_exec.py` existed, was named "no exec", and was
green while the status path exec'd three times per call. Its own comment said
the execs happen ("pip/du/history still exec") and it **asserted they must**:
`assert seen, "expected the legitimate introspection execs to run"`.

Its absence trap was `exec_run.side_effect = AssertionError`. The production
seam `_exec_checked` (`infra/container_manager.py:4201`) swallows exactly that
by contract — every probe failure yields `None` — so the trap was
indistinguishable from a probe that found nothing. The test could not fail.

The red test that now holds the line failed, before the fix, with
`Expected 'exec_run' to not have been called. Called 3 times.`

**The law to carry:** you cannot prove a call never happened by making it raise
in a codebase that swallows exceptions. Prove absence with a counter and assert
zero.

## Slice D

Slice D was item 4 of the "specified, measured, NOT implemented" list: recordless
corpses were counted but not prevented. It is on the branch now.

- `_record_exit_receipt` (`infra/container_manager.py:5975`) is the one writer,
  shared by both sweeps, so they cannot disagree about what a death looks like.
- Its outcome is three-valued, because refusal is only correct for a *transient*
  write failure: recorded (write ok, destroy proceeds), refused (transient
  failure, destroy refused and retried next sweep), audit_only (no ledger to
  write to — `RecordNotFound` or no record label — destroy proceeds and the
  death goes to the destroy audit). The counts surface in
  `result["receipts"]` and in `detail`.
- A permanent absence of ledger answered with eternal refusal is not a receipt,
  it is an unbounded container leak; `tests/test_container_sweep_per_class_ttl.py`
  caught exactly that in the first version.
- `sweep_exited_container_receipts` (`:6272`) is read-only with respect to
  containers — nothing removed, stopped or exec'd — and runs at startup *before*
  the destructive `sweep_exited_workspace_containers` (`:6047`, called from
  `web_ui/backend/server.py:1541`), so a corpse about to be reaped has its cause
  of death written first. Its wrapper is `server.py:729`.
- `_alarm_unattributed_death` (`:5879`) emits ONE WARNING and ONE
  `control_ledger.record` row; a failing ledger write adds a second WARNING
  rather than swallowing the death.
- The receipt vocabulary is deliberately module-private to the sweep —
  `_EXIT_RECEIPT_EVENT = "container.exited"` (`:5862`) and its siblings — and
  there is no receipt-specific constant in `agent/config/defaults.py`.

## The CI red, and what it actually exposed

CI went red on `tests/test_wave10a_unavailable_reason.py` for all four Python
versions on Ubuntu. The cause was mine, from `cdfe3193`: the test stubbed
`manager.status = lambda cid: {...}` while production now calls it with
`deep=True`. One positional parameter, so `TypeError: unexpected keyword
argument 'deep'` is raised inside `execute()`, swallowed by its blanket handler,
and returned as `success: False`.

Three things about that are worth more than the fix:

1. **The fix is in the test, never in production.** `deep=True` stays. A
   retry-without-the-kwarg fallback would be a control quietly becoming a
   different control.
2. **The stub family was size two, not one.** `tests/test_restart_preserves_envelope.py:396`
   carried the identical one-argument stub and was green only because the
   rebuild path never asks for depth — it would have gone red the moment it did.
   Both now take an explicit `deep=False`, not `**kw`: a permissive stub accepts
   `deep=False` just as happily and lets the contract rot behind a green suite.
3. **The contract is pinned, not tolerated.** `test_status_tool_asks_for_a_deep_probe`
   asserts `status.assert_called_once_with("p1", deep=True)` — arity and value.

Why it reached CI at all is the transferable part. The regression band was scoped
by filename prefix, `tests/test_container_*.py`, which by construction excludes
`test_wave10a_*`. The one group declared unverified in the handoff was the one
that failed. A band defined by a prefix is a band defined by luck; scope it by
what the change touches — here, every file that calls `.status(`.

## The marker incident

`9745e4df` was a `kb:` merge commit — "Merge remote-tracking branch 'origin/dev'
into kb/gen72-reconcile" — and it was committed **with the conflict markers still
in the files**. Not a semantic conflict, not a bad resolution: the literal
`<<<<<<<` / `=======` / `>>>>>>>` block, pushed as content. It was repaired
thirteen minutes later in `a00533ff` ("resolve the conflict markers that 9745e4df
committed unresolved", 2 files, 7 insertions, 13 deletions).

The interesting part is that this was *predicted*. The branch's own note on
`PRIORITIES.md` says: "Expect one append/append conflict at the tail of this file
when #536 lands — resolve by keeping both blocks." Two branches appending
consecutive entries to the same tail is a conflict git cannot resolve, and the
resolution is mechanical. What was not planned for is that a conflicted merge can
be committed unresolved at all. The reconcile branch itself
(`49e3ca82`, "kb: merge dev into the gen-72 batch with the C128-C130 block after
C127") is the same class of event handled correctly: both blocks kept, numbering
continued after `C127`.

Two lessons, one of them about tooling rather than judgement: a merge is not
finished when the merge *command* returns, and a knowledge-base append conflict
has one correct resolution — keep both, renumber nothing.

## Machinery defects found

Things the tree does that no single dispatch asked about:

1. **The sweep destroyed evidence it could have read for free.** The `State`
   snapshot was already in hand (`remove(force=True)` was called straight after
   reading `finished_at`). `ContainerRecord.SCHEMA_FIELD_NAMES`
   (`thoughtmachine/container_record/models.py:112-156`) had no `exit_code`, no
   `oom_killed`, no `finished_at`, and the only `ExitCode` reader in the repo,
   `_container_exit_code` (`infra/container_manager.py:1188`), was called from
   exactly one place — the exec OOM path.
2. **`_emit_oom_event` structurally cannot report this class of death.** It
   early-returns when it cannot resolve a record id, so the recordless corpse —
   the case that matters — is exactly what that channel is blind to. That is why
   the slice D alarm is a ledger row plus a WARNING and not an OOM event.
3. **`_audit` is two different things with one name.** It is a module-level
   lambda (`:105`) *and* a parameter of `sweep_exited_workspace_containers`
   (`:6047`). The new module-level sweep takes no such parameter, so the call
   resolved to the lambda — correctly, by luck of scoping. Nothing tested that
   tail; a `NameError` there would have been swallowed by the wrapper's blanket
   handler and surfaced as an ordinary-looking `Startup exit-receipt sweep
   skipped: ...`.
4. **`audit_only` had two contracts under one counter.** The no-record-label
   route alarmed per corpse; the `RecordNotFound` route only incremented. An
   operator reading `audit_only: 3` could not tell which deaths carried a name, a
   docker id, an exit code and a reason, and which carried nothing. Both alarm
   now, with the same payload.
5. **`caplog` is vacuous against this repo's `log()`.** `log()` writes to a Rich
   stderr console and never reaches stdlib `logging`, so a `caplog` assertion on
   any WARNING passes because it observes nothing. Patch the module's `log` and
   assert on the calls.
6. **Display truth is computed from a container's name.**
   `workspace_routes.py:2511` and `global_routes.py:141` decide
   `"type": "resource" if name.startswith("tm-res-") else "free_use"` for a
   read-only badge, when `manager.class_of` and the record field already exist.
   Nothing kills or adopts off it — display only, but wrong display.
7. **Ownership of ephemeral rows is a name prefix.** `list_containers` says so
   itself (`infra/container_manager.py:4388`) while adoption elsewhere verifies
   `thoughtmachine.workspace_id`. It fails closed to hidden, but two conventions
   for one question is one too many.

## Open work, ranked

1. **Decide whether `receipts.audit_only > 0` is an alarm or steady state.** It
   is a policy question, and it gates whether the new signal is noise.
2. **Server-side view cache with single-flight.** The list route still does
   `containers.list(all=True)` plus one `stats()` and one `top()` per container
   per request. Shallow made it cheap; a TTL plus single-flight would make it
   free. Still N round trips every 5 s.
3. **A startup `docker ps -a` sweep for corpses that died while the backend was
   down.** This is the only moment that evidence still exists on the daemon.
   Without it, deaths during downtime can never be recorded.
4. **The class badge should read the class, not the name.** Cheap, and it is
   display-truth: `server.py:5428` (`manager.class_of`) and the record field
   already exist. Related: `_recordless_view_entry` swallows a classifier error
   into `lifecycle = ""`, which renders as `persistent`; it should render an
   explicit unknown.
5. **Pick one ownership convention** for ephemeral rows — label or name — and
   delete the other.
6. **Should the dashboard ever show packages/disk usage?** If yes, it wants an
   explicit endpoint and an explicit click, not a poll.
7. **Recordless corpses are counted, not prevented.** `receipts.audit_only` makes
   the loss visible; it does not stop it.

## What is NOT verified

- **The full suite was never run.** What was run: `tests/test_container_*.py`
  (994 passed, 1 skipped), `tests/test_container_sweep.py` (24), the shallow
  status file (15), `test_wave10a_status_no_exec.py` (4),
  `test_bridge_stop_semantics.py` (12), and for the CI follow-up the two wave10a
  files plus the container glob plus `tools/` plus `web_ui/backend/tests/`
  = 1330 passed, 1 skipped, 5 xfailed, 0 failed.
- **11 skips are unverified, not passing.** Every one is "Docker daemon is not
  available" in `tests/docker/test_container_lifecycle.py`. The sandbox has no
  daemon; CI's Ubuntu runners do, so they are covered there and not here.
- **The 5.6 GiB host process is real or not, but it is not measurable by an
  agent.** It is carried as an open question, not as a finding.
- **`State.OOMKilled` has still never been observed true.** The receipt shipped;
  its firing is untested against reality.
- **This document's own offsets are the tree's, not the dispatch's.** Three
  citations in `docs/DISPATCH_022_MEASURED.md` have drifted from the tree as it
  now stands: that doc gives the `OOMKilled` read as
  `infra/container_manager.py:4066` (tree: `:4063`) and the `"oom"` mapping as
  `web_ui/backend/server.py:5230` (tree: `:5281` — `_hardening_json` now sits
  between the two functions), and the never-raises contract it quotes for
  `_exec_checked` as `:4207-4209` while the definition is at `:4201`. The claims
  are unaffected; the line numbers in that document were not re-measured after
  the last rebase. Anything read from it should be re-grepped, which is what this
  report did.
