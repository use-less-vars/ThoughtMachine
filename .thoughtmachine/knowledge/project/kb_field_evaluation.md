---
tier: 2
title: Field evaluation ledger - KB v0.1
owner: infra
last_verified: 2026-12-27
last_verified_at: 2026-12-27T19:55:16Z
verified_against: [tools/kb_schema.py, tools/knowledge_base.py]
verified_blobs: [tools/kb_schema.py=f284be22593dea08236f0f7c2532e6e140792e73, tools/knowledge_base.py=bbec9f352916570ce84e9112710fc211c737dbb6]
expires_when: never
---

[MEASURED] The KB evidence gate admits a file only if some line opens with a
class tag plus a claim - `^\[CLASS\][ \t]+\S` over the five classes
(tools/kb_schema.py::EVIDENCE_CLASSES), enforced by `_require_evidence_class`
(tools/knowledge_base.py::_require_evidence_class). This line is that tag.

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
| session-0 (baseline, survey — not a field session) | n/a | FAIL | n/a | n/a | n/a | n/a | FAIL | FAIL | Survey at f4ab2169. Rule visibility: the KnowledgeBaseTool description (tools/knowledge_base.py::KnowledgeBaseTool) announced no evidence class; the rule lives only in tools/kb_schema.py::EVIDENCE_CLASSES and in prose (KB_SCHEMA_V2.md, docs/onboarding/GEN70_MASTER_ONBOARDING.md). Section discoverability: the description lists bare domain names; the file mapping is only at tools/knowledge_base.py::DOMAINS and KB_MAP.md. Size before write: no ceiling existed for this file. The fix landed on this branch: the description now carries the five evidence classes and the six domain file paths. Citations name a symbol, never a line number: a line range rots on the next refactor. |
| session-1 (kb_fieldtest workspace, operator field note) | 2026-12-16 | PASS (the session's notes were written as [MEASURED] claims throughout) | PASS (14 rounds of notes were written and read back) | WorkingDocument (stage geometry was kept there) | n/a (not reported) | yes - the notes live in that workspace's KB | n/a (different workspace, tool surface not exercised here) | n/a (no ceiling in that workspace) | KB verdict positive - the session "retrieved a decision, not just text" (the bundle told it the stage geometry instead of re-deriving it); 14 rounds of [MEASURED] notes yielded a worker-turn cost model and the rule that asserts beat visual wishes; two warts observed and recorded elsewhere - a WorkingDocument `create` rejection the operator reported as opaque (measured in this repo, the message does name the remedy but never says that `append` auto-creates an unknown section - that rule is now in the tool description), and no visual output channel for a worker (item 5 of project/execution_tooling_limitations.md). Derived from the operator's field note, not from the session's own instrument; n/a marks a criterion the note does not cover. |

## Cadence

Append one row per real KB field session; review after ~5 field notes. KB v0.1
changes happen at that review and not before. Do not edit the rubric mid-window -
note problems under Notes instead.

## Sunset

If the 5-note review produces no change to KB v0.1, stop appending and archive
this file.

Size is governed by a ceiling in scripts/kb_size_baseline.json: this file is
deliberately NOT in APPEND_ONLY_JOURNALS (`frozenset({"friction.jsonl"})`,
tools/kb_size_ratchet.py::APPEND_ONLY_JOURNALS) - a distilled ledger, not a raw journal, so
it must be capped.
