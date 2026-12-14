# The authority reconciler

**Rule of this document:** every claim carries a root. A claim without a root is not a
claim; delete it. **Status:** design proposal, 2026-12-01. Nothing described here is
implemented. Anything prefixed `Proposed:` is not in the tree.

## The invariant

**A snapshot of authority may not be read as authority.**

Authority is what the gate will accept at the moment of a call. It is stored on disk and
re-read on every call: `agent/core/tool_executor.py:815`, `:829` read it and delegate to
`security/security_gate.py:1133`, whose disk read is `:1072` (invoked `:1220`,
fail-closed at `:1223-1241`). Every other surface — the pill the operator sees,
the JSON schema handed to the model, the tool list, the system notice — is a **rendering**
of that store. A rendering is a photograph. The gate does not consult photographs.

The failure mode is not that a photograph is wrong when taken. It is that a photograph is
read after the subject moved, and nothing in the photograph says when it was taken.

## What the tree does today

- The advertised tool list is built once and rebuilt only when `enabled_tools` changes
  (`agent/core/agent.py:604`, `:614`, `:956-960`). Change `session_permissions` and the
  list the model is shown does not move.
- `PUT /permissions` writes and does not ask the agent to rebuild:
  `web_ui/backend/session_routes.py:544-615` never calls `request_config_update`.
- The gate is per call from disk (above), so **enforcement is already correct while the
  picture is stale**. That asymmetry is the whole problem: the agent is told one thing and
  allowed another, and neither surface knows the two disagree.
- A system notice announcing a change is dropped when no live session is bound, so the one
  mechanism that could reconcile the two is conditional on there being someone to hear it
  (`web_ui/backend/session_routes.py:525-527`, `web_ui/backend/bridge.py:3520-3526`).

Consequence: the operator's pill can disagree with the gate in either direction. That is
not unauthorised execution — the gate is the authority and it is right — it is a **lie to
the user**, and by our own ranking that is F1, not cosmetics.

## Proposed: one reconciler, four readers, one stamp

**`Proposed: authority_seq`** — a monotonic integer, bumped on every write to stored
authority. Not a timestamp: clocks disagree, hosts differ, and a stamp must only order,
never predict.

Each derived view records the `authority_seq` it read. A view whose recorded seq differs
from the current seq is **stale**, and must render as stale rather than as current. A view
that cannot state its seq is not allowed to render at all.

The four readers, and what each owes:

| Reader | Today | Must |
|---|---|---|
| Session pill / UI | reads the store separately | render the reconciler's output, seq included |
| JSON schema shown to the model | built from cached config | rebuilt from the reconciler at turn start |
| The gate | already per call | publish the seq it enforced, so a mismatch becomes observable |
| The system notice | conditional, dropped with no session | become the reconciler's transition log |

## Proposed: derived at turn start, not at session start

One block, running before the model is called:

1. read stored authority from disk;
2. compare its seq to the seq this session last rendered;
3. if they differ, rebuild the tool list and schema, and emit a transition notice naming
   what changed;
4. stamp every view with the seq just read.

Cost: one stat and one small read per turn. That is the price of not lying, and it is cheap
because the read already happens on every tool call.

## Refusals name the layer

When a caller asks for authority and the answer cannot be established, the refusal names
the layer that failed: `store`, `seq`, `render`, or `gate`. A refusal that cannot say which
layer failed is a bug in the reconciler, not a policy decision.

## Options

**Option A — derive per turn (recommended).** Truth over speed. The reconciler is the only
source for every derived view. A stale view becomes impossible because views are
re-derived, never cached.

**Option B — birth certificate plus stamp (courtesy).** Keep the snapshot, stamp it, and
let every reader say "as of seq N". Cheaper, and honest as long as no reader presents a
stamped view as live. Choose B only where the per-turn read is genuinely unaffordable, and
record that choice with a root.

The container envelope chose the first shape for its own bounds: a birth certificate, not
a setting. Authority should choose the same shape for the same reason — **but note the
asymmetry**: the envelope is immutable by design and authority is mutable by design.
Immutability is what earns the envelope the right to be a certificate. Authority has not
earned it.

## Falsifiers

- Change `session_permissions` on disk and observe the model's tool list unchanged within a
  turn: the reconciler is not wired to the schema reader.
- Make two writes to authority and observe the same `authority_seq`: the counter is not on
  the write path.
- Make a change with no session bound, then bind one: if no notice appears, the notice is
  not the transition log.
