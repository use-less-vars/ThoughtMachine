# Dispatch 022, measured

Source of the dispatch: Infra 68, 2026-12-01, relaying findings from another agent
("Agent 2") that were read from the host's kernel log. **None of those findings
were measured by this document's author.** This document re-measures every claim
that can be measured from inside a container, and states plainly which cannot.

Provenance for every claim below: **MEASURED** (observed by execution here),
**READ** (code or doc citation with `file:line`), or **UNVERIFIABLE** (needs a
capability this environment does not have).

All line offsets were re-measured at `1537ff80` after this branch's changes landed.

## Environment limits of this pass

- No `docker` CLI and no `/var/run/docker.sock`: live container state, per-container
  `State.OOMKilled`, and `docker events` are **UNVERIFIABLE** from here.
- No host shell (`host_bash` denied by session grant): kernel logs, host memory
  pressure, and the reported 5.6 GiB host process are **UNVERIFIABLE**.
- No network egress. No `git` binary in the measurement sandbox.
- What *is* measurable: the source tree, the test suite (pytest runs), and the
  cgroup of a container of the same image class as the workloads.

## Verdict table on the dispatch

| # | Claim | Verdict | Basis |
|---|---|---|---|
| 1 | `status()` runs `pip list` | **TRUE** | `infra/container_manager.py:4122` |
| 2 | `status()` runs `du -sh` | **TRUE** | `:4141` |
| 3 | `status()` tails `usage.log` | **TRUE** | `:4151` -> `container_history` `:4257` -> exec `:4270` |
| 4 | The UI polls it every 5 s | **TRUE** | `ContainerListPanel.jsx:214` `LIST_POLL_MS = 5000`, timer `:573` |
| 5 | `ContainerPanel.jsx:66` polls the exec path | **FALSE** | that path is `/api/container/status` -> `server.py:4972` -> `infra/containers/executor.py:1520`, `containers.get` only. The interval (5000) is real; the exec is not |
| 6 | One exec per poll | **FALSE** | three per call, per container |
| 7 | Workload cap is 512 MiB | **TRUE** | `agent/config/defaults.py:151` `RESOURCE_MEM_LIMIT`, `:260` `DEFAULT_MEM_LIMIT`; measured cgroup `memory.max = 536870912` |
| 8 | Only one class is capped | **FALSE** | both are `"512m"`; no per-class differentiation exists |
| 9 | A cache or lock protects the poll path | **FALSE** | zero cache/TTL/lock sites in `server.py:4900-5900` |
| 10 | The kernel OOM killer killed the workloads | **UNSUPPORTED** | see "The retraction" below |
| 11 | `pip list` can push a container over its cap | **FALSE, on arithmetic** | 38.1 MiB is 7.4 % of 512 MiB |
| 12 | No class label exists; class is parsed from the name | **FALSE** | `thoughtmachine.container_type` exists (`defaults.py:147-149`), stamped at all five creation paths, and classification is label-first (`lifecycle_policy.py:74-115`) |
| 13 | `def own_lifecycle` is missing | **TRUE but moot** | it is a dataclass field, `lifecycle_policy.py:146`, never a function |
| 14 | The "foreign" containers are ours | **UNVERIFIABLE** | needs the docker socket |
| 15 | A 5.6 GiB host process causes the swap pressure | **UNVERIFIABLE** | needs the host |

## The retraction

`State.OOMKilled` is already read (`container_manager.py:4066`) and mapped to
`"oom"` (`server.py:5230`), so the product has an OOM receipt. **It has no
positive instance.** The only death evidence on record is `exitcode=137` with
`OOMKilled=false` (`docs/container-lifetime-investigation.md:1600`, `:1649`), and a
live cgroup read in a container of this class gives `memory.max = 536870912` with
`memory.events` -> `oom 0 / oom_kill 0` (`:1605` records the same pair).

`137` is `128 + 9`. A cgroup OOM kill is what *sets* `OOMKilled=true`. A SIGKILL
with `OOMKilled=false` is the signature of a kill from **outside** the container.

So the kernel-OOM theory is not supported by our own instrument. The honest
statement is narrower and more useful: **either these deaths are not OOMs, or the
receipt cannot fire — and both are bugs.** The rest of this work assumed the
second, because it is provable.

And the receipt could not fire, for a reason nobody had looked at: `auto_remove`
appears nowhere in the tree, so Docker keeps the corpse with its `State` intact —
but `sweep_exited_workspace_containers` read only `finished_at` (`:6057`) and then
called `remove(force=True)` (`:6156`). **We were deleting the evidence before
reading it.** `ContainerRecord.SCHEMA_FIELD_NAMES` (`container_record/models.py:112-156`)
had no `exit_code`, no `oom_killed`, no `finished_at`, and the only `ExitCode`
reader in the repo (`_container_exit_code`, `:1188`) was called from exactly
one place (`:2773`, the exec OOM path).

## Who can actually kill a running container

A whole-tree census (56 kill/stop/remove sites) leaves three families:

1. `exec()` timeout -> `container.kill()` — `container_manager.py:2756`. Emits
   `SIGKILL`, which is exactly `137` + `OOMKilled=false`. **Prime suspect.**
2. explicit stop/delete intents — `web_ui/backend/server.py` (8 sites),
   `tools/container_control.py:471,1115`.
3. `start()`'s hardening-drift recreate, `remove(force=True)` — `:1863`, `:1985`,
   `:2135`.

No reaper can touch a *running* container: their predicates require
`created`/`exited`/`dead` (`:5489`). Zero `auto_remove`, zero `remove=True`.
There is no RSS watchdog and no memory-admission axis; the design doc's "do not
build a memory watchdog" (§5.5) was honoured.

## What shipped on this branch

**`332ab83d` — a corpse is never removed unread.** The sweep writes a
`container.exited` receipt (`exit_code`, `oom_killed`, `finished_at`) from the
`State` snapshot it already holds — no extra daemon call — before
`emit_destroy_audit` and before `remove`. The receipt outcome is three-valued,
because refusal is only correct for a **transient** write failure:

| outcome | write | destroy | counted as |
|---|---|---|---|
| receipt recorded | ok | proceeds | `receipts.recorded` |
| transient failure | raises | **refused**, retried next sweep | `receipts.refused` |
| no ledger (`RecordNotFound`, or no record label) | impossible | proceeds, death goes to the destroy audit | `receipts.audit_only` |

The three counts surface in the result and in `detail`. A permanent absence of
ledger answered with eternal refusal is not a receipt, it is an unbounded
container leak — `tests/test_container_sweep_per_class_ttl.py` caught exactly that
in the first version of this change. `emit_destroy_audit` now carries
`exit_code`/`oom_killed`/`finished_at` after its six required fields, still
never-raise, so **every destroy we can observe now records how the container died.**

**`cdfe3193` — the 5 s poll stops entering the container.** `status(deep=False)`
reads only the daemon; every exec-derived field is `None` with a reason
(`deep_probe: {performed, cached, reason}`), never `[]` and never `0`. `deep=True`
keeps the old behaviour, cached 30 s keyed by `(container id, State.StartedAt)` so
a restart cannot serve a stale probe, invalidated by `exec()` and `_stop_container()`.

Measured cost that motivated it: `pip list` 720-820 ms / 38.1 MiB peak RSS;
`du -sh` on a 6.0 GB tree 2,096-2,913 ms; total 2.8-3.7 s per poll per container
every 5 s — 56-75 % of one core, continuously, at N=10 containers.

**`1537ff80` — a paused session's last state frame is `PAUSED`, not `IDLE`.** The
controller settled `PAUSED` (`controller/__init__.py:915-916`) and then emitted
`session_stop` (`:923`); the bridge broadcast `IDLE` for *every* stop reason
(`bridge.py` pre-fix `:3903-3927` -> now `:3917-3941`), and two more paths did the
same (pre-fix `:3929-3933` -> now `:3943-3948`, pre-fix `:4011-4016` -> now
`:4026-4036`). Three sites, one helper. Only `'paused'` is resumable, so the gate
is narrow.

## The test that was green on the wrong tree

`tests/test_wave10a_status_no_exec.py` existed, was named "no exec", and was
green while the status path exec'd three times per call. Its own comment says
the execs happen ("pip/du/history still exec") and it **asserted they must**:
`assert seen, "expected the legitimate introspection execs to run"`. Its absence
trap was `exec_run.side_effect = AssertionError`, which the production seam
`_exec_checked` swallows by contract ("NEVER raises … any failure yields None",
`:4207-4209`) — so the trap was indistinguishable from a probe that found nothing.

**Lesson to carry: you cannot prove a call never happened by making it raise when
the codebase swallows exceptions. Prove absence with a counter that asserts zero.**
The red test that now holds the line failed with
`Expected 'exec_run' to not have been called. Called 3 times.`

## Specified, measured, NOT implemented

1. **Server-side view cache.** The list route still runs `containers.list(all=True)`
   plus one `stats()` and one `top()` per container per request
   (`server.py:5665` -> `:5531` -> `:5459`/`:5414`). Cheap now, but still N round
   trips every 5 s. A TTL >= the poll interval plus single-flight would make the
   poll cost the backend nothing.
2. **Class badge reads a name.** `workspace_routes.py:2511` and `global_routes.py:141`
   compute `"type": "resource" if name.startswith("tm-res-") else "free_use"` for a
   read-only badge (`GlobalContainers.jsx:14-15`). Both should use what already
   exists: `manager.class_of(container)` (`server.py:5428`) or the record field
   (`:5483`). Severity: display-truth only — nothing kills, adopts or re-workspaces
   off it. Related: `_recordless_view_entry:5429-5430` swallows a classifier error
   into `lifecycle = ""` -> renders `persistent`; it should render an explicit unknown.
3. **Ownership by name for ephemeral rows.** `list_containers` states it outright
   (infra/container_manager.py:4388, in the ``list_containers`` docstring): "the NAME is the sole ownership vector (the worker label is never
   consulted)". Correct that the label exists and is unused there. Note the
   inconsistency: adoption elsewhere already verifies `thoughtmachine.workspace_id`
   (C116). Visibility only, and it fails closed to hidden — but one of these two
   conventions should win.
4. **Recordless corpses** now *counted* (`receipts.audit_only`) but not prevented:
   a container with no record label still dies with only the audit to record it.

## Open questions for the engineer

1. Should `receipts.audit_only > 0` be an alarm, or is it expected steady state for
   legacy containers? (Policy, not code.)
2. Is 30 s the right deep-probe TTL, and are `exec()` + `_stop_container()` the full
   set of writers that invalidate it?
3. Should the dashboard ever show packages/disk usage? If yes it wants an explicit
   endpoint and an explicit click, not a poll.
4. Should startup do a `docker ps -a` sweep for corpses that died while the backend
   was down? The evidence is still on the daemon at that moment — this is the only
   place a death during downtime can ever be recorded.
5. The 5.6 GiB host process is real or not, but it is not measurable by an agent.

## Verifying this branch

```
python -m pytest tests/test_container_sweep.py -q            # 18 passed
python -m pytest tests/test_container_status_shallow.py -q    # 14 passed
python -m pytest tests/test_bridge_stop_semantics.py -q      # 12 passed
```

RED evidence was produced for every change by neutering the new behaviour,
observing the failure, restoring from a workspace backup and verifying byte
identity by sha256. Full suite: **not run** — 56 container test files (987 passed, 1 skipped) and a
63-file lifecycle band (1146 passed) were. That is declared, not verified.

## SLICE D, implemented

This section replaces item 4 of *Specified, measured, NOT implemented* ("recordless
corpses now *counted* but not prevented"). Slice D is not proposed any more: it is on
the branch. Every offset below was re-measured against the **current working tree**
(`fix/dispatch022-lifecycle-observability`), not carried over from planning notes; the
counts in "Verifying this branch" above are superseded by the ones at the end of this
section.

**The constant.** `CONTAINER_DEEP_PROBE_TTL_SECONDS = 30`, `agent/config/defaults.py:272`
with its comment block at `:266-271`, imported once at `infra/container_manager.py:196`
– READ. It sits last in the container timing group, after `STOP_TIMEOUT = 10` (`:265`).
There is **no** receipt-specific constant in `defaults.py` (MEASURED: every module-level
assignment in that file); the receipt vocabulary is deliberately module-private to the
sweep – `_EXIT_RECEIPT_EVENT = "container.exited"` (`infra/container_manager.py:5862`),
`_EXIT_RECEIPT_ACTOR` (`:5863`), `_EXIT_RECEIPT_SKIP = "exit receipt not recorded"`
(`:5866`), `_SWEEP_SKIP_DETAIL_CAP = 8` (`:5848`), and the alarm's own triple
`_UNATTRIBUTED_DEATH_EVENT` / `_ACTOR` / `_ROOT` (`:5874`, `:5875`, `:5876`).

**The shared exit receipt and its two alarm routes.** `_record_exit_receipt`
(`:5975`) is the ONE writer, and it carries the same three-valued outcome table shown
under "What shipped on this branch". The two routes into `audit_only` are now
indistinguishable in evidence, not just in count: no record label at all
(`:6006-6016`, alarm at `:6011`) and `RecordNotFound` on the append (`:6025-6034`, alarm
at `:6029`). Both call `_alarm_unattributed_death` (`:5879`), which emits ONE WARNING
(`:5888-5891`) and ONE `control_ledger.record` row (`:5895-5911`); a failing ledger
write adds a SECOND WARNING rather than swallowing the death (`:5913-5916`).

**The startup sweep and its audit tail.** `sweep_exited_container_receipts` (`:6272`)
is READ-ONLY with respect to containers – nothing is removed, stopped or exec'd – and it
runs BEFORE the destructive sweeps so a corpse about to be reaped has its cause of
death written first. Its terminal side-effect is the audit line
`_audit("CONTAINER_EXIT_RECEIPT_SWEEP", ...)` at `:6368-6370`, the last statements
before `return result` (`:6371`). The destructive sibling
`sweep_exited_workspace_containers` (`:6047`) shares the same helper at `:6234`, so the
two can never disagree about what a death looks like.

**The server wrapper and its `lifespan` call site.** `_sweep_exited_container_receipts`
(`web_ui/backend/server.py:729`) logs the result, raises the aggregate ALARM when
`receipts["audit_only"] > 0` (`:750-757`), and swallows its own failures (`:758-760`). It
is called once, from `lifespan`, at `server.py:1530`, inside a deliberate outer
`try/except` (`:1529-1536`) whose comment (`:1524-1528`) states it is defence-in-depth
that fires only if the lazy import or the call itself explodes. The destructive
`_sweep_exited_workspace_containers()` follows immediately at `:1541`.

**Test counts, MEASURED here with `python3 -m pytest -q -p no:warnings`, per file:**

| target | tail line |
|---|---|
| `tests/test_container_sweep.py` | `24 passed in 3.61s` |
| `tests/test_container_status_shallow.py` | `15 passed in 2.98s` |
| `tests/test_wave10a_status_no_exec.py` | `4 passed in 3.23s` |
| `tests/test_bridge_stop_semantics.py` | `12 passed in 2.63s` |
| `tests/test_container_*.py` (glob) | `994 passed, 1 skipped in 36.01s` |

### Findings for the engineer

1. **`_audit` looked unbound in the new module-level sweep.** It is a PARAMETER named
   `_audit` in `sweep_exited_workspace_containers` (`infra/container_manager.py:6047`)
   and a module-level lambda at `:105`. `sweep_exited_container_receipts` takes no such
   parameter, so the call at `:6368` resolves to the lambda – it resolved correctly.
   **But nothing tested the tail.** No test asserted that `CONTAINER_EXIT_RECEIPT_SWEEP`
   reached the audit log, and a `NameError` there would have been swallowed by the
   wrapper's blanket handler (`server.py:758-760`) and surfaced only as
   `Startup exit-receipt sweep skipped: ...` – an ordinary-looking WARNING for a lost
   audit record. Absence of a failure is not evidence that the last line executes:
   assert the terminal side-effect by name, not by the absence of an exception.
2. **`audit_only` had two contracts under one counter.** The no-record-label route
   alarmed per corpse; the `RecordNotFound` route only bumped the counter. Same counter,
   different evidence – an operator reading `audit_only: 3` could not tell which deaths
   carried a name, a docker id, an exit code and a reason, and which carried nothing.
   Both routes now alarm, with the same payload fields.
3. **`caplog` against this repo's `log()` is vacuous and green.** `log()` writes to a
   Rich stderr console and never reaches stdlib `logging`, so a `caplog` assertion on
   any WARNING above passes because it observes nothing, not because nothing was said.
   Patch the module's `log` and assert on the calls. This is the second instance of the
   counter-not-raise law from "The test that was green on the wrong tree": **a green
   that cannot fail is not a pass.**

One channel note, not a new finding: `_emit_oom_event` (`:1116-1140`) early-returns when
it cannot resolve a record id (`:1136-1137`), so it structurally CANNOT carry an
unattributed death – the recordless corpse is exactly the case that channel is
blind to. That is why the alarm is a ledger row plus a WARNING, and it is the same
mechanism "The retraction" already establishes; it is referenced here only as the
reason for the channel choice, not re-argued.
