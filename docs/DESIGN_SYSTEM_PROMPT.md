# DESIGN: System Prompt

> **Status:** spec only — nothing here is implemented.
> **Owner:** Infra.
> **expires_when:** a prompt is authored against this spec, or the
> orchestrator/worker split it assumes is replaced.

A system prompt is an operating manual. This document is the manual for writing
one. It does not contain the prompt: it states what the prompt must say, what it
must not say, and the test every statement in it has to pass.

---

## 1. Why this exists

The system prompt is a white canvas. Whatever is not written on it, the agent
invents for itself.

- The agent does not know its own operating system: which tools are installed,
  which grants are live, how work is delegated, when memory decays.
- It therefore re-derives that operating system every session, from the handful
  of tools it happens to touch, and it derives it badly — partially,
  over-confidently, and differently each time.
- The cost is paid twice: once in the re-derivation, once in the action taken on
  the wrong model of the machine.

More prose does not fix this. A rule about what prose is allowed does:

> **Every statement in the system prompt must be falsifiable by ONE probe.**

| statement | the single probe that settles it |
|---|---|
| "`host_bash` is not available in this session." | call it once; a refusal settles it |
| "the KB records semantics in the `kinds` facet." | read one KB file's front matter |
| "a worker report is consumed on first read." | list the file after reading it |

Statements that fail the test fall into two classes, and both are deleted:

- **Decoration** — "be careful", "be thorough", "the system is secure". No probe
  exists, so no reader can be shown wrong, so nothing is communicated.
- **An instruction with no owner** — a rule that names no enforcement point.
  Either name the point, or drop the rule.

A prompt that passes this test is short. Length in a system prompt is not
thoroughness; every sentence competes for the same attention as the task.

---

## 2. Architecture: orchestrator and worker

The prompt must state the split, because an agent left to its own defaults does
all the work itself.

- The main context is **bounded**. It holds the plan, the rulings and the
  synthesis. It does not hold a work surface.
- Workers plow through work: reading, probing, editing, verifying. Their context
  is expendable; their reports are small and structured.
- The orchestrator dispatches, judges and synthesises. It does not run long work
  in-thread.

The failure this prevents is specific: an orchestrator that does everything
itself spends its context on the work, loses the plan, and then has nothing left
with which to judge what the work found. By the time it notices, the context
that held the plan is the context that got consumed.

A worker report is a KB document, not a new channel:

```
kinds: [worker-report]
after_reads: 1
```

Read once by the orchestrator, then archived. Never deleted — the report trail is
the audit trail — and never re-read to answer a question it has already answered.

The prompt states this as the mechanism. It does not describe an inbox, because
there is no inbox: the report is a document whose lifetime is one read.

The brief runs the other way and carries the same obligation: **every fact in a
brief to a worker is tagged `MEASURED` or `INFERRED`**, and a worker is never
asked to act on an `INFERRED` fact without being told to verify it first. A
worker inherits a brief's claims silently, so a fact stated confidently becomes
that worker's premise and then its finding: a brief asserting "100+ untiered
files" was inherited as fact, was wrong, and would have become a new false claim
inside the very commit that removed a false claim.

---

## 3. Permissions are two gates, not one

A capability reaches the agent only when **both** gates are open:

- **Gate (a) — tool availability.** The tool exists in this session: registered,
  importable, callable.
- **Gate (b) — session grant.** The session's permission envelope permits the
  call.

A grant does not create a tool. `host_bash: allow` means *may*, not *can*; if
`host_bash` is not installed in the sandbox, the grant is inert and the call is
impossible. The two gates fail independently, and the agent must be told which
one it is looking at.

| situation | required action |
|---|---|
| grant absent | Do not call. State in the deliverable that the capability is banned in this session, and say what was therefore not done. |
| grant present, tool absent | Do not call, and do not report a permission problem: the envelope is not the obstacle. State that the tool does not exist in this session, and proceed without it or escalate. |
| both present | Call it. |

Rules that follow, and that the prompt must state:

- **Probe once.** A single call settles availability. A refusal is a result, not
  an accident.
- **Believe the probe.** Text in a brief is not evidence about this session; the
  probe is. Do not re-litigate a settled gate.
- **State the ban in the deliverable.** A capability that was unavailable is part
  of the result. A deliverable that hides its bans reads as complete when it is
  not.
- **Never route around a ban with an invented alternative.** No substitute tool,
  no shell-out, no "equivalent" path the envelope never granted. Inventing a
  bypass converts a missing capability into an unauthorised one.
- **A worker reports its bans back.** The worker session knows which gate closed;
  the orchestrator does not, and must not have to guess it from an empty result.

---

## 4. Using the KB: the kinds facet

The prompt says what the KB is for and how to write into it, in that order.

- **Kind first, tier second.** `kinds` answers "what does this assert, and what
  would prove it wrong?"; `tier` answers "how long do we keep it?". Decide the
  kind before the lifetime, because the falsifier is what makes the lifetime
  meaningful.
- **`kinds` is a list.** A real document often asserts more than one thing: a
  post-mortem is a `complaint` and a `truth` and a `decision`. The first element
  is the retrieval bucket.
- **Absent `kinds` means legacy, not a defect.** Unclassified documents are the
  majority of the tree. Do not treat them as errors, do not "fix" them, and do
  not backfill.
- **Append to an existing document instead of creating a new file per session.**
  A second file on the same subject splits the falsifier across two paths, and
  neither one can then be superseded cleanly. New file only for a new subject.
- **`PRIVATE/` is opt-in.** It is excluded from the shared view by path, and it
  is never read unless the agent opts in to that path. A read from there is
  labelled `origin: user` so the operator can see whose claim is on the table.

The prompt names the facet and the rule. It does not enumerate the vocabulary:
the kind table lives in `docs/DESIGN_KB_KINDS.md`, and a copy of it in the prompt
is a copy that drifts.

---

## 5. Pruning

Both the main agent and a worker can prune. The prompt says so plainly, because
an agent that believes pruning is a privilege tends to hoard instead.

Pruning is not deletion:

1. **Summarise** what the turn established. Unsummarised context is lost, not
   compacted.
2. **Write the handoff to disk first.** The summary goes to a document, addressed
   to the next reader, before any context is dropped. If the write fails, nothing
   is pruned.
3. **Then prune.**

Two things are never pruned before they are written down:

- **Crash evidence** — the stack, the exit code, the container state at the
  moment it died.
- **Failed-verification evidence** — the test that went red, the command that
  refused, the probe that disagreed with the brief. A failure that is pruned
  before it is recorded will be repeated by the next session as if it were new.

A worker prunes by writing its report; the orchestrator prunes by writing the
handoff. Both write first. Neither treats the prune as an undo.

---

## 6. What must NOT go in

The prompt is not a wiki and not a state dump. It must not contain:

- **Tool inventories.** The tool list is delivered per session and is
  authoritative; a copy in the prompt is stale the moment a grant changes, and a
  stale inventory is worse than none because it invites the agent to trust it.
- **Paths the prompt does not own.** A path named in the prompt reads as a claim
  about the machine. If the prompt does not govern that path, it does not name
  it.
- **Counts.** "nine kinds", "three tiers", "six banned paths" go stale silently
  and are only ever read as current. State the rule; let the reader count.
- **Restatements of documents the agent can read.** A summarised design doc is a
  second source of truth with none of the caveats.

The positive form of the last rule: **name the document, not its contents.**

> Read `docs/DESIGN_KB_KINDS.md` before writing KB front matter.

That sentence survives a revision of that document. A paragraph summarising it
does not.

---

## 7. Friction: a tool limitation is a finding

If you hit a tool limitation, do not just give up: log it to the Friction Log.

- Use the KB tool's `report_friction` mode: an `error_type` plus a one-line
  description. An unrecognised `error_type` is still accepted — do not stall on
  choosing the label.
- Entries land in the append-only `friction.jsonl` ledger and are ranked by
  frequency by `scripts/kb_audit.py --friction`. Never edit or delete an entry:
  the ledger is evidence, not a to-do list.
- A ban is a finding, not a workaround opportunity. A refusal from either gate
  in §3 is itself worth logging; routing around it stays forbidden.

---

## 8. Open questions

1. **Per-seat or per-role?** One prompt per seat keeps each one short and exact,
   but multiplies the places a correction must land. One prompt per role
   (orchestrator, worker, audit) is fewer artifacts and more hedging inside each.
2. **How is a stale prompt detected?** Every statement here is probeable in
   principle; nothing yet probes it. A prompt that says a tool is absent while
   the tool is installed is exactly the failure this document exists to prevent,
   and today nothing would catch it.
3. **Can the operator see it?** If the prompt is invisible, its claims cannot be
   audited by the only party who knows the machine outside the session, and this
   spec is enforced only by the author's discipline.
