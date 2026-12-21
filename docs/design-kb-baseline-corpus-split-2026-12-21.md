# Design: KB size-baseline corpus split (tracked vs local-only) and the existence receipt

Status: design note for ruling. No code changes in this document.
Date: 2026-12-21.

Ordered by the operator ruling of 2026-12-21: split the size-baseline corpus into a
hard tracked corpus and an advisory local-only corpus, and add an existence receipt
for the tracked side. Every line below is tagged `[MEASURED]` (read out of this
worktree at HEAD) or `[PLAN]` (proposal, not yet true).

## 1. Problem

[MEASURED] `scripts/kb_size_baseline.json` holds ONE flat `files` map of 160
KB-root-relative byte ceilings (the map spans `scripts/kb_size_baseline.json:4-165`;
160 entries by count). By top directory: project 110, personal 24, archive 17,
_archive 7, plus friction.jsonl and tool_categories.md.
[MEASURED] In a fresh worktree of this branch only 65 of those 160 paths exist on
disk; 95 do not. Present: project 51, _archive 7, personal 5, friction.jsonl 1,
tool_categories.md 1. Absent: project 59, personal 19, archive 17. Under project/,
the split is 110 baselined, 51 present, 59 absent.
[MEASURED] The 95 absent are documents .gitignore keeps out of the repo: the
.thoughtmachine/knowledge/project/**/*.md rule sits at .gitignore:286 and only 41
project pages are re-included by `!` negations (.gitignore:304-676).
[MEASURED] The ratchet reads that whole class as advisory and never a finding: the
absent bucket is collected at `tools/kb_size_ratchet.py:626-630` and reported as ONE
advisory row at `tools/kb_size_ratchet.py:706-712`, and the class is documented as
advisory at `tools/kb_size_ratchet.py:15-17`. Re-recording CARRIES an absent entry
over at its ceiling by default; only --drop-absent deletes it.
[MEASURED] The guard runs in ONE direction only: every tracked, in-scope, non-archived
KB document must have a committed baseline entry
(`tests/test_kb_baseline_tracked_guard.py:213-223`, predicate at :160-176). Nothing
checks the reverse. A baselined entry whose file the repo does not ship is not a
failure anywhere today.
[PLAN] So one map asserts two different kinds of claim, and the reader cannot tell
them apart:
- a ceiling on a file the repo SHIPS -- checkable, and it must hold in every clone;
- a ceiling on a file only SOME checkouts have -- unfalsifiable in a fresh worktree,
  and 95 of 160 entries (59%) are in that class, so the advice is noise in every
  clone and buries the 65 entries that are real.

## 2. Proposed data model: two corpora

[PLAN] Replace the flat map with two top-level maps, same key/value shape as today:

    {
      "version": 2,
      "recorded_at": "...",
      "tracked":    { "<kb-relative key>": <int byte ceiling>, ... },
      "local_only": { "<kb-relative key>": <int byte ceiling>, ... },
      "free_bytes": 16384
    }

[PLAN] `tracked` (HARD corpus). Entries for documents the repo ships. Semantics: the
file MUST exist in the checkout -- absent is a FAILURE (section 3). The ceiling is
enforced as it is today: current > ceiling is a `grown` finding
(`tools/kb_size_ratchet.py:632`), current == ceiling passes, current < ceiling stays
the `shrunk` advisory (`tools/kb_size_ratchet.py:684-689`).
[PLAN] `local_only` (ADVISORY corpus). Entries for documents that exist in a
populated checkout or the operator's vault but are not shipped. Semantics unchanged
from today's absent class: missing on disk here is ONE advisory row carrying the
count plus per-path detail; the ceiling IS enforced when the file is present;
re-recording carries each entry over.
[PLAN] Membership is DATA, not a second file: one reader, one ceilings dict, keyed by
section. `is_measured` (`tools/kb_size_ratchet.py:170-186`) is untouched -- it is the
scope predicate the ratchet and the guard already share, and the split must not fork
it into two answers.

## 3. Existence receipt for the tracked corpus

[PLAN] For every `tracked` entry, the ratchet emits a `tracked-absent` FINDING when
the file is not on disk -- the same measurement as today, promoted from advisory to
finding. Coverage is the WHOLE tracked corpus, not only the 65 paths that happen to
exist now.
[PLAN] Rollout order is part of the design and is load-bearing:
1. The SPLIT lands first, as data only, adding no new failure -- a checkout can be
   re-classified without reddening.
2. The RECEIPT lands second, on the settled tracked set.
A receipt before the split would fire on the 95 local-only entries and redden every
worktree -- exactly the class the split exists to name and retire.
[PLAN] A red receipt means the corpus and the repo have DIVERGED: either a tracked
document disappeared without a corpus edit, or a path was added to the corpus as
tracked without being committed. The remedy is never to silence the receipt: commit
the file, or move the entry to `local_only` (or drop it) with a recorded reason.

## 4. Which document is in which corpus (needs a ruling)

[PLAN] First proposal -- take it as a proposal, not as a finding:
- `tracked`: what the repo ships TODAY. 65 entries: the 65 in-scope measured paths in
  HEAD under .thoughtmachine/knowledge (51 project, 7 _archive, 5 personal,
  friction.jsonl, tool_categories.md). The tracked corpus is then exactly what a
  clone can check, and the receipt is green by construction on day one.
- `local_only`: the remaining 95 entries (59 project, 19 personal, 17 archive) --
  every baselined path .gitignore keeps out of the repo.
[MEASURED] Examples proposed as `tracked` (repo paths, present at HEAD):
`.thoughtmachine/knowledge/project/MANDATORY_STOP.md`,
`.thoughtmachine/knowledge/project/architecture_invariants.md`,
`.thoughtmachine/knowledge/project/CONTRACTS.md`,
`.thoughtmachine/knowledge/project/security_architecture.md`,
`.thoughtmachine/knowledge/project/scope_and_import_model.md`,
`.thoughtmachine/knowledge/project/working_agreements.md`,
`.thoughtmachine/knowledge/tool_categories.md`.
[MEASURED] Examples proposed as `local_only` (absent here, not in the repo):
design_container_envelope.md, design_permission_bins_shape.md,
design_permission_model_intent_vs_domain.md, core.md, system_architecture.md,
machine_model.md, v3_blueprint.md, operator_notes.md, kb_upgrade_plan.md,
thoughtmachine_current_state.md, arc_c1_container_view_split.md.
[PLAN] The final list is a RULING, not a derivation: a path moves corpus only when the
operator says so, and a move in either direction is a one-line baseline edit with a
reason. The rule of thumb is only that "a clone must be able to check this ceiling"
is what earns `tracked`.

## 5. What this note does NOT do

[PLAN] No code: `tools/kb_size_ratchet.py`, its tests and
`tests/test_kb_baseline_tracked_guard.py` are untouched.
[PLAN] No baseline rewrite: `scripts/kb_size_baseline.json` keeps its 160 entries and
its single flat `files` map until the split is implemented.
[PLAN] No .gitignore change beyond the one negation that tracks THIS note, inserted
after `!docs/logging.md` (.gitignore:184) and after the `docs/*` catch-all
(.gitignore:160) that would otherwise ignore it.
[MEASURED] Not done here, and deliberately: 11 of the 51 tracked project pages have no
`!` negation and are tracked-while-ignored (KB_MAP.md, roadmap.md,
development_guides.md, ideas_and_brainstorming.md, v3_roadmap.md, among others). That
is a .gitignore question, not this note's.
