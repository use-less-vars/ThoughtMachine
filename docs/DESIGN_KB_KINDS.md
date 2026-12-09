# DESIGN: KB Kinds (semantic facet)

> **Status:** spec only — nothing here is implemented.
> **Author:** Infra 68 (taxonomy) / Agent 1 (write-up).
> **Owner:** Infra.
> **expires_when:** implemented, or the KB tool is redesigned again.

The KB currently has exactly one organising axis: `tier` (lifetime). Kinds add
the second, orthogonal axis — what a document *asserts* — which decides how it
can be falsified and therefore how it may decay.

---

## 1. The two axes, and why the split matters

- `tier` answers "how long do we keep this?" — t0 permanent … t3 read-once.
- `kind` answers "what does this claim about the world, and what observation
  would prove it wrong?".

| axis | question it answers | values | what it decides |
|---|---|---|---|
| `tier` | how long do we keep this? | t0 … t3 | lifetime |
| `kind` | what does it assert, and what would prove it wrong? | the twelve kind tokens in §2 | the falsifier, and decay eligibility within the tier |

The two are independent. Neither can be derived from the other:

| case | tier | kind | why the pair is needed |
|---|---|---|---|
| a decision record | t0 | `decision` | t0 and never decays, but it *is* superseded |
| a friction-log entry | t3 | `complaint` | t3, dies after one read |
| an operational rule | t0 | `rule` | t0, and may never decay at all |

Two constraints follow from that table:

- Do not encode lifetime in the kind. A kind is not a retention policy.
- Do not encode semantics in the tier. A tier says nothing about falsifiability.

**Admission test for any new kind: it must have a distinct falsifier.** If two
kinds are falsified by the same observation, merge them. This is the only gate
on the vocabulary; there is no aesthetic or naming gate.

Nothing in §2 changes a tier, and nothing in the tier design changes a kind.

---

## 2. The twelve kinds

Each row is one token. "The assertion" is what the document puts on the record.
"The falsifier" is the observation that makes it rot — read it as the test a
reader would run before trusting the file.

| kind | the assertion | falsifier (what makes it rot) | default decay | example from this KB |
|---|---|---|---|---|
| `rule` | An instruction that must be followed; a constraint on future action. | A rule is broken and nothing bad happens, or two rules contradict. | Never automatic; only `superseded_by`. | "never force-push a shared branch". |
| `truth` | A measured fact about the system as it is now. | A new measurement. | `on_supersede` — a newer truth on the same subject wins. | "the KB view holds 134 files / 6,281,130 B" (measured 2026-12-06). |
| `guarantee` | A promise the system makes to its operators; an invariant it claims to uphold. | A violation, with a receipt. | `never` — a broken guarantee must be archived as a bug, not silently aged out. | "a pause always returns a PauseOutcome, never a silence". |
| `job` | A procedure to run: steps, order, preconditions. | The steps fail on a clean machine. | `on_supersede` by a working procedure. | the worktree/branch protocol. |
| `complaint` | A record that something hurt, with the artifact. | Never falsified — it is a receipt of a past event; it is *retired* when the pain is fixed, or voted thrice into a fix. | `after_reads` (t3, read once). | a friction-log line. |
| `vision` | A design not yet built. | Being built (it becomes `truth`/`job`), or being abandoned. | `expires_when`, a date, always set. | the Epistemic Decay design. |
| `user-space` | Operator-authored material: notes, rulings, preferences. Lives under `PRIVATE/`, excluded from the shared view by path. | operator changes their mind or moves the material out of scope; never falsified by the agent's opinion. | `never` — the operator's memory is not the agent's to prune. | an operator ruling note under `PRIVATE/`. |
| `worker-report` | A worker's report to its orchestrator: findings, receipts, and the tool caveats it hit. | a later report from the same instance, or the work being re-run. | `after_reads: 1` — consumed once by the orchestrator, then archived, never deleted. | a locate report naming file:line hits. |
| `entity` | A stable reference entry for a thing: a service, a container, a provider, a person's role. | The thing changes. | `on_supersede`, plus a staleness check. | "container prompt-recon has no git binary". |
| `decision` | A choice made, with rationale and the alternatives rejected. | Only a later decision; never evidence. | `never`; superseded by a newer decision carrying `superseded_by`. | "kinds are not implemented in kb_audit.py yet". |
| `external-ref` | A pointer to something outside the KB: an upstream doc, a vendored spec. | The target moves or changes. | Link-rot detection only; no time-based decay. | a link to an upstream API doc. |
| `open-question` | A question we have not answered, with what would answer it. | Being answered (it becomes `truth`), or becoming irrelevant. | `expires_when`, a date. | "does is_busy stay true during a worker dispatch?". |

All twelve of these are kinds. `user-space` is a real kind, and it carries the
`PRIVATE/` path rule plus the `origin` label described in §4: `PRIVATE/` is the
only place it lives, and a document read from there is labelled `origin: user`.
`worker-report` **supersedes** the previously planned "Exchange" primitive. A
worker inbox is not a new API; it is KB lifecycle decay, and the machinery
already exists.

`after_reads: 1` is the only decay parameter this kind set introduces and needs
no new code.

Four decay values appear above, and only four:

| decay value | meaning |
|---|---|
| `never` | no automatic retirement, ever |
| `on_supersede` | a newer document on the same subject wins |
| `after_reads` | counted reads; `complaint` is t3 and read once |
| `expires_when` | a date, and it is always set |

---

## 3. Front-matter facet

- `kinds: []` — a **list**, because a real document often asserts more than one
  thing. A bug post-mortem is a `complaint` + `truth` + `decision`. Element
  order is author preference; the first element is the retrieval bucket.
- Closed vocabulary: exactly the twelve kind tokens in §2, lower-case,
  hyphenated. An unknown token is an **audit warning, never a hard error** —
  the KB must stay writable when the taxonomy lags.
- Absent `kinds` means "unclassified legacy", **not** an error. 96 of 134
  in-view files had no tier at all (measured 2026-12-06); the same tolerance
  applies to kinds, and there is no requirement to backfill.
- `kinds` never affects where a file lives and never triggers a move. Kinds
  drive retrieval, decay eligibility and audit reporting only.
- `kinds` describes the document, not the shelf it sits on. Two files in one
  directory may share a tier and differ in kind.

### Decay eligibility

It is `kind`-driven and bounded by `tier` (§8 Epistemic Decay):

| kind group | auto-decay | condition |
|---|---|---|
| `guarantee`, `decision` | never | regardless of tier |
| `user-space` | never | the operator's memory is not the agent's to prune |
| `complaint`, `truth` | yes | bounded by `tier` |
| `vision`, `open-question` | yes | must carry `expires_when` |
| `worker-report` | yes | `after_reads: 1` — consumed once by the orchestrator, then archived |

### Composition

`tier`, `owner`, `expires_when`, `superseded_by`, `evidence` and `code_artifact`
all stay as designed. `kinds` is additive. A document that asserts three things,
using only keys that already exist:

```
tier: 2
kinds: [complaint, truth, decision]
owner: infra
expires_when: 2026-12-15
```

---

## 4. User-space: the PRIVATE/ and origin rule

`user-space` is identified by **path**, not by trust. Trust is not something a
document can carry; a path is.

1. Everything under `PRIVATE/` is excluded by discovery — `SKIP_DIRS` already
   contains `PRIVATE`, so it never appears in the shared view.
2. A `PRIVATE/` document is never read unless the agent opts in to that path.
3. When it is read, it is labelled `origin: user` in the session, so the
   operator can see whose claim is on the table.

A `PRIVATE/` document MUST declare **both** facets: `kinds` including
`user-space`, **and** `origin: user`. The pair is what makes the document
legible, and it is why two tokens exist rather than one: `kinds: [rule,
user-space]` must be expressible — that document asserts a rule *and* it is the
operator's.

| facet | question it answers | values |
|---|---|---|
| `kind` | what does this document assert? | the twelve kind tokens in §2 |
| `origin` | who wrote it? | `agent`, `user`, `external`; default `agent` |

`origin` takes the closed set `agent|user|external`, defaults to `agent`, and
may appear without `kinds` at all. `kinds` may appear without `origin`; the
facet is then `agent` by default.

User-space documents are never auto-decayed and never summarised on the
operator's behalf. The operator's memory is not the agent's to prune.

---

## 5. Non-goals (explicit)

- No filtering logic in `kb_audit.py` in this change. The map ships; the machine
  does not yet read it.
- No new directories, no file moves, no backfill of the 96 legacy files.
- No changes to the health/audit output format.
- No worker-inbox API. A report travels as a KB document with
  `kinds: [worker-report]` and `after_reads: 1`.
- No Exchange tool. There is nothing for it to do that the decay parameter does
  not already do.

The same non-goals as a footprint:

| artifact | touched by this change |
|---|---|
| `docs/DESIGN_KB_KINDS.md` | added (this file) |
| `tools/kb_schema.py` | no |
| `scripts/kb_audit.py` | no |
| the KB tree | no — no directories, no moves, no backfill |
| the health/audit output | no |

Everything above is inert until something reads `kinds`. Until then the field is
a comment that happens to parse.

---

## 6. Open questions

1. Should `kinds` be validated against `tier`? Is `rule` + `t3` a contradiction
   worth flagging, or a legitimate one-shot instruction? The vocabulary permits
   the pair today; the question is whether the audit should comment on it.
2. Does a multi-kind document decay by its first kind (the retrieval bucket) or
   by its weakest kind (the one that expires first)?
3. Who may write `guarantee` — any agent, or the operator only? A guarantee is a
   promise about the system, and promises made by the wrong party are not
   promises.
4. Is `truth` distinguishable from `entity` in practice, or should they merge?
   Both rot when the thing they describe changes; the falsifier may not be
   distinct enough to survive the §1 test.
5. Is `worker-report` a kind, or a transient class hidden from retrieval once
   read? It is the only kind whose decay *is* its purpose, so the answer decides
   whether it belongs in the vocabulary or beside it.
