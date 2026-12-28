---
tier: 2
title: Brief design (the context a spawned worker is handed)
owner: infra
last_verified: 2026-12-27
last_verified_at: 2026-12-27T19:58:10Z
verified_against: [.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md, tools/kb_schema.py]
verified_blobs: [.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md=ecbb7dc380d28ee105c800eb0ebc896b4049829c, tools/kb_schema.py=f284be22593dea08236f0f7c2532e6e140792e73]
expires_when: never
---

# Brief design

## 1. What a brief is

[PLAN] A brief is the written context a worker is spawned with: the state, the
constraints and the definition of done that the spawning agent already holds and
the worker cannot re-derive cheaply. It is written by the spawner, addressed to
one worker, and read as the worker's first message. Today that context travels as
a `briefing` string assembled inline in the spawn call, so it exists only in the
spawning turn: nothing lets a later reader, or a re-spawn, see what a worker was
actually told.

[PLAN] A brief answers one question: what would this worker have to be told to
start correctly without re-reading the parent's conversation. It is not the task
itself (that is the query), and it is not a plan the worker should follow
step-by-step - the worker owns the how.

## 2. Where it should live (proposal, not a decision)

[PLAN] Suggested home: a file per brief under `.thoughtmachine/briefs/<slug>.md`,
named for the task and dated when the same slug recurs. The alternative is a KB
domain (`project/` or a future `briefs/` domain) so that briefs travel with the
knowledge that produced them and inherit the KB's ignore, size-ratchet and audit
machinery. The tension is that a brief is operational and short-lived where a KB
page is durable and claimed: the KB shape buys custody and costs a ceiling and a
staleness field for something nobody wants to keep. This page does not settle it;
it names the trade so the first slice can pick deliberately.

## 3. How it becomes reachable

[PLAN] A brief is created when a worker is spawned, and linked to that spawn by a
`brief:` key on the spawn call that names the file. One spawn, one brief: the key
carries the path only, so the spawn surface gains a reference and not a content
channel. When the key is absent nothing changes - the inline briefing remains the
only path, which is what makes this additive and reversible.

## 4. What it guarantees

[PLAN] Given a `brief:` key, the worker reads the file before its first action,
and the file is readable by whoever later inspects the spawn. That is the whole
guarantee: the brief exists on disk under a stable path, is the text the worker
received, and can be shown to a human or another agent without replaying the
parent's context. A guarantee of accuracy is not claimed - a brief that is wrong
is still a brief, and the worker's own reporting is what exposes it.

## 5. What it must NOT be

[PLAN] Not a second system prompt: it may not carry tool-selection policy, role
framing or standing rules, which belong to the mode the worker runs in. Not a
memory: it does not record what the worker did, only what it was told. Not a
transcript paste - a brief that is longer than what it replaces has moved the
problem, not solved it. Not a required field: an inline briefing must stay
sufficient, so no spawn can be blocked by a missing file.

## 6. Smallest first slice

[PLAN] One spawn path accepts an optional `brief:` path, the worker reads that
file first, and the spawn record names it. No new storage directory, no KB
domain, no template, no schema for the file's interior, no lifecycle or expiry,
no change to any existing spawn that passes no key.

[PLAN] Nothing described on this page is implemented: no `brief:` key exists on
any spawn surface, and no file under `.thoughtmachine/briefs/` is written by any
code. The sections above are [PLAN] throughout because they are a proposal, not
a measurement - there is no artefact to point at yet, and this page should be
re-read as a design note until one exists.
