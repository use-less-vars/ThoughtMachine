---
tier: 2
title: Ratchet hardening - journal class exemption and baseline duplicate keys
owner: housekeeping
last_verified: 2026-12-15
verified_against: [tests/test_kb_size_ratchet.py, tools/kb_size_ratchet.py]
expires_when: never
---

# Ratchet hardening - 2026-12-15

## 2026-12-15 - friction.jsonl is exempt from size ceilings by class

<!-- kb id=2026-12-15T0120-jrnl class=measured source=tests/test_kb_size_ratchet.py -->

[MEASURED] A byte ceiling on an append-only journal is a scheduled red. At
5653c4d8 the declared debt map (`tests/test_kb_size_ratchet.py:785`) carried
"friction.jsonl": 44_449 while the file on disk measured 44449 bytes - zero
slack, so the next friction append filled the stale list and failed the gate.
That number was never a ceiling given to the ratchet: evaluate() emits a grown
finding (tools/kb_size_ratchet.py, the current > ceiling branch) and the test
filtered it out by path. The scanner does size the ledger -
MEASURED_SUFFIXES = (".md", ".jsonl") at tools/kb_size_ratchet.py:47-49, suffix
test :138 - so the exemption, not a bigger number, is what keeps it green. Now
the entry is gone, APPEND_ONLY_JOURNALS = frozenset({"friction.jsonl"}) sits at
tests/test_kb_size_ratchet.py:805-807, and the undeclared filter excludes both
maps (:862-863). Four declared paths remain; DECLARED_KB_OVERAGE_UNTIL (:809)
is unchanged.

## 2026-12-15 - load_baseline reports duplicate keys

<!-- kb id=2026-12-15T0120-dup1 class=measured source=tools/kb_size_ratchet.py -->

[MEASURED] load_baseline() parsed with a plain json.loads, so a repeated key
collapsed last-wins with nothing said, and the sorted re-materialisation made
the loss irreversible on the next dump. It now parses with object_pairs_hook
(tools/kb_size_ratchet.py:250-263, _note_duplicates) and appends one
baseline-duplicate-key warning per duplicate key (:273-276), in the same
warning shape as its neighbours. Measured the same day: 46 committed keys and 95
local keys, all unique - the hook adds zero warnings to this checkout and
last-wins semantics are unchanged.

## 2026-12-15 - rotate the friction ledger (open)

<!-- kb id=2026-12-15T0120-rot8 class=plan source=project/ratchet_hardening_plan_2026-12-15.md -->

[PLAN] Rotation/split is the replacement instrument for the size bound the
exemption removed. Open questions, no design: where the rotation boundary sits,
whether the tail moves under archive/ or to a dated sibling, and who triggers it
- an agent-visible threshold in report_friction, or a housekeeping pass. Until
this lands friction.jsonl has no size bound at all; that cost was accepted
knowingly. Expires when the rotation follow-up lands.

## 2026-12-17 - split project/PRIORITIES.md (open)

<!-- kb id=2026-12-17T0000-prio class=plan source=project/ratchet_hardening_plan_2026-12-15.md -->

[PLAN] Operator ruling 2026-12-17 leaves project/PRIORITIES.md declared over its
ceiling: measured 144173 bytes against a 141690 ceiling, carried as
"project/PRIORITIES.md": 144_173 in DECLARED_KB_OVERAGE in
tests/test_kb_size_ratchet.py, on a map that expires 2027-03-31. The split is
deferred, so this section records what it must do when it lands. A split moves
the older sections out to a dated sibling under project/archive/ (the pattern
already negated at .gitignore:518), leaves the live file at or under its ceiling
with a pointer line to the sibling, and re-records the ceiling in
scripts/kb_size_baseline.json at the new measured size - at which point the
DECLARED_KB_OVERAGE entry is deleted, because the debt will be paid.

## 2026-12-17 - gitignored 95 KB files carry tracked ceilings (open)

<!-- kb id=2026-12-17T2340-bigk class=plan source=project/ratchet_hardening_plan_2026-12-15.md -->

[PLAN] About 95 KB files (~3.5 MB, e.g. personal/lessons_learned_archive_2026-10-29.md
at 569256 B and personal/task_tracker_archive_2026-10-29.md at 522853 B) are
gitignored (.gitignore:286 .thoughtmachine/knowledge/project/**/*.md, :288
.thoughtmachine/knowledge/archive/, :316 .thoughtmachine/knowledge/personal/*) and
untracked, so their ceilings now live in the tracked baseline
(scripts/kb_size_baseline.json) while no clone has the files: the number is shared,
the content is not, and a fresh checkout can only report those entries absent. Per
file the decision is one of three - commit it (a negation line in .gitignore plus the
commit, in the same change), archive it out of the measured corpus, or delete it -
and nothing else closes the gap, because a ceiling on a file no one else can read
bounds nothing. Open until every such path is decided.
