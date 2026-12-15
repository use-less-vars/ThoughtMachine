---
tier: 2
title: Field evaluation ledger - KB v0.1
owner: infra
last_verified: 2026-12-15
verified_against: [tools/kb_schema.py, tools/knowledge_base.py]
expires_when: never
---

[MEASURED] The KB evidence gate admits a file only if some line opens with a
class tag plus a claim - `^\[CLASS\][ \t]+\S` over the five classes
(tools/kb_schema.py:78-95), enforced by `_require_evidence_class`
(tools/knowledge_base.py:1505-1565). This line is that tag.

## Purpose

One line per criterion per real KB field session. Not a bug tracker: a defect
found mid-window goes under Notes. Changes to KB v0.1 happen only at the cadence
review.

## Rubric

| Criterion | Question it answers | Scoring |
|---|---|---|
| Rule visibility | Was the evidence-class rule known before the first write? | PASS / FAIL |
| Read/write loop | Did the session read back what it appended? | PASS / FAIL |
| Context bundler | What was the effective bundle - WorkingDocument or KB? | WorkingDocument / KB / both / neither |
| Lock wall | Token distance from tool-lock to the last useful action | ~70k vs ~84k |
| Durability | Does the artifact survive the session? | yes / no + where it lives |
| Section discoverability | Was the target section found from list/tree without reading the whole file? | PASS / FAIL |
| Size before write | Did the writer know the file's size/ceiling before appending? | PASS / FAIL |

## Ledger

| Session | Date | Rule visibility | Read/write loop | Context bundler | Lock wall | Durability | Section discoverability | Size before write | Notes |
|---|---|---|---|---|---|---|---|---|---|
| session-0 (baseline, survey — not a field session) | n/a | FAIL | n/a | n/a | n/a | n/a | FAIL | FAIL | Survey at f4ab2169. Rule visibility: the KnowledgeBaseTool description (tools/knowledge_base.py:394-443) announced no evidence class; the rule lives only in tools/kb_schema.py:78-95 and in prose (KB_SCHEMA_V2.md:53-62, docs/onboarding/GEN70_MASTER_ONBOARDING.md:25-31). Section discoverability: the description lists bare domain names; the file mapping is only at tools/knowledge_base.py:319-326 and KB_MAP.md. Size before write: no ceiling existed for this file. The fix landed on this branch: the description now carries the five evidence classes and the six domain file paths. All tools/knowledge_base.py line numbers here are as of this branch's tip. |

## Cadence

Append one row per real KB field session; review after ~5 field notes. KB v0.1
changes happen at that review and not before. Do not edit the rubric mid-window -
note problems under Notes instead.

## Sunset

If the 5-note review produces no change to KB v0.1, stop appending and archive
this file.

Size is governed by a ceiling in scripts/kb_size_baseline.json: this file is
deliberately NOT in APPEND_ONLY_JOURNALS (`frozenset({"friction.jsonl"})`,
tests/test_kb_size_ratchet.py:804-806) - a distilled ledger, not a raw journal, so
it must be capped.
