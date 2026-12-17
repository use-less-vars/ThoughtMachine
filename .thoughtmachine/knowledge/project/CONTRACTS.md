---
tier: 1
title: CONTRACTS - the invariant ledger
owner: housekeeping
created: 2026-12-03
last_verified: 2026-12-03
verified_against: []
expires_when: never
---

# CONTRACTS - the invariant ledger

This file is a **thin claim ledger**. The body of every invariant - the
invariant statement, its code site and its test - lives in
[docs/CONTRACTS.md](../../../docs/CONTRACTS.md) (565 lines, with gaps marked
GAP), and the evidence bands live in
[docs/GUARANTEES.md](../../../docs/GUARANTEES.md) (52 lines). Nothing here
restates them.

It exists so that a claim has exactly one place to be **registered** and exactly
one place to be **promoted to**, and so that it does not shadow
docs/CONTRACTS.md by growing a second, thinner copy of the same bodies.

## Register

| Claim | Body | Status |
| --- | --- | --- |
| - | - | - |

## Rules for this file

- A claim enters here as a **one-line pointer**: enough to recognise it, plus
  where its body lives. Never the body itself.
- It is **promoted** to [docs/CONTRACTS.md](../../../docs/CONTRACTS.md) when it
  has both a code site **and** a test. Until then it stays a pointer.
- Status values are exactly three:
  - **OPEN** - registered, not yet located or not yet tested.
  - **GAP** - the body in docs/CONTRACTS.md marks it as unproven, or it has no
    test at all.
  - **PINNED** - it has a code site and a test, and docs/CONTRACTS.md carries
    the body.
- A claim that turns out to be false is not deleted quietly: it is set to GAP
  with a [LOG.md](LOG.md) line saying what was believed and what was measured.
- If this file and docs/CONTRACTS.md disagree, docs/CONTRACTS.md wins - it holds
  the evidence, and this one holds only the index of it.
