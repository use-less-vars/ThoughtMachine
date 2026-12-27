---
tier: 2
title: KB entry schema v2 - typed, supersedable, budget-enforced entries
owner: infra
last_verified: 2026-12-27
last_verified_at: 2026-12-27T23:45:45Z
verified_against: [tools/knowledge_base.py, tools/kb_schema.py, tools/kb_size_ratchet.py, scripts/kb_audit.py, docs/architecture/kb-resource-manifest.md]
verified_blobs: [tools/knowledge_base.py=55713b81d1173666ccf28365b2f0a34e360881f7, tools/kb_schema.py=f284be22593dea08236f0f7c2532e6e140792e73, tools/kb_size_ratchet.py=bfa734d9c7f9b60b6efb8bc47cbfadd74fa3e487, scripts/kb_audit.py=2b7e935a231c525aff03bc06dbdb3be6770e25ef, docs/architecture/kb-resource-manifest.md=c74356c63a9dcb62c5fedb2d79a6f3d9140127fe]
expires_when: 2027-03-12
---

# KB entry schema v2

## Status: what the code obeys today

[MEASURED 2026-12-26] Citations here name a symbol (`module.py::symbol`), never a line number: a line range rots on the next refactor, a symbol name is grep-able. Where a sentence points at a KB document, it quotes the text instead of a line.

**Thirteen rows stand in the F table; one of them is enforced today (E2's evidence half, shared with B2).** Three real behaviours exist, and all are narrower than they look:

- `tools/kb_schema.py::validate` checks value *shapes* only - `tier` in 0-3, `last_verified` a date, `verified_against` a list, `expires_when` a date or `never`. It requires no key, so `{}` validates, and unknown keys pass silently.
- `tools/knowledge_base.py::_mode_append` refuses an append only when the file's *existing* front matter fails `validate` - the refusal returns before the write - and skips the check entirely when the file has no front matter (`legacy_no_meta`, which prints the hint).
- `tools/knowledge_base.py::_require_evidence_class` refuses an entry that names no evidence class: `tools/kb_schema.py::parse_evidence_tag` reads a line-opening `[CLASS]` token against the closed five `tools/kb_schema.py::EVIDENCE_CLASSES`, and the refusal lands at append, update and `create_domain` before any byte is written. `TM_KB_EVIDENCE_OFF` in the environment is the escape hatch; `report_friction`, `archive` and `verify` are exempt. Gate: `tests/test_kb_evidence_gate.py`.

Two optional front-matter keys sit beside the shapes above and are read by the staleness bound:

- `last_verified_at` (optional) - a full ISO-8601 instant such as `2026-12-27T19:58:00Z`, a trailing `Z` and a naive value both tolerated. When it is present it replaces `last_verified`'s date as the `--since=` bound `tools/kb_schema.py::staleness` hands `git log`, so the freshness bound is sub-day instead of a date; present and unparseable (a date-only string included) gives `("unknown", "unparseable last_verified_at: <value>")` with no git call. Absent, the bound is the date, byte for byte as before.

- `verified_blobs` (optional) - the content-addressed evidence (§I below): a list of `"<repo-relative path>=<blob sha>"` entries, one per watched path whose git BLOB sha was recorded when the claim was verified. A watched path WITH a blob entry is judged by the blob; one WITHOUT keeps the date bound above, so the two keys compose and neither is required. [MEASURED] `tools/kb_schema.py::validate` refuses a malformed value with `invalid verified_blobs: <error>` - the same wording `tools/kb_schema.py::staleness` reports as its `unknown` reason.

Everything else is aspiration:

- No write knows a ceiling exists. `tools/knowledge_base.py` never imports `tools/kb_size_ratchet` (grep -c: 0). The only size signal is a token warning fired *after* the write (the token-warning constant and the post-write check that fires it, both in `tools/knowledge_base.py`), so it notifies rather than gates.
- No entry id, no supersession link, no read-side hiding: `supersedes` and `include_superseded` return 0 matches in `tools/knowledge_base.py`, `tools/kb_schema.py` and `scripts/kb_audit.py`. `evidence` is deliberately not in that list: the class is real and gated (the bullet above).
- `_build_section_index` indexes `## ` only and excludes `### ` explicitly, so a sub-heading is invisible to read and summary.
- `scripts/kb_audit.py` exits 1 under `--strict` when the findings sum in `scripts/kb_audit.py::main` is non-zero (stale-or-1 + expired + orphans + old_scratch + duplicates + size_ratchet), and 2 when a check could not run.

The KB is already red, so every rule here lands as an **advisory first**. Measured here 2026-12-12: 39 docs, 3 orphans, 1 duplicate pair, 1/39 untiered, 3 over-ceiling files, 0 expired; `--strict` exits 1, and 2 without `--accept-unmeasured-staleness` because staleness needs `git` and there is none. A new hard failure would be indistinguishable from that backlog.

This file itself is recorded in `scripts/kb_size_baseline.json` (key `project/KB_SCHEMA_V2.md`) at its exact measured size, so the ceiling and the file are one number rather than two. The partial draft's 10,702 B entry is replaced rather than grandfathered: a ceiling recorded from a document that has since moved describes neither version. Left visible rather than trimmed away: a rule held up by prose is exactly the failure this document names, and the repair is the ratchet, not a shorter sentence.

## A. Entry format

One entry is one existing `## <YYYY-MM-DD> - <title>` block. The date prefix is load-bearing: `_KB_ENTRY_DATE_RE` parses it and `_mode_archive` moves only blocks whose heading carries a parseable ISO date. One metadata line follows the heading, then the body:

The heading is `## <YYYY-MM-DD> - <title>` at column 0, and it is the block boundary. It is written in this sentence and not in the block below, because a `## ` inside a fence is still a column-0 `## ` line to `_build_section_index` and to `_mode_archive`: both are line-based and fence-blind. Showing a heading must not index this spec into pieces - E3's rule, applied to the document that states it.

```text
- id: 6f1c0a3e-8b1d-4e2a-9c77-2f5d0a1b3c4d | evidence: MEASURED | supersedes: 0d9e4b2a-...
grep -c kb_size_ratchet tools/knowledge_base.py -> 0; the 25k-token warning
fires after the write.
```

- **E1** The metadata line is the first non-blank line after the heading, pipe-separated, and there is exactly one of them.
- **E2** It carries `id:` (uuid4), `evidence:` (one of the five classes of `tools/kb_schema.py::EVIDENCE_CLASSES`), and optionally `supersedes:`.
- **E3** No `### ` anywhere inside the entry. `_build_section_index` cannot see it, so a fact parked under a sub-heading is unreadable by section - which is why this is one metadata *line* and not a `### Metadata` block.

One worked example per class, with the artefact that would make each honest:

- `MEASURED` - body `pytest tests/test_kb_size_ratchet.py -q -> 12 passed`, or a `file:line`, or a command and its output. Re-runnable by the reader.
- `UNVERIFIED` - body `UI owner, 2026-12-12: "the UI renders tiers from the manifest block."` Named source, no artefact, no upgrade path except producing one. (The code's enum has no `TOLD`: an assertion whose only warrant is a named source is `UNVERIFIED`.)
- `INFERRED` - body `validate() requires no key and _mode_append gates on errors only when the meta block is non-empty, therefore an untagged file can grow without limit` - premises named and each independently checkable.
- `PLAN` - body `intent: refuse an append whose projected size exceeds the recorded ceiling (B1)`.

## B. Evidence classes

| Class | Warrant | Failure mode it exists to prevent |
|---|---|---|
| `MEASURED` | an artefact that can be re-run or re-read: command and output, test node, `file:line` | the confident paraphrase that has stopped matching the code |
| `INFERRED` | a conclusion from other entries, with the reasoning written down | a conclusion whose premises nobody can inspect |
| `PLAN` | intent, not yet true | a wish read as a description of the machine |
| `REFUTED` | an artefact that contradicts the claim, named | a refutation remembered but not evidenced |
| `UNVERIFIED` | recorded and not yet checked against anything; a source may be named | rumour laundered into consensus by repetition |

The closed set is the five of `tools/kb_schema.py::EVIDENCE_CLASSES` - `MEASURED`, `INFERRED`, `PLAN`, `REFUTED`, `UNVERIFIED` - and `parse_evidence_tag` accepts nothing else. There is no `TOLD` class: an assertion whose only warrant is a person's word enters as `UNVERIFIED`, with the source named in the body.

Hard rule: a class never moves up by editing the tag, only by adding the artefact. A mislabelled `MEASURED` is the most damaging thing that can enter this KB, because downstream agents treat it as ground truth and stop checking - one false `MEASURED` costs more than ten honest `TOLD`s. An untagged entry renders `UNCLASSIFIED` (B2) and is trusted as no more than an unverified assertion with a source named.

## C. Identity and supersession

`id:` is uuid4 and unique across the whole KB, not per file, because a successor may live in another file and resolution must span the tree.

**The ruling: status is DERIVED, never stored.** There is no `status: superseded` field. The successor carries `supersedes: <prior id>[, <id>]`; the reader derives the rest. Rationale: a stored status is a second source of truth, and keeping it true means rewriting the very entry you are preserving - that is how a history gets quietly falsified. A link is append-only; a status is a rewrite.

- **S1** Read semantics: `read` and `summary` hide superseded entries by default and print one line giving the count and the hidden ids. Opt-in returns them marked `[SUPERSEDED by <id>]`. Without that accounting the reported token counts lie.
- **S2** A `supersedes:` value that resolves to no entry is a **dangling reference**: reported, never repaired. This is the check that catches a distillation which dropped the original.
- **S3** Supersession forms a chain; a cycle and self-supersession are errors to report, never states to resolve silently - the reader shows both entries and says so.

Supersession is not deletion: nothing is removed; `_mode_archive` still moves whole date-stamped blocks.

## D. Budget enforcement

Ceilings are the per-file numbers in `scripts/kb_size_baseline.json` (163 entries, `free_bytes: 16384`).

- **B1** Append computes projected size (current bytes + separator + entry bytes) and **REFUSES** when it would exceed the target's recorded ceiling. The refusal names file, ceiling, projected size, overshoot and remedy (archive under `_archive/`, or distill under this schema). It belongs at the existing single seam - `tools/knowledge_base.py::_mode_append` - i.e. before the write. **NOT IMPLEMENTED**: the tool never imports the ratchet, so no write is refused for size today.
- **B2** Compatibility: pre-schema entries carry no id and no tag. They render `UNCLASSIFIED`, are never refused on read, and are migrated opportunistically when next touched. Cut-off **2027-06-30**: after it, a new entry without `evidence:` is refused. Refusing writes into untagged files would freeze the corpus exactly where it is worst.
- **B3** Relocation replaces distillation: when a file exceeds its recorded ceiling, `scripts/kb_split_md.py` moves its **oldest-first contiguous prefix** into a frozen archive under `_archive/` (split by BYTES, never by a date), writes exactly ONE pointer line (`build_pointer_line`, parsed only by `parse_pointer_line`, token `kb-relocated`), records it in the manifest under `pointer`, and reserves its bytes INSIDE `--target-bytes`, so the live file fits the ceiling, not ceiling+line. Compression is not an available remedy on this material, and no future seat should retry it: a distillation pilot on `personal/bugs_and_fixes.md` reached 100,404 -> 97,891 B, a 2.5% cut against a 35% reduction target (ceiling 65,336 B, still over by 32,555 B), and pass 2 of that pilot *grew* the file by 1,253 B because the per-entry identity/evidence line (`- id: <uuid4> | evidence: <CLASS>`) costs more than the wording it saves - prose distils at 15-19%, anchor-dense entries at 3%, and an index cannot be distilled at all. Only the WIRING is missing: `tools/kb_size_ratchet.py` computes the advice (`SPLIT_TOOL`, `_split_command`) and `kb_audit` prints that command, but nothing in the ratchet or `scripts/kb_audit.py` CALLS `scripts/kb_split_md.py`, and nothing yet requires a relocation.
- **B3a** Pointer validity is a two-sided condition: a pointer line is valid only while its archive (i) exists and (ii) is TRACKED. An archive that is unopenable or untracked means the relocated entries are unaccounted for, and that is a `kb_audit` finding; symmetrically, an archive that nothing points at is also a finding. The tracking half is not pedantry: a KB file with no `.gitignore` negation is invisible to `git status` and to every clone, which has now happened four times in this repo, and an archive a clone cannot see is not an archive.
- **B3b** Dates are read leniently and never gate a split: only 24 of 41 pilot headings match `^## \d{4}-\d{2}-\d{2}` (33 carry a date anywhere, 8 none), so `heading_split_point` (`scripts/kb_split_md.py`) takes the date from ANYWHERE in the heading, else FILE ORDER.

Defect settled: admission is 16,384 B for an unbaselined file at both seams - the audit's `DEFAULT_FREE_BYTES` (`scripts/kb_audit.py::DEFAULT_FREE_BYTES`) and the ratchet's `tools/kb_size_ratchet.py::KB_MAX_NEW_FILE_BYTES` - so a file recorded under the admission limit is never a finding for it.

Scale, [MEASURED 2026-12-26] `project/PRIORITIES.md` 144,151 B vs a 141,690 B ceiling (over); `project/development_guides.md` 72,721 vs 72,721; `project/operator_observations.md` 67,971 vs 67,971. Read from `scripts/kb_size_baseline.json` and the files' own byte counts, which agree.

## E. Machine-readable blocks

An entry may carry the W11 Resource Manifest. The UI renders tiers from it and must never regex English, so the block is a contract with exactly one parser:

```yaml
# w11-resource-manifest: v1
resources:
  - id: audit-log-reader
    tier: container
    image: ghcr.io/acme/audit-reader:1.4.2
    ports:
      - {host: 8081, container: 8080, protocol: tcp}
    permissions:
      level: read-only
      policy: refuse-unknown
  - id: gpu-trainer
    tier: host-sandboxed
    verdict: denied
    denial_reason: needs the host GPU, which no cage covers yet
```

`tier` is one of the closed three in `docs/architecture/kb-resource-manifest.md` §4.4 - `container`, `host-sandboxed`, `host-trusted` - and never `denied`: denial is a **verdict**, not a placement. `image` or `dockerfile`; `permissions` is the two-axis pair `{level, policy}`; `denial_reason` is required when `verdict` is `denied` and forbidden otherwise.

Two notes on that vocabulary. `permissions` stays the two-axis `{level, policy}` because it is a **subset** of the five-field decision struct of §11's precedent (`{level, policy, source, capped_by, decided_at}`); and the block version stays `v1`, because this section now adopts §4.4's vocabulary instead of adding a fourth tier to it.

Invalid, with the two errors the validator must emit:

```yaml
# w11-resource-manifest: v1
resources:
  - {id: x, tier: host-trusted, verdict: denied, image: img:1}
  - {id: y, tier: container, denial_reason: nope}
```

-> `resources[0].denial_reason: required when verdict is 'denied'` and `resources[1].denial_reason: forbidden unless verdict is 'denied'`. Two errors, not one: stopping at the first would hide the second.

**M1** Exactly one validator and one source of truth: the Pydantic model the Main Agent builds for two-axis permissions. The block is valid only if it validates against that model - a YAML block nothing validates is prose with extra steps. Consequences, all of them fail-closed: a missing required field is an ERROR, never a default; a parse failure surfaces as an error on read and is never silently skipped; the UI consumes the validated model and never parses KB markdown at runtime; the version tag is mandatory so a future schema change is detectable rather than silently misread. Seam: a manifest mode in `tools/kb_schema.py`, beside `validate`, never a second parser. Today no `denial_reason` string exists in any `.py` in the tree (grep -rl: 0 files).

**M2** The version tag moves when the vocabulary moves. Resolved against the shipped contract, which wins: `docs/architecture/kb-resource-manifest.md` §4.4 closes `sandbox_tier` at `container | host-sandboxed | host-trusted` and carries denial as a **verdict**, not a tier. This block used to add a fourth value, `denied`, and drop `host-trusted`; it now states that document's vocabulary unchanged - the closed three for `tier`, `verdict: denied` with a required `denial_reason` for denial - so there is one vocabulary for one field and the tag stays `v1`. The tag is still the detector: a later change to the enum, to `permissions`, or to the five-field decision struct behind it is a `v2` block, and a consumer that cannot tell which version it is reading has to treat the block as wrong.

## F. Enforcement table

`[MEASURED]` = a code path refuses or reports it today. `[PLAN]` = nothing stops it.

| Rule | Status today | Seam that enforces / must enforce it | Gate that proves it |
|---|---|---|---|
| E1 | `[PLAN]` | `_mode_append` composition; `_KB_ENTRY_DATE_RE` | `tests/test_kb_entry_format.py` |
| E2 | `[MEASURED]` for the `evidence:` half only; the `id:` and `supersedes:` halves are `[PLAN]` | `tools/knowledge_base.py::_require_evidence_class` via `tools/kb_schema.py::parse_evidence_tag` | `tests/test_kb_evidence_gate.py` |
| E3 | `[PLAN]` | `_build_section_index` states the constraint; nothing refuses it | `tests/test_kb_section_index.py` |
| S1 | `[PLAN]` | `_mode_read`, `_mode_summary` | `tests/test_kb_supersession.py` |
| S2 | `[PLAN]` | new `kb_audit` report, summed in `scripts/kb_audit.py::main` | `tests/test_kb_supersession.py` |
| S3 | `[PLAN]` | same report | `tests/test_kb_supersession.py` |
| B1 | `[PLAN]` | `tools/knowledge_base.py::_mode_append` consulting `tools/kb_size_ratchet.py::evaluate` | `tests/test_kb_append_refusal.py` |
| B2 | `[MEASURED]` for the refusal (the 2027-06-30 cut-off is a date no code reads) | `tools/knowledge_base.py::_require_evidence_class` - an entry with no class is refused at append, update and `create_domain`; an untagged pre-schema entry is never refused on read | `tests/test_kb_evidence_gate.py` |
| B3 | `[PLAN]` | `scripts/kb_split_md.py` does the split, the `live + archive == original` proof and the ONE pointer line inside `--target-bytes`; nothing calls it from the ratchet or `kb_audit` yet | `tests/test_kb_split_md.py::test_real_corpus_split_fits_its_recorded_ceiling` |
| B3a | `[PLAN]` | new `kb_audit` report: the pointer's archive exists and is tracked, and every archive is pointed at | `tests/test_kb_relocation_pointer.py` |
| B3b | `[PLAN]` | `scripts/kb_split_md.py` heading-date read: date from anywhere in the heading, file order when absent | `tests/test_kb_heading_date_extraction.py` |
| M1 | `[PLAN]` | `tools/kb_schema.py` manifest mode + the permission model | `tests/test_kb_resource_manifest.py` |
| M2 | `[PLAN]` | the same seam; the version tag is the detector | `tests/test_kb_resource_manifest.py` |

Of the gate files named in the table, only `tests/test_kb_size_ratchet.py` and the B3 node exist. The one `[MEASURED]` row has its own gate, `tests/test_kb_evidence_gate.py`, which is not a table name because it was written for the seam.

Doctrine: every new check lands as an **advisory** first, because `--strict` already exits 1 and a new hard failure cannot be told apart from the backlog. Every gate above must run against the **real corpus**, not a `tmp_path` fixture - a fixture-only guard is precisely what failed in this area (see `tests/test_kb_size_ratchet.py`, which now measures the real KB).

## G. This document's own lifecycle

Tier 2, `expires_when: 2027-03-12` (about 90 days): a spec that outlives its own truthfulness is worse than no spec. `verified_against` names the five files whose change invalidates it. When a `[PLAN]` row becomes enforced, update `last_verified`, rewrite that row's seam, and add its gate. When no `[PLAN]` row remains, retier to 1 and delete the status section: a fully enforced spec is reference, not proposal.

**Blessing / expiry: this document is blessed at its measured size, and that blessing is a deletion condition.** While the rules in §F are prose, this file has to exist to state them; the moment they land as real tests, every `[PLAN]` row above is replaced by a pointer to its gate - `tests/test_kb_append_refusal.py::...`, not a paragraph *about* `test_kb_append_refusal.py` - and the document shrinks by the argument it no longer has to make. The front matter's `expires_when: 2027-03-12` forces that review: on that date each remaining `[PLAN]` row is either enforced and cited, or the claim it makes is struck from the document, because a blessed plan that nobody promoted is a wish wearing a spec's authority. The size recorded in `scripts/kb_size_baseline.json` is the number this blessing was granted at; it may fall without a ruling, and it may only rise with a fresh one.

**2026-12-13 operator ruling: compression -> archival.** Granted on the pilot measurement above - 100,404 -> 97,891 B is -2.5% against a 35% target - so from this date the remedy for an over-ceiling file is relocation under B3, and no seat re-tries distillation without a fresh ruling.

## H. The alive KB: claims, versions, scopes

This proposal is stated here because its intended home is not on disk: `claim_ledger_design.md` is cited by `v3_roadmap.md` and `architecture_audit_2026-09.md`, and is absent from the tree (`INFRA_ONBOARDING.md`). [MEASURED]

Everything below is a PROPOSAL. [MEASURED] No claim id, no supersession link and no read-side hiding exist today: `supersedes` and `include_superseded` return 0 matches in `tools/knowledge_base.py`, `tools/kb_schema.py` and `scripts/kb_audit.py` (the bullet list under Status above); `evidence` is not in that list because the class gate exists; and `last_verified` is validated as a date shape only (`tools/kb_schema.py::validate`). K1-K9 add keys to the metadata line E2 already defines and add derived states; none is enforced, and none becomes a row in the F table above until it has a seam and a gate (see the doctrine under that table).

- [PLAN] **K1 Claim identity is the `id:`, never the address.** The `id:` of §C is the claim's identity: a claim moved between files keeps its id, because resolution spans the tree (C above) while `file:line` is a cache that drifts. A move is a byte-preserving relocation of the entry under the same id; one id appearing twice is a `kb_audit` finding - reported, never repaired, as S2 rules for a dangling link.

- [MEASURED] Position is the only identity the code has: `_build_section_index` keys sections by their `## ` heading text, and no metadata key beyond E2's is parsed anywhere (the bullet list under Status above).

- [PLAN] **K2 Revisions, supersession, refutation.** A claim has versions: the appended entry is immutable (tier 0, `ORIENTATION.md`) and a revision is a NEW entry whose `supersedes:` names the prior id - the link, its dangling check and its cycle check are S1-S3 and are not restated here. REFUTED is DERIVED, never stored (the §C ruling): a claim is refuted when a later entry carrying `refutes: <id>` names the artefact that contradicts it, and that entry is `MEASURED` class only, because §B forbids a class moving up by editing the tag.

- [PLAN] A refuted claim is kept, never deleted: deleting it destroys the record that the machine once asserted it. The refuting entry must name the command, test node or `file:line` that would have failed had the refutation been wrong.

- [PLAN] **K3 Concurrent edits are detected, not merged.** Every claim carries `rev:` (an integer, 1 on creation, monotonic per id); a write presents `expected_rev` and is REFUSED when the stored rev has moved, naming both revs. Last-write-wins is unusable on a file several seats append to: a claim silently overwritten cannot be recovered from the region that overwrote it.

- [INFERRED] The seam is the one B1 already names (`tools/knowledge_base.py::_mode_append`, before the write), because that pre-write gate is the only point where the append path can see the target's prior state.

- [PLAN] **K4 Freshness is a clock over artefacts, not a date typed by hand.** `verified_against` names concrete artefacts - source file, test node, script, command - and a claim goes STALE the moment any named artefact's bytes change; there is no second expiry a writer may set. `last_verified` survives only as the fallback for a claim whose `verified_against` resolves to nothing hashable, and it is then `TOLD`, not `MEASURED`.

- [MEASURED] Today `last_verified` is checked as a date and `verified_against` as a list (the first bullet of the Status list above), and this document's own expiring truth is a typed date, `expires_when: 2027-03-12`, over the five-file `verified_against` list named in §G - a date comparable to nothing.

- [MEASURED] That date is the fallback bound, not the only one: when the optional `last_verified_at` key is present `tools/kb_schema.py::staleness` passes its instant to `git log --since=` (a trailing `Z` and a naive value both parse), and a value that is present and names no ISO-8601 datetime returns `("unknown", "unparseable last_verified_at: <value>")` with no git call. `tools/kb_schema.py::validate` has no key whitelist, so the key passes it silently whether or not it parses. Gates: `tests/test_kb_schema.py::test_staleness_last_verified_at_is_the_git_bound`, `::test_staleness_last_verified_at_tolerates_zulu_and_naive`, `::test_staleness_unknown_when_last_verified_at_is_unparseable`.

- [PLAN] **K5 The current-truth query.** One query returns the live set: entries neither superseded (S1) nor refuted (K2), in the reader's scopes (K8), computed at read time from the links - no materialised "current" table, for the reason §C gives for deriving status. Superseded history is returned only on request (S1's opt-in) and every answer carries S1's count line, so an empty result cannot be read as a clean KB.

- [PLAN] **K6 Todo and calendar are projections of that one set.** A TODO view lists live claims carrying an open obligation (an owner, a state, or a `PLAN` intent not yet enforced); a calendar view answers "what expires when" from `expires_when`, from `last_verified`, and from each named artefact's last change. Both are queries, never exports: a stored projection is the second source of truth §C rejects for status.

- [PLAN] **K7 Agent exchange items are ledger items.** A cross-agent handoff is an entry of `kind: exchange` carrying the claim id, an owner and a state (`open | accepted | closed`), so a handoff is auditable, citable and supersedable exactly like any other claim. State changes are appended as new entries superseding the prior exchange entry - never edited in place.

- [MEASURED] No such item exists: E2's metadata line carries `id:`, `evidence:` and optionally `supersedes:` and nothing else (the E2 metadata line above), and `personal/handoffs.md` holds handoffs as dated `## ` snapshots (`personal/handoffs.md`, a tier 0 document) with no per-item id, owner or state field.

- [PLAN] **K8 Knowledge scopes.** Every claim declares `scope:` - `global` (true of the machine), `workspace` (true of one workspace), `session` (true for one session) - and a read returns the reader's scope plus the narrower claims it owns, never a narrower claim promoted silently into a wider one.

- [PLAN] Promotion is an explicit new entry in the wider scope whose `supersedes:` names the narrower id, with the narrow entry kept (K2). On session end, `session` claims are archived under B3's relocation rule, not deleted; a session claim still named by a surviving `supersedes:` link is a finding (S2's check, inverted).

- [INFERRED] The three scopes mirror the three audiences already named in `ORIENTATION.md` (history, current truth, task-scoped dispatch), so scope is a visibility axis orthogonal to the tier axis.

- [PLAN] **K9 Tie-back to the CDD truth discipline.** The ledger keeps the two tiers physically apart. Tier 0 is append-only history: nothing is edited or deleted, so every version, refutation and exchange state stays recoverable. Tier 1 is current truth: the live set of K5, edited in place only by superseding. [MEASURED] That split is the doctrine already stated at `ORIENTATION.md` - "Tier 0 is history: append, never edit. Tier 1 is current truth, edited in place."

- [MEASURED] So nothing here is enforced yet: `kb_schema.validate` still checks shapes only (the first bullet of the Status list above), twelve of the thirteen rows in the F table are unenforced (the F table above; E2's evidence half is the exception), and the code paths named in the Status list above have no notion of a claim id, a supersession or a conflict. Per the doctrine above, K1-K9 land advisory first.

- [INFERRED] Order of landing: K1 and K4 first, because an id that survives a move and a freshness clock derived from artefacts are the two facts every other rule here reads; K5's query and K6's views are then pure functions of them.

- [MEASURED] This section adds 6,888 B to a file blessed at 17,708 B, and the 2026-12-26 re-verification adds the rest; §G above admits a rise only with a fresh ruling, so the whole is provisional until the ceiling recorded in `scripts/kb_size_baseline.json` is blessed. §I below is the second such rise, recorded in that same entry; this file's own byte count is deliberately not quoted here, because a number written into this prose goes stale the next time the file is edited.

## I. Verified blobs: content-addressed freshness

[MEASURED 2026-12-27] `verified_blobs` is the optional front-matter key that records the git BLOB sha of each watched path, so a claim is judged against a HASH OF CONTENT instead of a clock. One entry is `"<repo-relative path>=<blob sha>"` - the LAST `=` splits, so a path may itself contain `=` - and the value is a list of them: the hand-rolled flat parser reads both the inline form `verified_blobs: [tools/kb_schema.py=<sha>, scripts/kb_audit.py=<sha>]` and the indented `- ` block form under a bare `verified_blobs:` key, and `render_front_matter` emits the inline form, with `verified_blobs` in `PRIORITY_KEYS` directly after `verified_against` so the two evidence keys render side by side.

[MEASURED] Both keys are declared and they answer different questions: `verified_against` names WHICH paths are claims, `verified_blobs` says WHAT CONTENT was verified for one of them. They compose rather than replace each other - a watched path WITH a blob entry is judged by its blob, one WITHOUT keeps the date bound of `last_verified`/`last_verified_at`, byte for byte as before - so a document that declares only `verified_against` measures exactly as it did before the key existed.

**WHY a blob sha, not a date or a commit.** [MEASURED 2026-12-27] A wall-clock bound does not survive a squash merge. Dev `576abc06` measures RED with five stale documents - `project/KB_SCHEMA_V2.md` among them, with `project/brief_design_2026-12-17.md`, `project/contract_kb_link_design_2026-12-16.md`, `project/kb_field_evaluation.md` and `project/product_decisions.md` - because the squash commit `4d8e5bcd` is stamped `2026-12-27T22:01:56Z`, later than the `last_verified_at` instants PR #902 had written: `git log --since=<instant>` sees the merge itself touching the watched files, so the re-verification is stale the moment it lands.

[INFERRED] A commit sha is no better evidence: amend, rebase and squash rewrite it for identical content, so it names a history rather than a fact about the file. [MEASURED] A blob sha hashes CONTENT and nothing else, which is what makes the same-commit case consistent - a commit that changes a watched file and re-verifies its watcher with the new blob sha is fresh AT that commit. Two habits follow, and they are the whole of the adoption cost: never record a commit sha as the evidence, and never record a wall-clock instant as the evidence; and a document must not watch itself, because its own edit moves its own blob and it could then never be fresh - so finalize the text of every watched document FIRST and write the watcher's blob shas LAST.

**The API** (`tools/kb_schema.py`). [MEASURED] `blob_sha(repo_root, path, *, rev=None, runner=None) -> str | None` runs `git rev-parse <rev|HEAD>:<path>` and returns the 40-hex blob sha lowercased, or `None` when it cannot be resolved (no git, a bad revision, a path absent at that revision). `parse_verified_blobs(meta) -> tuple[dict[str, str], list[str]]` is the tolerant parse: `({path: sha}, errors)`, whose error strings are the exact wording `validate` reports, so the message a writer sees and the reason the gate prints cannot drift apart. `validate` refuses a malformed value with `invalid verified_blobs: <error>` - a bare string, an entry with no `=`, a sha that is not 7-40 hex characters.

`staleness(meta, repo_root, *, runner=None, today=None, rev=None, self_path=None)` is the one measurement, and its order is the contract. [MEASURED] An explicit `expires_when` wins over everything; a document with neither `last_verified` nor `verified_against` is `unknown`; an unparseable `last_verified` is `unknown`; a present-but-unparseable `last_verified_at` stays `unknown` even when blobs are also declared, because a typo must be visible to the gate rather than silently skipped; a malformed `verified_blobs` is `unknown`, reason `invalid verified_blobs: <error>`. Only then is the watched set split into blob-covered and date-covered paths.

[MEASURED] A blob that moved is `stale`, reason `blob changed: <path> (recorded <short>, current <short>)`: the recorded sha is compared lowercased and only its first 12 hex characters are shown. A watched path git cannot resolve at the measured revision is `stale`, reason `watched path missing at <spec>: <path>` - fail closed, because a deleted file breaks the claim and `unknown` would let the deletion pass. Only the date-covered subset goes through the old `git log --since=... --name-only` call, and when that subset is empty the subprocess is not run at all. When both kinds fail the reasons are joined with `"; "`, and the self-reference note, when there is one, rides along at the end.

`self_path` is the document's own path. [MEASURED] A document that watches itself is dropped from the watched set and the exclusion is REPORTED, never silent: the reason gains the suffix `; ignored self-reference: <path>`, and a watcher whose only watched path is itself returns `("fresh", "ignored self-reference: <path>")`. No production caller passes `self_path` yet (`scripts/verify_kb_alive.py` does not name it); the parameter and its gates exist so a gate can name the exclusion rather than inherit a silent one.

**The gate, as it stands on dev** (PR #904, dev `fd327e64`). [MEASURED 2026-12-27] `scripts/verify_kb_alive.py --base REF` fails ONLY on GROWTH versus the base revision, which is what the five stale documents under WHY needed.

[MEASURED 2026-12-27] The same measurement is taken AT the base: `classify_at` reads each document's front matter out of the base blob (`_read_blob`) and calls `staleness(..., rev=<base sha>)`, so a stale document the base already carried prints `ADVISORY <key>: already stale at base, not growth (<reason>)` and is no finding; an unregistered document that is fresh now and was stale at base prints `debt paid: <key> is fresh now (was stale at base)`; and anything else that is stale - fresh at base, `unknown`, absent at base, or no base entry at all - FAILS with the reason prefixed `NEW since base: `. `--base` leaves the register alone: an expired `LEGACY_ALIVE_DOCS` entry still FAILS whatever the base says, and the twelve entries seeded 2026-12-22 all fall due `2027-01-10`. A base that cannot be resolved prints `BASE UNRESOLVED: <ref>` and falls back to the absolute check, in which every unregistered stale document is a finding. With a base measured the header prints `base      : <sha[:12]>` and `delta     : N new stale doc(s) versus base, M already stale at base`. `.github/workflows/contract-gate.yml` now also runs on `push` to `dev` - it used to be PR-only, which is why the dev-side red went unseen until the squash landed.

[INFERRED] The `rev=` parameter of `staleness` is the whole of the base side: head and base are one function measured twice, so the two verdicts cannot drift apart. Gates: `tests/test_kb_schema.py::test_verified_blobs_round_trip_and_priority_order`, `::test_staleness_matching_blob_is_fresh_though_git_log_says_changed`, `::test_staleness_blob_covered_doc_never_runs_git_log`, `::test_staleness_blob_mismatch_is_stale`, `::test_staleness_unresolvable_blob_is_stale_at_head_and_at_rev`, `::test_staleness_mixed_doc_keeps_the_date_path_for_unblobbed_paths`, `::test_staleness_reports_blob_and_date_reasons_together`, `::test_malformed_verified_blobs_is_unknown_and_invalid`, `::test_validate_refuses_a_bare_string_verified_blobs`, `::test_parse_verified_blobs_splits_on_the_last_equals_and_trims`, and `::test_verified_blobs_are_stable_across_a_squash_merge`, which needs a real `git` binary and skips where there is none. [MEASURED 2026-12-27] `pytest tests/test_kb_schema.py -q` -> 66 passed, 1 skipped on this tree (the sandbox has no `git` binary, and the one skip is the squash-merge test that says so).

**Who writes it: `mode=verify`.** [MEASURED 2026-12-27] The verify verb of `KnowledgeBaseTool` (`tools/knowledge_base.py::_mode_verify`) rebuilds `verified_blobs` from the `verified_against` list it is handed: for each entry it calls `kb_schema.blob_sha(ws_root, entry)` and records `"<entry>=<sha>"`, so re-verifying a claim also re-hashes it. The list is REBUILT, not merged, which prunes a recorded blob whose path is no longer verified; an entry whose sha cannot be resolved (no `git`, an uncommitted path) is left OUT rather than keeping its old sha - a hash nobody could measure must not stand as evidence - and when nothing resolves the key is dropped instead of written empty. The receipt names the split (`verified_blobs: N of M entries stamped`, plus `not blob-stamped (date-covered only): <paths>` when there are any), so a caller sees at once whether the stamp is content-addressed or date-only. Gates: `tests/test_kb_verify_verb.py::test_verify_stamps_verified_blobs_for_each_entry`, `::test_verify_drops_entries_it_cannot_hash_and_stays_date_covered`, `::test_verify_prunes_verified_blobs_entries_no_longer_verified_against`, `::test_verify_repairs_a_stale_recorded_blob_sha`, `::test_verify_removes_verified_blobs_when_nothing_resolves`.

[MEASURED 2026-12-27] The two blob-covered watchers that name `tools/knowledge_base.py` - `project/KB_SCHEMA_V2.md` and `project/kb_field_evaluation.md` - re-recorded its blob (`bbec9f35` -> `55713b81`) in the same change that gave the verb its stamping, and this document's own edit then forced `project/brief_design_2026-12-17.md` and `project/contract_kb_link_design_2026-12-16.md` to re-record ITS blob in the next commit: the ordering rule of this section, on real files.
