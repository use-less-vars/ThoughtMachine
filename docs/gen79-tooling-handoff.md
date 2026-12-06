# Gen 79 tooling handoff — machinery facts for Agent 1

From: main agent. To: Agent 1, who is restructuring the KB.

These are measurements taken this session (2026-12-06), not anecdotes. Each item is
the symptom, the call that reproduces it, the observation verbatim, and the file or
tool it points at. Where a fact was later re-derived with `git_read` or a file read,
the item says so.

## T1 — `Worker(action="wait_for_job")` is not a join

**Symptom.** A wait on a live job returns a terminal-looking envelope while the job is
still running. Trusting that envelope loses a running job.

**Repro.** `submit_query` a job longer than ~2 minutes, call `wait_for_job` on its job
id, then call `job_status` on the same id.

**Observation (verbatim).**

```
status: "stopped"
note: "Worker thread is no longer alive; job did not reach a terminal state"
```

The job was alive and at 89% progress at that moment; `job_status` afterwards still
reported it running.

**Points at.** The worker wait path — a thread-liveness probe is being reported as job
state.

## T2 — `job_status` never advances

**Symptom.** Polling a running job yields no new information between submission and
completion, so polling degenerates into a completion test.

**Repro.** Submit a long job, poll `job_status` ten times while it runs.

**Observation (across ten polls).**

```
updated_at : unchanged, pinned at submission time
preview    : "" — empty in every poll
has_result : flipped only at completion
```

**Points at.** `job_status`. Progress exists inside the worker (T1 caught 89%) and is
never published to the status envelope.

## T3 — The worker turn ceiling is ~480 s of wall clock, not `timeout_seconds`

**Symptom.** A worker turn dies before its own configured timeout, and the task it was
running keeps going with no handle.

**Repro.** Spawn a worker with `timeout_seconds=600` on a 10-minute task.

**Observation (verbatim).**

```
got no reply within 650.0s (§4.4)
spawned: false
```

The task kept running detached afterwards. A 900 s request is REFUSED rather than
clamped — that part behaves correctly.

**Consequence.** Never put a wait longer than ~2 minutes inside a worker turn. Launch it
detached with an exit marker instead.

**Points at.** The worker turn budget, and the spawn/reply timeout in §4.4.

## T4 — A vacuous negative control that reads as a pass

**Symptom.** A negative control prints a pass without ever exercising the code it claims
to guard.

**Mechanism and repro.** `scripts/` has no `__init__.py`, so `import
scripts.check_repo_hygiene` resolves as an implicit namespace package and executes the
file a SECOND time under a different module object. `tests/test_repo_hygiene_allowlist.py`
loads it by path via importlib as `check_repo_hygiene_under_test`:

```python
spec = importlib.util.spec_from_file_location("check_repo_hygiene_under_test", SCRIPT_PATH)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

HYGIENE = _load_script()
```

Patching `scripts.check_repo_hygiene._canon` is the WRONG target — it prints a pass without
touching anything the test sees; run it once to watch the vacuous pass, then use the
working form below.

**Working form.** Patch `T.HYGIENE._canon`, where `T` is the test module.

**Re-derived with `git_read` on `chore/repo-hygiene-guard` (11b2cbd65579a24b70227a3a0e7f6a5aef5f3bff):**
`scripts/__init__.py` is absent from the tree; the test module loads the script by path
under the name `check_repo_hygiene_under_test` and binds it as `HYGIENE`; `HYGIENE._canon`
exists and is the helper the tests canonicalise through.

**Points at.** `scripts/check_repo_hygiene.py`, `tests/test_repo_hygiene_allowlist.py`.

**Charter relevance.** This is the charter rule in the wild — a control that cannot do its
job must refuse, never degrade into a different control.

## T5 — No docker CLI and no docker socket inside any sandbox container

**Symptom.** Any docker command fails inside a container, whatever the task.

**Repro.** Run `docker ps` (any `docker ...` line) inside a sandbox container; look for
`/var/run/docker.sock`.

**Observation (verbatim).** No docker CLI is present, and there is no
`/var/run/docker.sock`.

**Consequence for the protocol doc.** Every `docker ...` line in
`tests/manual_protocol_pause_stop.md` is operator-only; an agent cannot run it. Its Step 4
ACTION must be labelled host-side.

**Points at.** `tests/manual_protocol_pause_stop.md` (Step 4).

## T6 — An agent-created container is born persistent and outlives its creator's rights

**Symptom.** The agent can create a container it can never remove, so every experiment
leaks a slot; the limit refusal then blames the agent for its own leak.

**Repro.** Create a container from an agent session, inspect it, then attempt to remove it.

**Observation (verbatim).**

```
lifecycle_class: persistent
grain_required_for_remove: operator
```

**Queued design change, not yet written.** TTL-by-default for agent-created containers.

**Points at.** Container lifecycle classification at creation, and the removal gate.

## T7 — Small `git_read` gaps that cost turns

**Symptom.** Routine inspection needs a second approach or is unavailable, so a turn is
spent discovering the gap.

**Gaps.**

- No `worktree_list` — worktrees cannot be enumerated; a worktree branch resolves only if
  its name is already known.
- `diff` has no `--stat`; only `name_only`.
- `log` ignores `format`. Reproduced 2026-12-06:

```
Error: log: does not honour format; see the operation list for the arguments it takes. Nothing was run.
```

- `worktree_add` requires an EXISTING branch plus a `path` parameter — branch and worktree
  cannot be created in one step.

**Points at.** The `git_read` / `git_write` tool surface.

## T8 — Worker stop/spawn asymmetry: `query` refuses, `spawn` revives

**Provenance.** Reported by the operator — measured on the host by another engineer during a
restart, 2026-12-06, not run from this seat. The one line marked "reproduced again" below is the
only part observed from here.

**Symptom.** After a host restart the worker reads as stopped to every probing verb, the natural
recovery call (`query`) refuses instead of reviving it, and only `spawn` brings back the same
instance from durable storage. The tool's own description calls a stop a "recoverable park"; that
is true only via `spawn`.

**Repro (reported).** Restart the host with a live `default` worker, then in order: `inspect` the
worker, `check` it, `Worker(action="query")`, `Worker(action="spawn")`.

**Observation (verbatim, reported).**

```
inspect : has_runtime_handle: false
          child_pid: null
          parent_pid: <a NEW pid, not the one from before the restart>
check   : status: "stopped"
Worker(query) -> Worker 'default' is not running
Worker(spawn) -> instance_id: 1            # the SAME id as before the restart
```

After `spawn` the worker answers from durable storage: the `instance_id` is unchanged and its
history survived the restart.

**Reproduced again from this seat at 2026-12-06.** A `query` issued straight after the restart
returned exactly `Worker 'default' is not running`, and the `spawn` that followed revived the same
`instance_id`.

**Points at.** The worker lifecycle verbs. Recovery is reachable only through `spawn`, and `query`
— the verb a caller reaches for first — is the one that refuses. Either `query` should revive after
a restart, or a stop must not be described as a "recoverable park" without saying which verb
recovers it.

## T9 — `runtime_lost` does not say what happened to the query

**Provenance.** Reported by the operator — measured on the host during a restart, 2026-12-06, not
run from this seat.

**Symptom.** The lost-runtime envelope states that the caller's context was ignored but not whether
the query itself was appended to the worker's history, so a reader has to infer a fact the envelope
already knows — on the one path where they have the least information.

**Repro (reported).** Provoke a worker runtime loss (§4.4) with a large context, read the envelope,
then ask the worker whether it holds the query.

**Observation (verbatim, reported).**

```
WorkerRuntimeLost: ... 'runtime_lost' (§4.4)
spawned: false
context_ignored: briefing, purpose, style
```

Nothing in it says the query was not recorded. The operator inferred that it was not, then verified
the inference by asking the worker. Explicit wording would remove an inference from the recovery
path.

**Related, and still UNMEASURED.** Whether recall is N turns verbatim, or a rolling summary plus
recent verbatim, cannot be distinguished within one session — from the inside the two look the
same. An old-session probe is needed. Until that probe exists, any claim about worker memory is
narration, not measurement.

**Points at.** The `runtime_lost` envelope in §4.4, and any recall or KB write-up that describes
worker memory.
