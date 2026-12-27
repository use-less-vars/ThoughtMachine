# Design: the four-tier knowledge base

> **Status:** SPEC + SKELETON IMPLEMENTED, tier-3 migration NOT EXECUTED (see section 9).
> **Author:** housekeeping dispatch 037.
> **Source:** the engineer's 5-step brief, relayed from Infra 68.

---

## 1. The problem this fixes

The knowledge base has grown to roughly 100k tokens of append-only logs. Nothing in
the tree states which file is current truth, which is history, and which is scratch.
Nothing expires. Nothing is checked for whether a document still matches the code it
describes.

The only automated check that exists today is sha256 drift over 10 files:
`scripts/check_kb_staleness.sh`. It recomputes a content digest per manifest entry and
fails when the digest moved. It does not know what a document claims, it does not know
what it points at, and it has no notion of a document going out of date on its own.

The result is the failure mode this design addresses: a reader cannot tell a
load-bearing rule from a three-month-old log line, and a writer has no rule for where
the next fact goes except "append".

---

## 2. Four tiers

Every document in the knowledge base belongs to exactly one tier. The tier decides its
lifetime, who may write it, and whether writing it produces a record.

| Tier | Lifetime | Writable by | Leaves a log entry | Example |
|---|---|---|---|---|
| **T0 LOG** | append-only, never edited, grows forever, archived by year | anyone, append only | n/a (it *is* the log) | `project/LOG.md`, `project/status.md` |
| **T1 CANONICAL** | current truth, edited in place, must be re-verified | the tier owner | yes, every edit | `project/RULES.md`, `docs/CONTRACTS.md` |
| **T2 WORKING** | task-scoped; dies when the task dies | the dispatcher that opened it | on open and on close | `project/*_ticket.md`, `project/*_design.md` |
| **T3 SCRATCH** | disposable, auto-expires after 14 days | anyone | no | uncommitted notes, throwaway renders |

A T2 document is born with a `verified_against` list of code paths and is STALE the
moment one of those files changes in git. It also carries a hard expiry date, so a
forgotten T2 cannot live forever just because nobody touched the code it describes.

Nothing in T3 may be the only home of a fact. T3 exists so that working material has
somewhere to go that is not a canonical file and not the log.

**The tier is declared in the file's own front-matter, not in a central registry.**
That is the deliberate inversion. A central registry is a second place that has to be
edited correctly every time a file is added, moved, retired or renamed, and it rots
exactly the way the prose rots: silently, and in the direction of claiming things that
are no longer true. Front-matter travels with the file. It cannot disagree with the
file's location, because it is inside it.

---

## 3. Front-matter schema

The normative list is executable, not prose: `tools/kb_schema.py` is the one schema.
`parse_front_matter` reads the block, `validate` says what is malformed, and `staleness`
turns the claims into a verdict. Both the tool layer and the audit layer import that
module, so this section cannot drift from the code. The keys, one line each:

* `tier` -- 0, 1, 2 or 3; the only thing that decides which rules apply.
* `title` -- the document's own name, for a reader who arrived by file path.
* `owner` -- who re-verifies it.
* `last_verified` -- the date the claims were last checked.
* `verified_against` -- code or document paths; a T2 doc goes STALE when any changes.
* `expires_when` -- a hard date, or the literal `never` (a T0 log never expires).
* `last_verified_at` (optional) -- a full ISO-8601 instant (e.g. `2026-12-27T17:25:49+01:00`); it sharpens the git bound below the day, so a re-verification no longer measures STALE because of a commit earlier the same day.

`created` is also read, as the fallback date for the tier-3 age report.

Two rules follow from the schema, and they are the whole enforcement model:

1. **STALE is a state, not an accusation.** A T2 document whose `verified_against`
   entries changed in git after `last_verified` is STALE. It is not wrong. Nobody has
   proved it wrong. It has simply stopped being checked, and the reader is told so
   instead of being told nothing.
2. **EXPIRED is a deadline, not a warning.** A document past `expires_when` is EXPIRED
   and must be re-verified (bumping `last_verified`) or deleted. An expired document is
   not allowed to stay in place unremarked.

T0 uses `expires_when: never`, because a log that expires is not a log.

---

## 4. The mandatory tree

Eight names, each with one job, and each mapped to where it actually lives today.

| Name | Job | Implemented as |
|---|---|---|
| `ORIENTATION.md` | the map; everything links from here | `project/ORIENTATION.md` |
| `RULES.md` | read-on-entry rules and stop conditions | `project/RULES.md` |
| `LORE.md` | why the machinery is weird | `project/LORE.md` |
| `LOG.md` | the append-only T0 log | `project/LOG.md` |
| `CONTRACTS.md` | the invariant ledger (claim ledger, not the body) | `project/CONTRACTS.md` |
| `DISPATCH/` | per-dispatch task folders | `project/DISPATCH/` |
| `TRASH/` | retired docs, kept only so links do not 404 | `project/TRASH/` |
| `PRIVATE/` | never committed, never quoted | `project/PRIVATE/` |

`project/CONTRACTS.md` is a **thin claim ledger that points at the body**. The body
already exists and is not moved: `docs/CONTRACTS.md` (565 lines, invariant -> code site
-> test) and `docs/GUARANTEES.md` (52 lines, evidence bands). The new file states the
claims and cites those two. **Do not duplicate the body here.** Two copies of an
invariant ledger is the second-site bug that the current `project/KB_MAP.md` exists to
forbid.

### Why everything lives under `project/` and not at the knowledge root

This is a MEASURED constraint, not a preference. `tools/knowledge_base.py` (1717 lines)
discovers domains from the hardcoded `DOMAINS` dict at :204-212 (6 entries), plus custom
domains probed one level deep at :661-662 and listed at :741-747. Only the
subdirectories `project/` and `personal/` are walked, non-recursively, `.md` only.
`_initialize_kb` creates only those two (:684).

Consequence: a `TRASH/` or `DISPATCH/` directory placed at the knowledge **root** is
invisible to `KB list` by construction. It would work, and nobody would see it. So the
five files live under `project/`, where `KB list` shows them as custom domains, and the
three directories live under `project/` too.

Second consequence, stated here as an open decision rather than papered over: the tool
does not read, strip or validate YAML front-matter at all. There is no `yaml` import in
:9-21. So section 3 is a convention enforced by `scripts/kb_audit.py`, not by the KB
tool. The alternative -- teach `knowledge_base.py` to walk the root -- is the cleaner
long-term fix and is deliberately NOT done in this change (section 10a).

**Naming trap:** `project/CONTRACTS.md` must not shadow `docs/CONTRACTS.md`. They are
different files with different jobs at different depths, and any tooling or link that
resolves "CONTRACTS.md" without a path is a bug.

---

## 5. Culture rule

**No secret information inside a workspace.** Everything in the workspace is
discoverable by anyone with read access to it, except the contents of `PRIVATE/`. If a
document must not be read, it does not belong in the workspace at all -- it belongs in a
system that is not this one.

This is not a security claim about the boundary. It is a rule about honesty inside it:
a knowledge base that contains material some of its readers may not see cannot be
reasoned about as a knowledge base, because every reader has to model what is missing.

---

## 6. Rot rules

1. **New fact** -> edit the T1 file that owns the claim, and append one T0 line saying
   what changed and why.
2. **Task starts** -> open a T2 document with `verified_against` listing the code paths
   the task's claims depend on.
3. **Task ends** -> promote the durable part into a T1 file; the T2 is then allowed to
   go stale. Promotion is the step that is skipped, so it is written as a step.
4. **Anything past `expires_when`** -> re-verify it and bump `last_verified`, or delete
   it. Not "leave it and hope".
5. **Nothing is ever appended to a file that already said the opposite.** If the fact
   changed, edit the claim. A log may record the reversal; the canonical file may not
   contain both versions and leave the reader to pick.
6. **Retired documents move to `TRASH/`,** and the inbound link is rewritten to say so,
   rather than deleted, so a stale bookmark lands on an explanation instead of a 404.

---

## 7. Enforcement: `scripts/kb_audit.py`

The audit produces four reports:

1. **Stale T2** -- `verified_against` paths with git changes newer than `last_verified`.
2. **Expired docs** -- anything past `expires_when`.
3. **Orphans** -- documents not reachable by link from `ORIENTATION.md` or `LOG.md`.
4. **T3 older than 14 days.**

It reuses the sha256 digest idea from `scripts/check_kb_staleness.sh` but does not
modify that script. Stated plainly so nobody over-reads this section:
`scripts/check_kb_staleness.sh` (223 lines) does per-entry digest drift only -- its :13
deliberately abolished mtime staleness ("WHY CONTENT AND NOT MTIME") -- and it has no
link graph, no expiry and no TTL. There is no TTL anywhere in the repo today.
`kb_audit.py` is the first such check.

**Size ratchet.** A threshold would fail on day one -- every file is already too
big -- so the audit ratchets instead: `scripts/kb_size_baseline.json` freezes the byte
size each `.md` has today as a ceiling, and only growth is a finding. Two things fail
the audit under `--strict`: a baselined file that grew past its ceiling (unless it is
exempt by class in `APPEND_ONLY_JOURNALS`, or still inside a declared overage in
`DECLARED_KB_OVERAGE` before `DECLARED_KB_OVERAGE_UNTIL`), and a `.md`
with no entry that is over the admission limit (`KB_MAX_NEW_FILE_BYTES`, 64 KiB, in
`tools/kb_size_ratchet.py`; a baseline that records its own `free_bytes` keeps that
smaller limit across re-records). Shrinking a file, deleting one, and adding a small
new one are advisories only. Re-record with `--ratchet-record`: it adopts new files
and HOLDS every existing ceiling -- it will not raise one unless you name the file
with `--ratchet-bless <path>` (or take every raise with `--ratchet-force`), and it
will not lower a slack one at all (that is `--ratchet-down <path>`); every held
ceiling, raise and refusal is printed, and a re-record that held or refused anything
exits non-zero rather than reporting a clean run. That asymmetry is the point -- a
baseline that
raises itself is not a ratchet -- so the honest move is to split the file, not to
bless it. A baseline WRITE issued from a linked worktree is refused -- the baseline
is one file shared by every checkout, so record, lower and split run from the primary
checkout -- while reads (a plain audit, `--json`) are fine in a lane.

---

## 8. Reconciliation: the eight new names against files that already exist

| New name | Existing file that already plays this role | Measured | Verdict |
|---|---|---|---|
| `ORIENTATION.md` | `project/MAIN_ONBOARDING.md` (211 lines, tiered R1-R44 reading index) + `project/INFRA_ONBOARDING.md` (224 lines, infra variant) + `project/KB_MAP.md` (52 lines, 25-row content-class->home table, zero markdown links, all bare backtick paths) | three files, none of them a single entry point | `ORIENTATION.md` is the new single entry; the two onboarding files stay as the tiered reading lists it links to |
| `RULES.md` | `project/MANDATORY_STOP.md` (47 lines) + `project/ORCHESTRATOR_GUIDE.md` (346 lines) | rules split across a stop list and a seat manual | `RULES.md` is the read-on-entry surface; the two existing files remain the depth behind it |
| `LORE.md` | `personal/lessons_learned.md` (the single canonical lessons copy, tracked in git) | EXISTS; the former `project/` copy is folded into it verbatim and deleted 2026-12-12 | `LORE.md` is the curated "why is this weird"; `lessons_learned.md` stays as the event ledger it already is |
| `LOG.md` | `project/status.md` (316 lines, append-per-generation) | one append-only file, already in the shape of a log | `LOG.md` is the T0 log; `status.md` continues as its longest-standing section |
| `CONTRACTS.md` | `docs/CONTRACTS.md` (565 lines) + `docs/GUARANTEES.md` (52 lines) | body already exists at full depth | new file is a claim ledger pointing at the body; the body is not duplicated |
| `DISPATCH/` | new | empty but for a README | new directory |
| `TRASH/` | new | overlaps the pre-existing `_archive/` graveyard | new directory; the overlap is an open decision (section 10c) |
| `PRIVATE/` | new | nothing equivalent exists | new directory |

### Measured discoverability

`project/KB_MAP.md` and `project/MAIN_ONBOARDING.md` anchor 5 of the 12 top-level docs
measured. Unanchored -- invisible to any map -- are `ORCHESTRATOR_GUIDE.md`,
`HANDOFF.md`, `tool_categories.md`, `docs/CONTRACTS.md`, `docs/GUARANTEES.md` and
`docs/ONBOARDING.md`. `project/MAIN_ONBOARDING.md` itself is named nowhere but its own
heading. Six of twelve files, including the invariant ledger that the whole contract
gate is built on, are reachable only by someone who already knows they exist. That is
the rot this paradigm is meant to stop.

---

## 9. What was NOT executed, and why

The brief said, as step 3: move `lessons_learned.md` / `bugs_and_fixes.md` into
`TRASH/` and start fresh; do not migrate 100k tokens of old logs.

**NOT DONE, deliberately**, for three measured reasons:

1. **The move would be data loss.** `personal/` is gitignored entirely (`.gitignore:98`),
   and 52 of the 81 on-disk `project/*.md` files are gitignored by
   negation-omission: `.gitignore:257` ignores
   `.thoughtmachine/knowledge/project/**/*.md`, and only 28 `!` negations re-include the
   29 tracked files. Moving those files into `TRASH/` would move the only copy into an
   unversioned directory. The content would survive on disk and vanish from every clone.
2. **`_archive/` already exists** as a graveyard. Adding a second one duplicates a
   concept before the first has been used.
3. **The operator was away from the keyboard** for this dispatch and could not restore
   anything that was moved wrongly.

So `TRASH/` is scaffolded, **EMPTY ON PURPOSE**, and kept in the tree by a `.gitkeep` (an empty directory cannot be tracked). The rule its README used to state lives in [`project/ORIENTATION.md`](../.thoughtmachine/knowledge/project/ORIENTATION.md) section 6 and in section 6.6 above; the placeholder README was deleted because it duplicated `project/DISPATCH/README.md`'s basename.
Legacy files stay where they are and are linked from `ORIENTATION.md`, so the orphan
rule in section 7 does not flag the inherited pile -- the pile is known, and marking it
known is deliberate.

### The migration, written down and gated

Ordered procedure, gated on committing `personal/` first:

1. Add `!` negations for every legacy file worth keeping, and commit them.
2. *Then* move `bugs_and_fixes.md` and both `lessons_learned.md` into `project/TRASH/`
   in one commit.
3. Rewrite inbound links.
4. Re-run `scripts/kb_audit.py`.

Until step 1 is done, step 2 is a data-loss bug, not a cleanup.

---

## 10. Open decisions

**(a)** Teach `knowledge_base.py` to walk the KB root so the tree can be flat --
yes, eventually. It also needs to strip front-matter before returning content, or every
`KB show` will print a YAML block instead of prose.

**(b)** `manifest.yaml` in the knowledge root (373 lines) is read by **nothing** (repo-wide
grep: zero hits) and is gitignored. The real manifest is section 2 of
`project/HANDOFF.md`, parsed by `scripts/lib/kb_manifest.sh:7` and consumed by
`scripts/gen_handoff.py:49-60` (10 hardcoded path+prose pairs). Decide whether to delete
`manifest.yaml` or wire it. Leaving it in place is the worst of the three: a file that
looks authoritative and is read by no code.

**(c)** Whether `project/TRASH/` or the older `_archive/` becomes THE graveyard. Two
graveyards is the duplicate-concept bug arriving on schedule.

**(d)** Whether `last_verified` is bumped by hand or by a script. Hand-bumping is
disciplined until it is forgotten; a script needs a rule for "verified how".

---

## 11. What can break

Honest list, in order of likelihood:

- **Adding new `.md` files under `knowledge/` currently fails nothing.** That is the
  problem, not the reassurance: a new document is invisible until something names it.
- A file starts mattering only if (a) it is added to `gen_handoff.py`'s `MANIFEST`,
  which makes `tests/test_onboarding_bundle_contract.py:252
  test_checked_in_handoff_matches_fresh_generation` fail until `project/HANDOFF.md` is
  regenerated, or (b) it is listed in the staleness manifest, in which case editing it
  fails `scripts/check_kb_staleness.sh --check` in CI
  (`.github/workflows/python-version-matrix.yml:171-172`) until `--update` re-records
  its sha256.
- **Neither was triggered by this change.** This dispatch adds files and documents a
  convention; it does not enter the staleness manifest, does not enter `MANIFEST`, and
  does not touch `project/HANDOFF.md`.

---

## 12. The tool layer vs the audit layer

There are two consumers of the paradigm and they must not merge. One advises an agent
while it works; the other has to be able to fail a build. The moment either grows its own
copy of the schema, they start disagreeing about what STALE means, and the reader is back
to trusting whichever wording they happened to see.

| Layer | Runs | Shape | Job |
|---|---|---|---|
| `tools/knowledge_base.py` (`KnowledgeBaseTool`) | where the agent runs, in band | advisory, read-mostly | `health`, the tree view and per-document badges: tells a reader what it is looking at |
| `scripts/kb_audit.py` | out of band, manual: nothing invokes it yet | authoritative when run -- exit codes, no build gate | stale / expired / orphan / old-scratch reports; exits non-zero under `--strict`, but fails no build today |
| `tools/kb_schema.py` | imported by both | the schema itself | `parse_front_matter`, `validate`, `staleness` -- the one definition both agree on |

**Not wired yet:** nothing invokes the audit in CI today -- it is a script a human runs by hand, and wiring it as-is would go red on day one (its first run on this tree reports 2 orphans), so the authoritative layer above is intent, not a deployed gate.

The audit is not a mode of the tool and does not become one: it is a separate CLI with
the audits the tool does not have (orphans, expiries, TTL, exit codes). Sharing
`tools/kb_schema.py` is the only coupling allowed.

Job reports are NOT KB content. They live in the job registry; neither layer reads them
and nothing here should be merged into them.

## Known debt — the catch-all plus negation list (Pre-V3 housekeeping)

Owner: Agent 1 (housekeeping). Status: OPEN, deliberately deferred. Fix target: V3.

`.gitignore` ignores two directories wholesale and re-includes named files one by
one: `docs/*`, and `.thoughtmachine/knowledge/project/**/*.md`. Every file meant to
ship therefore needs its own `!` negation line, and the list has grown to one line
plus a paragraph of justification per file.

Consequences, all measured on 2026-12-12:

- A new public document is silently unversioned until someone remembers the line.
  `docs/mac_first_run.md` was written, then refused by `git add` ("paths are
  ignored by one of your .gitignore files"); `git status` never mentioned it, and
  without the negation it would have been gone on the next clone while the tracked
  documents citing it survived. The Mac campaign ledger had the same shape.
- A name in a document is not evidence that a file exists. `KB_MAP.md` names homes
  that are absent from the repository, and `scripts/kb_size_baseline.json` pins
  ceilings for files nobody has (`current_map.md` 7771, `machine_model.md` 9089,
  `d1_permission_lifecycle_recon.md` 5574). Under `tools/kb_size_ratchet.py` an
  absent file is an advisory, so the absence is reported and never fixed.
- The list is not checkable. No test goes red when a document names a path that is
  ignored or missing, so both failure modes above are found by reading, not by the
  gate.
- The pattern has been carried a long way: `.gitignore` holds 125 `!docs/...`
  negation lines, one per shipping docs file. The size ceilings are likewise a
  shrug rather than a limit — `project/PRIORITIES.md` is pinned at 141690 bytes and
  `project/operator_observations.md` at 156114. Lowering them is deferred with the
  rest of this section (operator ruling: after the Mac campaign).

Direction if this is ever fixed: invert the default for the two directories that
are genuinely public, and enumerate what is EXCLUDED instead. An exclusion list of
audit, scratch and internal files is short and stable; an inclusion list only grows,
and every entry has to carry its own justification. Until then the rule stands: the
negation line is part of shipping a document, not an afterthought.

Delete this section when the inversion lands, or when a check exists that goes red
on a path named in `KB_MAP.md` or pinned in `kb_size_baseline.json` that has no file
behind it.
