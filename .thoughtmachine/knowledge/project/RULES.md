---
tier: 1
title: RULES - read on entry
owner: housekeeping
created: 2026-12-03
last_verified: 2026-12-03
verified_against: []
expires_when: never
---

# RULES - read on entry

Short, imperative, and load-bearing. If a rule here conflicts with a habit you
brought with you, the rule wins.

## Stop conditions

The authoritative list of things you must stop and escalate on is
[MANDATORY_STOP.md](MANDATORY_STOP.md), and it wins over anything here.

It wins because it is the file the operator edits when a previous generation
caused damage, so its entries are post-mortems wearing the clothes of rules.
This file deliberately does **not** restate them: a duplicated stop condition
drifts from the original and then quietly authorises what the original forbids.
Read it once per session, not once per rule you happen to remember.

## How to work here

1. **Run one verification command per invocation.** A kill during step 2 voids
   the evidence from step 1, because the state you measured no longer exists.
   Two commands in one breath is two unverified claims.
2. **Never assert from indirect evidence.** Measure it, and say which it was:
   measured, or inferred. "The doc says X" is inferred. "`sed -n '664p' state.py`
   printed X" is measured. Label them differently in your reply.
3. **Do not add a new file when an existing file is its right home.** A new file
   is a new owner, a new expiry and a new place to rot.
4. **No secret information outside [PRIVATE/](PRIVATE/README.md).** Not in a
   committed file, not in a log line, not in a reply, not "just the shape of
   it".
5. **Never edit a T0 log line.** [LOG.md](LOG.md) is append-only; a correction is
   a new line that says what was corrected.
6. **When a doc and the code disagree, the code wins and the doc gets fixed.**
   Citing the doc is not evidence about the code.
7. **State what you did not execute.** A migration you described but did not run
   is a proposal, not a change, and section 9 of
   [docs/DESIGN_KNOWLEDGE_BASE.md](../../../docs/DESIGN_KNOWLEDGE_BASE.md) is the
   format for saying so.
8. **Cite paths and line numbers you have actually read.** A plausible citation
   is worse than no citation, because it survives review.
9. **Do not widen the blast radius to make a test pass.** Fix the cause, or
   report the cause unfixed.
10. **One claim, one home.** If two files both describe the same invariant, one
    of them is now stale; pick the home and delete the copy.
11. **Prefer the boring mechanism** already in the tree over the new one you
    would enjoy writing.
12. **Leave the tree clean of your scaffolding** - no scratch files outside
    [DISPATCH/](DISPATCH/README.md), no commented-out experiments.

## Housekeeping

The knowledge base is versioned in places and not in others: `.gitignore` ignores
`project/**/*.md` wholesale, and the canonical files are re-included by explicit
negation. Some inherited files in this directory are untracked as a result, so
"it is in the KB" does not imply "it is in the repository" - see
[docs/DESIGN_KNOWLEDGE_BASE.md](../../../docs/DESIGN_KNOWLEDGE_BASE.md).

Do not create unowned new sites. A new directory, a new index or a new log needs
an owner, a tier and an `expires_when` before it needs content, otherwise it is
just another place for the next generation to append to.
