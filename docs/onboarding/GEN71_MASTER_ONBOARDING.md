---
title: Gen 71 Master Onboarding Snapshot
status: FROZEN SNAPSHOT
generation: 71
frozen_at_base: 2860dad4
branch: docs/gen71-onboarding
purpose: A frozen, evidence-tagged record of what generation 71 knew about this machine at base commit 2860dad4, including what it got wrong.
maintenance: none
snapshot_note: This is a snapshot, not a living wiki. It is not updated as the tree moves; see section 0.1.
---

## 0. How to read this document

### 0.1 The frozen contract

[MEASURED] `frozen_at_base: 2860dad4` names the one commit every cite in this file was read at, on branch `docs/gen71-onboarding`; no line number here was taken from another tree or another commit.
[MEASURED] Frozen means this file is not updated as the tree moves: no later generation maintains it, and a cite in it that no longer resolves is not a bug anyone is asked to fix.
[INFERRED] Precedence for a fact, highest first: code in the tree > `docs/ARCHITECTURE_SPINE.md`, the KB and `docs/CONTRACTS.md` > this snapshot > the generation handoff; where two levels disagree the higher one wins and this file is simply wrong, permanently, not pending an edit.
[MEASURED] A claim with no source named after it is a hypothesis, not knowledge (source: `docs/ARCHITECTURE_SPINE.md:7`), and a cite must be re-verified before it is relied on, because line numbers drift between commits and between worktrees (source: `docs/ARCHITECTURE_SPINE.md:9`).
[MEASURED] This file intentionally has NO row in the Spine's router table (`docs/ARCHITECTURE_SPINE.md:17-29`), which lists eleven authoritative documents and carries no onboarding snapshot of any generation.
[MEASURED] The Spine also contradicts the existence of a generation-named file: `docs/ARCHITECTURE_SPINE.md:37` says generation numbers belong in commit messages, not filenames, while the onboarding documents are named by generation (`docs/onboarding/GEN70_MASTER_ONBOARDING.md` and this file), and `docs/ARCHITECTURE_SPINE.md:35` already lists per-generation reports (`docs/GEN72_SESSION_REPORT.md`, `docs/gen79-tooling-handoff.md`, `docs/gen80-engineer-report.md`) as archive candidates; the contradiction is recorded here, not resolved.

### 0.2 The evidence tag legend

[MEASURED] Five classes and only five, a closed case-sensitive set declared at `tools/kb_schema.py:80-86`, read by the gate `_EVIDENCE_TAG_RE` at `tools/kb_schema.py:78-95`.
[MEASURED] MEASURED — a command was run and its output quoted, or a `file:line` was read; it commits you to having observed the thing on this tree.
[INFERRED] INFERRED — derived from something measured but not itself observed; it commits you to naming the measurement it was derived from.
[PLAN] PLAN — intent, not fact; it commits you to this being future work that may never happen.
[REFUTED] REFUTED — this repository measured the claim FALSE; the false belief stays written down, because a refutation that is not recorded gets re-invented (source: `docs/ARCHITECTURE_SPINE.md:7`).
[UNVERIFIED] UNVERIFIED — believed with no written source found; it commits you to treating the claim as a hypothesis.
[MEASURED] The tag must OPEN the line: uppercase, in square brackets, then one space or tab, then a non-space character — the regex assembles to `^\[(MEASURED|INFERRED|PLAN|REFUTED|UNVERIFIED)\][ \t]+\S` (`tools/kb_schema.py:92-95`); anywhere else — mid-sentence, in backticks, nothing after it — it names a class and classifies nothing (`tools/kb_schema.py:88-91`).
[REFUTED] There is no operator-ruled class: `[OPERATOR-RULED]` was never in the vocabulary, the closed set is the five above and is case-sensitive, and no claim line in this file uses it (`tools/kb_schema.py:78-86`).
[MEASURED] Untagged lines in this file are front matter, headings, and the §0.3 table rows only; they carry no factual claim.

### 0.3 The source map

[MEASURED] What each section was condensed from, and the living file to read instead once the snapshot is stale; no sizes are quoted, because a size is a fact about the tree and this file is frozen.

| § | Subject | Read instead when the claim is stale |
|---|---|---|
| 0 | How to read this document | `docs/ARCHITECTURE_SPINE.md`; `tools/kb_schema.py` |
| 1 | The router | `docs/ARCHITECTURE_SPINE.md` |
| 2 | What changed since generation 70 | `git log` at the base; `.thoughtmachine/knowledge/project/ARCHITECTURE_HANDOFF_GEN71.md` |
| 3 | Threat model, security boundary, invariants | `docs/SECURITY_BOUNDARY.md`, `docs/MACHINE_INVARIANTS_AND_LORE.md` |
| 4 | Incidents | `.thoughtmachine/knowledge/project/hall_of_fame.md`, `.thoughtmachine/knowledge/project/machine_history_and_vision.md` |
| 5 | State machines and the signal bus | `docs/design-machine-state-2026-12-10.md`, `docs/DESIGN_INNER_SIGNALLING.md` |
| 6 | The knowledge base, evidence gate and size ratchet | `docs/KB_POLICY.md`, `tools/kb_schema.py`, `tools/kb_size_ratchet.py`, `.thoughtmachine/knowledge/project/KB_MAP.md` |
| 7 | The resource arc | `docs/DESIGN_RESOURCES.md`, `.thoughtmachine/knowledge/project/resource_arc_contract.md` |
| 8 | Roadmap, residuals and known holes | `.thoughtmachine/knowledge/project/status.md`, `.thoughtmachine/knowledge/project/v3_roadmap.md` |
| 9 | User context | `.thoughtmachine/knowledge/project/HANDOFF.md` |
| 10 | Corrections appendix | the `[REFUTED]` lines in this file, and the code |

### 0.4 What this document is not

[INFERRED] It is not a living wiki: nothing updates it and no reader should edit it to stay current — the living files in §0.3 are the ones to fix.
[INFERRED] It is not a todo list: in-flight work appears here only where the fact of it changes what the next reader must know.
[MEASURED] It is not the generation handoff — the handoff carries judgment and voice, this file carries facts — and it is not a substitute for reading the code.
[MEASURED] Where this snapshot and the code disagree, the code is right and this file is wrong; §10 records the corrections this generation already found in its own earlier beliefs.

## 1. The router: what to read first

### 1.1 `docs/ARCHITECTURE_SPINE.md` is the authority document

[MEASURED] `docs/ARCHITECTURE_SPINE.md` is 177 lines and 19,954 bytes at `2860dad4`; it calls itself "The router for this machine's knowledge: which document is authoritative for what, which beliefs are measured, and which widely-held beliefs this repository has measured to be FALSE", and says it is "deliberately short", "not a tutorial and not a brain dump" (`docs/ARCHITECTURE_SPINE.md:3`).
[MEASURED] Its "one rule" is one paragraph at `docs/ARCHITECTURE_SPINE.md:7`: "A claim without a cite is a hypothesis, not knowledge"; the five-class legend follows there, is restated in this file at §0.2, and its closed set is declared at `tools/kb_schema.py:80-86`.
[MEASURED] It also carries the anti-duplication rule: deep material already exists and is linked in its §1, so a copy here would rot out of sync, and "every generation must resist rewriting this file from memory" (`docs/ARCHITECTURE_SPINE.md:5`).
[MEASURED] The router table at `docs/ARCHITECTURE_SPINE.md:17-29` is a header row, a separator and eleven rows, each pairing one question with one authoritative living source — among them `docs/MACHINE_INVARIANTS_AND_LORE.md` (what must I not break), `docs/onboarding/NEW_ENGINEER_HANDBOOK.md`, `docs/SECURITY_BOUNDARY.md` (the trust boundary), `docs/worktree-sop.md` (branch/PR loop), `.thoughtmachine/knowledge/project/KB_MAP.md` (KB navigation); the table itself is the list to follow.

### 1.2 The reading order, and what each layer is for

[INFERRED] Four layers in this order: the Spine, then the design doc for the thing you are about to touch, then the code, then the KB — stop at the first layer that answers the question.
[MEASURED] The Spine is FOR precedence: it fixes the tie-break as "when this file and a design doc disagree, the code wins, then this file, then the design doc" (`docs/ARCHITECTURE_SPINE.md:177`).
[MEASURED] The design docs are FOR intent — what a subsystem is supposed to do and why, including alternatives already rejected; they lie in `docs/` as fifteen `docs/DESIGN_*.md` files at this commit, plus the non-`DESIGN_` contracts listed at `docs/ARCHITECTURE_SPINE.md:33` (`docs/CONTRACTS.md`, `docs/CONTROL_PLANE.md`, `docs/W11_NORTH_STAR.md`).
[MEASURED] The code is FOR what actually happens, and it sits at the top of that precedence order, so a design doc that contradicts it is the document that is wrong (`docs/ARCHITECTURE_SPINE.md:177`).
[MEASURED] The KB is FOR memory and state — what the previous seat learned, what is in flight, what went wrong before — and it lies under `.thoughtmachine/knowledge/`, entered through `.thoughtmachine/knowledge/project/KB_MAP.md` (`docs/ARCHITECTURE_SPINE.md:29`).
[INFERRED] Read the KB last, not first: it carries the weakest evidence discipline and the most staleness, so its claims are hypotheses until something in the tree confirms them.

### 1.3 Living sources versus frozen ones

[MEASURED] LIVING, and fixed when found wrong: `docs/ARCHITECTURE_SPINE.md`, whose maintenance contract at `docs/ARCHITECTURE_SPINE.md:171-177` requires a class tag and a `file:line` on every entry and moves a refuted belief to `[REFUTED]` rather than deleting it; the `docs/DESIGN_*.md` docs and other `docs/` contracts; the KB pages under `.thoughtmachine/knowledge/`; and the code, which outranks all of them.
[MEASURED] FROZEN: this snapshot, `docs/onboarding/GEN71_MASTER_ONBOARDING.md`, and `docs/onboarding/GEN70_MASTER_ONBOARDING.md`. Neither is maintained, and a cite in either that no longer resolves is not a bug anyone is asked to fix.
[INFERRED] The test: a file that names its own base commit in its front matter and declines maintenance is frozen, while a file whose wrongness is a defect is living; when they disagree the living one wins and the frozen one is wrong permanently, not pending an edit.

### 1.4 The knowledge base, and how it differs from `docs/`

[INFERRED] The KB under `.thoughtmachine/knowledge/` is the machine's long-term memory — handoff state, status, vision, operator records, incidents, tickets and designs — written by the agents that ran here, not by a document owner.
[MEASURED] What separates it from `docs/` is git: most of `.thoughtmachine/knowledge/**` is ignored wholesale and only individually negated pages survive a clone. At `2860dad4` there are 64 `.md` files under `.thoughtmachine/knowledge/` and all 64 are tracked, against 111 top-level `.md` files in `docs/`.
[MEASURED] The wholesale ignores are `.gitignore:105` (`.thoughtmachine/knowledge/personal/`), `.gitignore:285` (`.thoughtmachine/knowledge/manifest.yaml`), `.gitignore:286` (`.thoughtmachine/knowledge/project/**/*.md`) and `.gitignore:288` (`.thoughtmachine/knowledge/archive/`).
[MEASURED] Re-inclusion is one hand-written line per page: 48 `!` negation lines under `.thoughtmachine/knowledge` in `.gitignore`, the first at `.gitignore:65` (`friction.jsonl`) and the last at `.gitignore:676`; 46 end in `.md`, and the Gen 48 block `.gitignore:304-309` is six negation lines under a comment at `.gitignore:297` that calls it "seven files".
[MEASURED] That is why the rule is load-bearing: a KB page written without its own negation line is never staged, never committed, and gone on the next clone while documents pointing at it survive (`.gitignore:337-340`).
[INFERRED] So the KB is not a private wiki but a small tracked set plus whatever a seat still has on disk.

### 1.5 Why the Spine exists at all

[MEASURED] The Spine records its own reason: `wc -c` over ten candidate files returned 264,191 B, and the "100 kB onboarding document" it was asked to write already exists at `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` (97,843 B), tracked and shipping; another would have been the tenth competing onboarding document, and "this spine exists instead of it" (`docs/ARCHITECTURE_SPINE.md:31`).
[INFERRED] That is the argument for a router: the material existed and nobody knew which of ten documents was authoritative, so the Spine answers the routing question and refuses the content question.
[MEASURED] The Spine also rules that "generation numbers belong in commit messages, not filenames" while GEN72, gen79 and gen80 coexist (`docs/ARCHITECTURE_SPINE.md:37`), and its router table names no onboarding snapshot.

### 1.6 Drift: re-verify a cite before relying on it

[MEASURED] Line numbers drift between commits and between worktrees: the Spine says so at `docs/ARCHITECTURE_SPINE.md:9`, and its own `[MEASURED]` line numbers were taken on dev tip `0210bb60`, not on this snapshot's base `2860dad4`.
[PLAN] Every cite in this snapshot was read at `2860dad4` and nowhere else; on a later commit, open the cited file and confirm the line before repeating the claim, and treat a cite that no longer resolves as expired, not as an error in the source.

## 2. What changed since generation 70

[MEASURED] The window runs from the Gen-70 snapshot's frozen_at_base `8f11716e` (`docs/onboarding/GEN70_MASTER_ONBOARDING.md:5`) to this snapshot's `2860dad4`: 2026-12-14 05:32 to 2026-12-19 01:54.
[MEASURED] The range holds 89 commits: 86 subjects end in a "(#NNN)" PR number, one is a merge (`3994a33b`), two are unnumbered direct commits (`19aad591` test(host_solver); `b2a025de` docs(kb) solver residuals).
[MEASURED] The log was read here with the read-only git tool, so the count, the SHAs, the dates and the subject lines are measured; what a subject CLAIMS is its author's word.
[MEASURED] A PR's effect is MEASURED below only where its artefact is readable in this tree at `2860dad4`; where only the subject names it, the line is INFERRED from that subject and says so.

### 2.1 The knowledge base became a governed system

[MEASURED] #690 left two artefacts that exist at `2860dad4`: `tools/kb_schema.py` (955 lines) and `.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md` (204 lines).
[MEASURED] The evidence classes are a closed, case-sensitive tuple: MEASURED, INFERRED, PLAN, REFUTED, UNVERIFIED (`tools/kb_schema.py:80-86`), and `:78-79` says `[measured]` "is not a class, it is a near-miss".
[MEASURED] A tag classifies only when it opens a line, closes in brackets and is followed by whitespace and real content (`tools/kb_schema.py:88-93`); in a sentence, in backticks, or with nothing behind it, it does not match.
[MEASURED] `kb_schema.validate` refuses a declared evidence value outside that tuple (`tools/kb_schema.py:308-313`), and `parse_evidence_tag` returns the first properly tagged line's class (`:319-328`).
[MEASURED] The write-side gate is `_require_evidence_class` (`tools/knowledge_base.py:1561`), called at `:1245`, `:1684` and `:1935`; `tests/test_kb_evidence_gate.py` is its test home.
[MEASURED] Not wired: `tools/knowledge_base.py:31` imports `kb_schema` only, never `kb_size_ratchet`, so no append is refused for size — the schema page says so of itself (`KB_SCHEMA_V2.md:80`) and its enforcement table marks every rule `[PLAN]` (`:130-142`).
[MEASURED] The ratchet is real code: `tools/kb_size_ratchet.py` (1006 lines), called from `scripts/kb_audit.py` and `scripts/kb_split_md.py`, with `tests/test_kb_size_ratchet.py` and `tests/test_kb_baseline_tracked_guard.py`.
[MEASURED] Its constants: `BASELINE_VERSION = 1` (`:62`), `KB_MAX_NEW_FILE_BYTES = 16384` (`:71`), `SPLIT_TOOL = "scripts/kb_split_md.py"` (`:75`), `APPEND_ONLY_JOURNALS = {"friction.jsonl"}` (`kb_size_ratchet.py:102-104`).
[MEASURED] The exemption is a dated IOU, not a raised ceiling: `DECLARED_KB_OVERAGE` holds one entry, "project/PRIORITIES.md": 144_173 (`tools/kb_size_ratchet.py:93-95`), expiring as a map on 2027-03-31 (`:107`).
[MEASURED] `:108` gives the reason — "A debt with no deadline is a baseline with extra steps." — and `:573-587` reports a live declaration as a `declared-overage` advisory, a finding once the date passes (#766's subject).
[MEASURED] #729's guard is a comment at `tools/kb_size_ratchet.py:788-789`: in a linked worktree the KB holds only what that worktree created, so a re-record run there reads the rest as deleted.
[MEASURED] `tests/test_kb_baseline_tracked_guard.py:213` pins that every scoped tracked KB document has a committed entry, `:226` that a tracked path missing from the baseline fails — the guard #702 and #720 report green.
[MEASURED] The fold of the local baseline half (#759, #761) is `scripts/kb_size_baseline.json` — version 1, recorded_at 2026-12-16T15:49:30+00:00 (`:2-4`) — whose `files` map holds 160 keys at `2860dad4`: 153 live, 7 under `_archive/`. Both subjects say "58 -> 158 ceilings"; the number in the tree is 160.
[MEASURED] The splits (#732 operator_observations.md, #744 bugs_and_fixes.md) show as archived baseline keys, e.g. "_archive/personal/bugs_and_fixes_2026-12-17.md": 33829 (`scripts/kb_size_baseline.json:7`).
[MEASURED] The schema page's own cites have drifted: `KB_SCHEMA_V2.md:78` says (139 entries), and `:86` cites `KB_MAX_NEW_FILE_BYTES` at `tools/kb_size_ratchet.py` L50 where `:71` now reads.
[MEASURED] `.thoughtmachine/knowledge/project/KB_MAP.md` (68 lines) is a content-class -> home/cadence/owner table (`KB_MAP.md:21-44`), with the entry schema on its own row (`:28`).
[MEASURED] The KB now carries its own ledger: `kb_field_evaluation.md` (54 lines) has Purpose `:15`, Rubric `:21`, Ledger `:33`, Cadence `:40`, Sunset `:46` — #704's field-evaluation ledger.
[MEASURED] #743 and #752 name KB-file work; `MACHINERY_NOTES.md:34` records the rule that a new KB doc without its own `!` negation line is never staged and gone on the next clone.
[INFERRED] #780 (operator-dashboard becomes a method stub) and #781 (lessons_learned.md hit its size ceiling again) are read from their subjects: `.thoughtmachine/knowledge/project/operator-dashboard.md` exists, its stub shape was not read here.
[INFERRED] #735 (KB domains resolved case-insensitively) names no artefact in its subject, so it is recorded from the subject alone.

### 2.2 Documentation structure: a Spine instead of another handbook

[MEASURED] #699 ("a router, not a tenth onboarding doc") produced `docs/ARCHITECTURE_SPINE.md` — 177 lines, 19,954 B — which calls itself "The router for this machine's knowledge" (`:3`) and "not an overview of the system" (`:5`).
[MEASURED] Its router table maps question -> document -> size (`docs/ARCHITECTURE_SPINE.md:13-29`), and its provenance says every `[MEASURED]` line was taken on dev tip `0210bb60` (`:9`), not on this base.
[INFERRED] Its table sizes therefore need re-measuring before being quoted as of `2860dad4`; the routing claim (which document to open) does not depend on them.
[MEASURED] #700 added `docs/onboarding/GEN70_MASTER_ONBOARDING.md`, front matter status FROZEN SNAPSHOT, generation 70, frozen_at_base 8f11716e (`:3-5`) — 534 lines / 102,637 B at `2860dad4`.
[INFERRED] The #700 subject says 100,846 B: that was its size at creation, and the frozen snapshot has grown since, though no subject in the window names an edit to it.
[MEASURED] `docs/onboarding/` holds three files — GEN70_MASTER_ONBOARDING.md, GEN71_MASTER_ONBOARDING.md (this one), NEW_ENGINEER_HANDBOOK.md — so the Spine, not a further handbook, is what routes a new reader.
[MEASURED] #706, #715, #721 and #724 landed dated KB pages under `.thoughtmachine/knowledge/project/`: envelope_truth_tickets, long_running_tool_signals_design, contract_kb_link_design and f1_permission_ui_part2_ticket, all _2026-12-16.md.
[MEASURED] Dated plans landed under `docs/`: `engineer-plan-2026-12-18-resource-arc.md` (74 lines, strands A-E `:28-50`), `w11-resource-scope-and-two-axis-plan-2026-12-18.md` (188 lines, scope ladder `:35`, two-axis gate `:81`), `signal-wait-design-2026-12-18.md` (169 lines, one wait shape `:39`).
[MEASURED] #782/#786 produced `.thoughtmachine/knowledge/project/resource_arc_contract.md` (121 lines, 13,167 B) in seven stations: Definition `resource_arc_contract.md:35`, Gate `:49`, Port `:63`, Audit `:79`, Job `:87`, Receipt `:95`, Residual `:109`.
[MEASURED] The last station is "what this arc does not do, and says so" (`resource_arc_contract.md:109`) — the same habit as the Spine: a claim names its own limit. #748's KB brief is `brief_design_2026-12-17.md` (what a brief is `:12`, what it must NOT be `:55`).
[MEASURED] #793, the head commit, is a scope/import decision record with re-measured cites, and #786 re-measured the arc contract before it.
[INFERRED] Two re-measurement passes in one window make cite re-measurement recurring upkeep rather than an accident.
[MEASURED] The ledger these docs hang off is `docs/CONTRACTS.md` (565 lines / 43,108 B): a code site and a test per invariant (`:3-6`), parity enforced by `tests/test_contracts_ledger_parity.py` and `tests/test_invariants_ledger_parity.py` (`:8-11`).
[INFERRED] No subject in this window names CONTRACTS.md, so #721 ("contract-artefact link design") is read as linking work under it rather than its creation.

### 2.3 Permissions and security

[MEASURED] #714's silent revocation is described in the panel's own comment: the PUT is a FULL REPLACE, so a resource missing from the payload is dropped from it and re-filled from the backend's safe defaults (deny/banned), silently revoking a grant "the panel never showed" (`web_ui/frontend/src/components/ConfigPanel.jsx:30-39`).
[MEASURED] The fix is no longer a hand-kept key list: the canonical key set is DERIVED from the served vocabulary — `sessionPermissionKeys(permissionVocab)` (`ConfigPanel.jsx:57-58`, memoized `:214`) — so it covers every resource the backend persists and cannot drift when the backend adds one; the literal nine-resource list survives only as `LEGACY_SESSION_PERMISSION_KEYS` (`:39`), the fail-safe fallback when the vocabulary is unavailable, and the tab's rows come from `PERMISSION_ENTRY_RESOURCES` (`:18-28`).
[MEASURED] Each resource row renders a per-ENTRY policy editor, not a deny toggle: `EntryPolicyControl` (`web_ui/frontend/src/components/EntryPolicyControl.jsx:99-134`) draws one `<select>` per served entry with testid `perm-entry-<resource>-<entry>` (`:117`), its options being 'unset' plus the served policy tokens (`:122-132`), and a resource the vocabulary says cannot be edited renders the fail-closed reason line `perm-entry-disabled-<resource>` (`:100-107`) with its controls disabled; the tab feeds every resource through it (`ConfigPanel.jsx:1716-1726`).
[MEASURED] #728's hydration gate is `permissionDefaultsHydrated`: while the mirror is still `{}` the tab renders NO entry control at all and prints the loading sentence (`ConfigPanel.jsx:1689-1697`), and the editors are mounted only behind that gate (`:1715`).
[MEASURED] #774 landed `security/permission_axis.py` (385 lines): one value is `(level, policy)` — POLICY_ALLOW `:79`, POLICY_ASK `:84`, POLICY_DENY `:88`, POLICIES `:91`, DENY_LEVEL = "banned" `:94`.
[MEASURED] Its docstring forbids reading the axes as one ladder: the ceiling is binary, the session policy ternary and REDUCING only, `effective_level` monotone non-increasing (`security/permission_axis.py:15-28`).
[MEASURED] The mode lock is gone from the code: `permission_mode` and `mode_lock` return 0 hits across `security/`, `agent/config/` and `web_ui/frontend/src` at `2860dad4`, matching #774/#775 (mode is default, not lock).
[MEASURED] #775's UI half is the deny-axis helpers the SIDEBAR imports — `renderPermissionValue` prints 'Denied' for a policy='deny' grain (`web_ui/frontend/src/components/SessionSidebar.jsx:38-55`), the effective column reads `effectivePermissionLabel` (`:37`), and the denied chip `denied-<name>` (`:292-297`) prints 'denied — hard block; its level cannot apply'; the config panel itself now imports the vocabulary readers `isEntryMap`, `entryMapSummary`, `isVocabAvailable` (`ConfigPanel.jsx:11`) instead of the level helpers.
[MEASURED] #787 is verified in the catalog: "credential: read (list credential NAMES) was a DEAD level: no tool gated on it and it granted strictly less than use, so it was removed" (`security/resource_catalog.py:289-293`); credential now offers banned | use (`:150`).
[MEASURED] A stored read is folded onto the deny token rather than dropped, so the legacy key survives and fails closed: `_LEGACY_GRANT_ALIASES = {"credential": {"read": "banned"}}` (`security/resource_catalog.py:294-296`).
[MEASURED] #788 is the same honesty in the panel: stored state the served vocabulary does not name is still NAMEABLE and is never dropped — a stored legacy single-level scalar is printed as `perm-entry-legacy-<resource>` and kept unchanged unless an entry policy is chosen, and an entry-map key outside the served entry set is printed as `perm-entry-unserved-<resource>-<name>` and preserved verbatim in every emitted map (`web_ui/frontend/src/components/EntryPolicyControl.jsx:137-153`).
[MEASURED] The frontend mirrors the vocabulary in `web_ui/frontend/src/data/permissionVocab.js` (364 lines): SESSION_RESOURCE_VOCAB `:19`, the served-vocabulary readers `EntryPolicyControl` imports (`entriesFor`, `policiesFor`, `entryLabel`, `askMeaningful`, `editingDisabledReason` — `web_ui/frontend/src/components/EntryPolicyControl.jsx:28-38`), and one word per denial state whatever axis it landed on (`effectivePermissionLabel`, `permissionVocab.js:157`).
[MEASURED] The schema has its own pins: `tests/test_permission_axis.py:1` ("Pin the two-axis permission schema security.permission_axis (D3)"), `tests/test_two_axis_policy_deny_wire.py:1` (the value at every SESSION gate).


### 2.4 The tool surface: git tools, lane isolation and the sandbox

[MEASURED] #738 added `check_ignore` to `git_read` (`tools/git_info_tool.py:108`): fixed argv `check-ignore -v --no-index -- <path>`, so a TRACKED path still reports a rule (`:3418`); exit 1 is `verdict: not ignored (no matching rule)` (`:3422-3425`) and an unparsable rule line is an error with NO verdict (`:3429-3432`).
[MEASURED] #754 added `worktree_list` to `git_read` (`tools/git_info_tool.py:109`, `:3550`) and `branch_delete` to `git_write` (`tools/git_write_tool.py:576`), refused for a branch not merged into dev unless `force=true` (`:1068`).
[MEASURED] #709's three gates live in `tools/git_write_tool.py`: a commit reports its residual dirty set and `refuse_if_dirty` refuses before staging (`:293-301`); `branch_create`/`checkout` are refused in the PRIMARY worktree (`:807-838`); `worktree_add` without `branch=` is refused, so no detached tree appears silently (`:1862-1873`).
[MEASURED] #716/#722: the primary root is compared through `_worktree_path_aliases` on BOTH sides, so a container path matches the host root (`tools/git_write_tool.py:789-805`, helper `:747`), and a probe that cannot name a primary FAILS CLOSED (`:819-832`).
[MEASURED] #750/#757: every `DockerCodeRunner` result names the tree and cwd it answered from — `"workspace_root": str`, `"working_dir": str | null` (`tools/docker_code_runner.py:93-94`, filled `:324-325`).
[MEASURED] #753 is a ledger entry, not code: item 19 of `.thoughtmachine/knowledge/project/execution_tooling_limitations.md:390` — the `/workspace` bind source is the REGISTERED root, resolved at `tools/docker_code_runner.py:354`.
[MEASURED] #737: a blank `script` no longer shadows `command` (`tools/docker_code_runner.py:146`, `:407`), and with neither runnable non-blank the model REFUSES rather than running an empty shell (`:215-222`).
[MEASURED] #741 closes C22: a dispatch gate with no state cannot decide, so `ToolExecutor.state is None` refuses with its own reason string (`agent/core/tool_executor.py:55`, `:63`, `:497-498`).
[MEASURED] #705 pins a workspace's `git_identity` from `<vault>/workspaces/<id>/config.json` (`infra/container_env.py:65`); an absent or blank pair counts as absent, not as an identity (`tools/git_write_tool.py:167-169`).
[INFERRED] #736's worker-modal 404 and the worker effective-config 404 half of #705 are recorded from their subjects; neither lookup was read here.

### 2.5 Signals: pause, stop and completion became waitable

[MEASURED] #715's design page is in the KB: `.thoughtmachine/knowledge/project/long_running_tool_signals_design_2026-12-16.md`.
[MEASURED] #719/#727 gave the wait a slice and STOP a receipt of its own: `PAUSE_SLICE_SECONDS = 0.5` (`thoughtmachine/host_port.py:172`); the result carries `paused` (`:209-210`) or `stopped` (`:211-212`), STOP is checked before pause, and pause NEVER kills (`:307-325`).
[MEASURED] #783's bus is `class SignalBus` with `publish`, `cursor` and `wait` (`tools/signal_bus.py:55`, `:215`, `:220`, `:225`); a session's own `session:<sid>:<name>` channel is publishable, a controller-owned or job-owned name is refused (`:280-318`).
[MEASURED] #783's two tools are thin views of that bus (`tools/signal_tool.py:7`): `SignalPublishTool` (`:52`) and `WaitSignalTool` (`:132`); a payload over the bound is refused, "a signal is a doorbell, not a mailbox" (`:73`).
[MEASURED] #731/#791: the job registry rings the bus doorbell on a record write (`tools/workspace/job_registry.py:546`, `:563`) and the wait is the channel, "not a sleep-poll" (`tools/workspace/worker_thread.py:11719`); #730's guard is `tests/test_signals_pollable_declaration_guard.py`.
[MEASURED] #703's completion cursor is a per-session integer in `tools/workspace/notice_delivery.py:582`, read at `:640` and advanced at `:850-851`.
[MEASURED] #764's re-announce is in the controller: leaving the pause axis re-announces the run axis so the browser keeps the state (`agent/controller/__init__.py:671-679`).
[MEASURED] #760's worker-event ring is `deque(maxlen=GLOBAL_RING_SIZE)` at `tools/workspace/worker_lifecycle.py:55` (appended `:125`, `:195`, `:227`); the only-while-disconnected rule and the release-row ids+actor are read from the subject.
[MEASURED] #779 is in the query bar: a pending resume reads `pauseIntent === 'resuming'` (`web_ui/frontend/src/components/QueryBar.jsx:214`) and the status line says "resuming turn ... draft held" (`:538`) rather than offering a second Resume.

### 2.6 The resource arc began to be built

[MEASURED] #755's host solver is `tools/host_solver_tool.py`: it reaches the host through the one sanctioned door (`:55` imports `host_run_async`) and addresses a run afterwards by `job_id` (`:229`).
[MEASURED] #777 resolves a credential in the port: `credential_ref` is a declared field (`tools/host_solver_tool.py:126`) and becomes ONE child env entry, an unusable env-key name being refused (`thoughtmachine/host_port.py:912-941`).
[MEASURED] A `network_allowlist` is refused for a host-trusted definition in both places (`tools/host_solver_tool.py:606-611`, `thoughtmachine/host_port.py:1217-1224`).
[MEASURED] #772's scope ladder is `tools/resource_registry.py`: the global definition is the declared table, by reference (`:18`), and a workspace imports by reference through `workspace_resource_imports` (`:78`, used `:160`).
[MEASURED] #792's endpoint is session-scoped and LIST-ONLY: `GET /api/session/{session_id}/resources` (`web_ui/backend/session_routes.py:11`, handler `:616-617`).
[MEASURED] 19aad591 pins `tests/test_host_solver_argv.py:1-2`: a solver call "chooses VALUES, never the program, the door or the authority" — a frozen definition, no free-form pass-through.

### 2.7 O3 and the MCP chokepoint

[MEASURED] #710's stdio child is spawned through the host port and keyed per `(workspace_id, session_id, server)` (`tools/mcp_manager.py:237-240`), its identity injected so the model never sees it (`:208-212`).
[MEASURED] #726 gives that child a lifetime: session close tears down its stdio children and evicts its manager entry (`tools/mcp_manager.py:495`).

### 2.8 The P1 UI pass

[MEASURED] #763 extracted one shared `ConfirmDialog` (`web_ui/frontend/src/components/ConfirmDialog.jsx:33`), used by the worker panel for one row and for all (`WorkerManagementPanel.jsx:368`, `:400`).
[MEASURED] #707/#713: the control says what it does — the `detaching` and `detached` labels (`WorkerManagementPanel.jsx:143-144`), "Detach All Workers" (`:401`), and a dialog saying workers "park as detached and can be resumed later" (`:404-406`).
[MEASURED] #734/#740/#742: the naming rule is one file — a nameless session shows its real id, 8 chars, "Never an invented word ('Untitled', 'Session')" (`web_ui/frontend/src/sessionLabel.js:1-4`).
[MEASURED] The breadcrumb's workspace crumb is real, not invented (`web_ui/frontend/src/components/LayerNav.jsx:16`); #751's container vocabulary and #756's chip palette are read from their subjects.

### 2.9 CI

[MEASURED] #733 keyed every concurrency group on the commit SHA: five of the six workflow files carry a group ending `-${{ github.sha }}` (`first_start_ci.yml:37-40`, `platform-matrix.yml:53-56`, `python-version-matrix.yml:33-36`, `cross-platform-smoke.yml:33-36`).

### 2.10 Written, but not in dev at 2860dad4

[MEASURED] A worker `provider` field is not in the tree at `2860dad4`: a grep finds no `provider` in `web_ui/frontend/src/components/WorkerManagementPanel.jsx`, and `web_ui/backend/` holds no worker-specific module.
[MEASURED] Workspace rename and workspace stats are absent too: the only rename is a SESSION rename (`web_ui/backend/bridge.py:3612`), and the status routes are `/api/vault/status` (`web_ui/backend/server.py:4953`) and `/api/container/status` (`:5105`).
[UNVERIFIED] That these three are the work in flight is not established here: no commit subject in this 89-commit window names any of them, so a reader at `2860dad4` will find none of them.

## 3. Threat model, security boundary, invariants
[MEASURED] The root is `docs/SECURITY_BOUNDARY.md` ("Last reconciled: 2026-12-01 against dev c1d30960", `:5`), whose opening rule this section obeys: "A claim without a root is not a claim; delete it" (`:3-4`).
### 3.1 Who the adversary is
[MEASURED] The model is itself an untrusted caller: `docs/CONTRACTS.md:31-33` calls a caller-supplied `session_id` "the model hallucinating one, or an attacker injecting one into the arguments", which must never reach a tool as authority — Contract 1 makes it unrepresentable via `SkipJsonSchema` on `tools/base.py:93`, injecting the real value at `agent/core/tool_executor.py:818`.
[MEASURED] The catastrophic outcome has a name: `.thoughtmachine/knowledge/project/security_architecture.md:21` — "Escape-to-host is catastrophic failure (Gen 48, 2026-10-23)" — and the pre-fix framing was blunter, `docs/audit_resource_container_isolation_2026_08_13.md:43`: "boundary = host OS".
[MEASURED] The tool layer is a suspect too: `docs/SECURITY_BOUNDARY.md:45-52` records the gate once "answered about the wrong tool" — a helper declared `filesystem: read` instantiated another class from `tools.TOOL_CLASSES`, so a filesystem-only profile could reach `ContainerRemoveTool`/`HostBashTool` (`docs/ARCHITECTURE_MACHINE_MODEL.md:286-295`). Rule: "the declared category of the entry point is not evidence about what will execute" (`:52`).
[MEASURED] An absent approver is an adversary, since a prompt nobody answers is a denial: `security/permission_axis.py:84` calls `ask` "gated by an ADDITIONAL interactive prompt", Contract 2 lists "ASK with no interactive approver" among the denials (`docs/CONTRACTS.md:73-74`), and "Workers never prompt you. Their `ask` degrades to `deny`" (`security_architecture.md:133`) is the worker half.
[MEASURED] The operator is not in the model: the kill switch is absolute for a real stop — `agent/core/tool_executor.py:417-418` re-reads the stop signal before each batch, `:433` refuses it, `:445-455` skips the rest, pinned by `tests/test_tool_executor.py:1126` ("The kill switch is absolute: nothing terminal ran", `:1139`). Nor may a query tool mutate the vault (`tools/workspace/check_system.py:1492`, "Read-only by design").
[INFERRED] The model is "untrusted input reaching a trusted mechanism": no value arriving through tool arguments, a declared category, or an unreadable store may widen what runs — which is why §3.2 is pinned by tests of refusal rather than of intent.
### 3.2 The boundary itself
[MEASURED] The boundary has two halves, neither a setting (`docs/SECURITY_BOUNDARY.md:9-12`): "The boundary is a container envelope and a per-call gate. Neither is a setting and neither is a snapshot. The envelope is a birth certificate... The gate is re-evaluated on every tool call from what is on disk at that moment."
[MEASURED] The envelope is pinned as assertions: `tests/test_container_create_spec.py:252-268` requires `network_mode=="none"`, `cap_drop==["ALL"]`, `security_opt==["no-new-privileges:true"]`, `read_only is True`, `mounts==[]`, and `:275-284` `mem_limit == DEFAULT_MEM_LIMIT` (`agent/config/defaults.py:151`); a refusal stays a refusal — exit 126, empty stdout, `exec_calls==[]` (`tests/test_container_exec_hardening_drift.py:197-247`).
[MEASURED] The gate half reads disk every call: `agent/core/tool_executor.py:815` and `:829` take the tool's authority from the filesystem, delegating to `security/security_gate.py:1133` (disk read `:1072`, invoked `:1220`, fail-closed `:1223-1241`) — `docs/SECURITY_BOUNDARY.md:24-27`: "There is no cached permission set that a session carries forward."
[MEASURED] The gate's policy axis can only reduce: `security/permission_axis.py:221-239` `effective_level()` collapses a level to the grain's deny token under `deny`, leaving it alone under `allow`/`ask` — "The policy may only REDUCE authority ... the structural half of 'a session may never exceed its workspace ceiling'" (`:228-230`), with `clamp_to_ceiling` at `:303`.
[MEASURED] The vocabulary is a nine-key catalog, not a ladder: `security/resource_catalog.py:142-152` `RESOURCE_CATALOG` lists `git`, `filesystem`, `container` (boolean), `network`, `mcp`, `host_bash`, `ci`, `credential`, `visual`, each with a closed value set. `security_architecture.md:94-108` still documents `banned(0) < ask(1) < read(2) < write(3) < full(4)` via `_value_satisfies()`, which no longer matches.
[MEASURED] Host access is enumerated: `thoughtmachine/host_port.py:3-9` — "host_run() is *a* door to the host process surface, not the only one. The tree has seven doors, in three kinds" — two "gated chokepoint" and five "fixed argv internal" rows at `:16-22` (`host_run()`, `SandboxedExecution.run()`, `ci_read_tool.py`, `crash_forensics.py`, `worker_execution.py`, `doctor.py`, `infra/containers/executor.py`).
[MEASURED] Git runs in the container when the execution catalog says so, and the fallback raises: `tests/security/test_git_execution_mode.py:36-37`, `:118-129` and `tests/test_git_write_tool.py:254-277` demand the error "containerized git execution unavailable". Caveat (`docs/SECURITY_BOUNDARY.md:37-41`): mock-based decision-layer tests, and no test drives a real `docker run`.
[MEASURED] What the boundary does not cover is listed (`docs/SECURITY_BOUNDARY.md:83-91`): authority snapshots (`docs/DESIGN_AUTHORITY_RECONCILER.md`), the merge-gate bypass (ruleset 24214086, repository-role `bypass_actors`, `current_user_can_bypass` "always"), C75's parked guard, and containerised git proven only at the decision layer.
### 3.3 Invariants and the contract habit
[MEASURED] `docs/CONTRACTS.md` (565 lines) is where an invariant becomes merge-blocking: a `## Contract N:` heading with `Invariant:`, `Enforcement site:` (file:symbol plus range), a mutation-proof test, and a verdict from the closed set at `:23-27` (ENFORCED, PARTIAL, GAP). It holds seven contracts, numbered 1, 2, 3, 5, 6, 7, 8 with no Contract 4 (`:29`, `:69`, `:161`, `:226`, `:283`, `:311`, `:347`), then "## Known gaps" (`:394`).
[MEASURED] A gap is recorded out loud: Known gaps mixes `CLOSED` and `GAP` items — `check_atomic_operation` and `check_requires_resource` are "unproven by anything named here (GAP)" (`docs/CONTRACTS.md:410-416`), `_denial_layer_label` "is NOT an enforcement point" and must not "be cited as the trust boundary" (`:103-106`), and `docs/design-worker-lifecycle.md` is tracked at "76 failing citations today" (`:438-444`).
[MEASURED] A test keeps the ledger from rotting: `tests/test_contracts_ledger_parity.py:42-56` extracts every backticked tests/...py path from `docs/CONTRACTS.md` and fails if it is missing on disk or absent from `.github/workflows/contract-gate.yml`'s pytest call — hence negative mentions carry no backticks (`docs/CONTRACTS.md:452-453`). The gate runs twenty-three files, the ledger cites thirteen (cited ⊆ run, `:5-9`), and citations are machine-checked by `scripts/verify_doc_citations.py --doc docs/CONTRACTS.md` (`:438-439`).
[MEASURED] The companion ledger `.thoughtmachine/knowledge/project/architecture_invariants.md` (171 lines) has to confess: each `## N. <title>` carries exactly one `Contract:` line naming a real contract or a `GAP -- <reason>` "long enough to be a statement rather than a shrug" (`tests/test_invariants_ledger_parity.py:9-22`). Both its invariants are admitted gaps (`architecture_invariants.md:45`, `:108`), and "A `GAP` is not a pass" (`test_invariants_ledger_parity.py:19-22`).
[MEASURED] Entry is earned: `:14-17` admits a rule only once "it has been learned the hard way (a failed run, a red-team finding, or a debugging session that cost a turn)", and `:159-171` demands an enforcement site — "An invariant with no enforcement site is a wish" (`:164`) — a named consequence, a pointer instead of a copy, and a `MANDATORY_STOP.md` line for anything gettable wrong on day one.
[PLAN] For new work here: cite an enforcement site, add the contract row and its detecting test in the same change, write `GAP -- <reason>` where no detecting test can exist, and tag a KB entry before the first byte is written — the gate refuses rather than cleaning up.
### 3.4 Fail-closed rules a reader must not break
[MEASURED] An unreadable store is a deny-all, never a default: `security/security_gate.py:1296-1301` — "Any store error fails CLOSED (deny-all session + deny-all ceiling); the merged result below can then only be restrictive" — implemented at `:1308-1325` by logging "vault permission read failed ... failing CLOSED" and setting `session = _DISK_FAIL_CLOSED_SESSION`: fail closed, never silently (`:1309-1312`).
[MEASURED] The direction a ceiling fails is what readers get backwards: an unknown ceiling value on a known resource is fail-CLOSED, denied as `banned` (or `False` for the boolean `container`) via `_ceiling_fail_closed_value` (`security/security_gate.py:457`, `:491`, `:504`), while an unknown ceiling resource key stays fail-OPEN (`:355-362`) so a newer build's map cannot break session resolution (`docs/CONTRACTS.md:108-117`).
[MEASURED] A store error is a structured deny signal: `thoughtmachine/permission_store.py:121-123` documents `PermissionStoreError` as what "The gate treats ... as a deny signal (fail closed)", `:248-257` folds an unknown legacy `git_write` to `banned` under `# fail closed` (`:254-255`), and `deny_all_grants()` at `:317-325` is the "Single source of truth for the fail-closed grant value".
[MEASURED] Absent configuration is absence of authority: `thoughtmachine/permission_store.py:452-461` seeds the sidecar absent-only so `read_session_permissions` returns `{}` (the fail-closed DEFAULTS) instead of raising — the path by which the gate lands all-banned rather than open.
[MEASURED] A gate with no state cannot decide, and cannot-decide is a refusal: C22 at `agent/core/tool_executor.py:55-64` — `ToolExecutor.state` is None between construction and the first re-bind and forever after `close()`, so `is_tool_allowed()` is never consulted, the gate FAILS CLOSED, the refusal names the layer that could not decide, and no tool body runs (`:497-499`).
[MEASURED] A level no mechanism can honour is refused by name, not downgraded: the host port authorises only `AUTHORIZED_VALUES["host_bash"] == {"allow"}` (`thoughtmachine/host_port.py:36-45`); an `ask` policy below the prompt machinery is "refused BY NAME rather than stored and silently ignored" (`security/permission_axis.py:360`); a nested policy-bearing value at the binary ceiling is refused (`:366`).
[MEASURED] Ambiguity is refused rather than guessed: `tools/workspace/worker_thread.py:1388-1399` raises `_WorkerAmbiguityError` — "Worker 'X' is ambiguous: N live instances (...). Specify instance_id." — instead of picking one of two live workers, and `tools/knowledge_base.py:404`, `:423` return `None` when a key match is ambiguous ("several keys differing only in case").
[REFUTED] Do not carry forward the older page's mechanics: `security_architecture.md:126-137` advertises six "Honesty Contract" guarantees — "No drift, no stale state, no silent defaults" — "proven by 184 automated tests", plus the `:94-108` ladder. Both predate the per-grain catalog (`security/resource_catalog.py:142-152`) and the parity-enforced ledgers of §3.3: the behaviour claims survive, the mechanism and the count do not.

## 4. Incidents: what went wrong and what was learned

[MEASURED] This section is HISTORY, not policy: the standing rules were stated in §1.4, §2 and §3.2 and are pointed at from here rather than repeated.
[INFERRED] The pattern is narrow: in most of these the code was close to right and the report lied, so the durable fix was a test that could fail or a ledger entry that names its own limit.

### 4.1 A gitignored KB page, and why no PR can fix one

[MEASURED] `.thoughtmachine/knowledge/project/**/*.md` is ignored wholesale (`.gitignore:286`), so tracking is one hand-written `!` line per page.
[MEASURED] The rule is `.thoughtmachine/knowledge/project/MACHINERY_NOTES.md:34`: a new KB doc and its negation line are one atomic change.
[MEASURED] The trap is asymmetric: a page ALREADY tracked keeps being tracked whatever the ignore rule says, so its siblings look tracked too.
[MEASURED] The new sibling written beside them is never staged, never committed, and gone on the next clone while the tracked documents pointing at it survive (`.gitignore:337-340`).
[MEASURED] A gitignored page cannot be fixed by a pull request at all; `.gitignore:355-357` records one left out on purpose — project/core.md, "publishing an operator backlog is a tier ruling, not a housekeeping decision".
[MEASURED] The same class had already bitten a filing lane: `.thoughtmachine/knowledge/project/working_agreements.md:550` records a filing that "lands on disk, `git status` reports CLEAN, and the file never reaches the repo" — "a recurrence, not a one-off".
[MEASURED] The convention that closed it landed 2026-12-18 with #752 (`09afe1f8`): one `!` line placed AFTER the ignore rule, with exactly ONE comment line naming the file and why (`.thoughtmachine/knowledge/project/development_guides.md:815-826`).
[MEASURED] `.gitignore:335-342` states the RULE rather than a count, because the block had said "three read-on-entry KB files" over a list that had outgrown it — "the drift a number here invites".
[UNVERIFIED] What this snapshot's own planning hit is not reconstructed: no refused edit, missing `!` line or rejected filing for this document was read in this worktree. The class and its remedy are measured; the bite is left unnamed.

### 4.2 Concurrent-branch drift, and re-applying what a rebase dropped

[MEASURED] Four KB commits in three days were re-issued because a branch could not be carried onto a moved `dev`, and each subject says why.
[MEASURED] #748 `3fbacaa6`: "reproduced on top of dev after #747 (PR #748 cannot auto-update)"; #752 `09afe1f8`: "reproduced on dev".
[MEASURED] #768 `1e91ce84`: "re-apply lost slice-2 lessons on folded baseline"; #769 `7c6b7c36`: "re-apply UI slice-2 lessons on dev's 158-key size baseline".
[MEASURED] The material is the same in each pair — a brief plus product decisions in #748, a lessons append in #752 and again in #768/#769 — so the second landing is a re-application, not new knowledge.
[INFERRED] Read that as ordinary housekeeping: a re-apply after a rebase is normal in a tree where the baseline moves under a lane.
[INFERRED] A missing append is not evidence of anything sinister — check the branch that landed it before concluding the knowledge was lost.
[MEASURED] The collision concentrates on the KB because the baseline fold (§2.1) moved every ceiling at once, so an append cut against the older key count had to be re-cut (#769 names 158 keys).
[PLAN] For a KB change in a lane: rebase first, re-read `scripts/kb_size_baseline.json`, and keep a lessons append as its own commit so it can be re-applied alone.

### 4.3 The ceiling class: a ratchet is a budget, not a suggestion

[MEASURED] The ratchet and its exemptions are described in §2.1; the history is three splits in two days.
[MEASURED] #732 (`bc127f57`, 2026-12-17) split `operator_observations.md` "162451 -> 67824 B" and dropped its overage entry.
[MEASURED] #744 (`b8941975`, same day) split `.thoughtmachine/knowledge/personal/bugs_and_fixes.md` "under its ceiling; archive 16 older blocks".
[MEASURED] #781 (`594b6e8b`, 2026-12-18) is titled "[PLAN] lessons_learned.md hit its size ceiling again — exemption plus rotation, or a pre-write check".
[MEASURED] Appending one dated note to a page already AT its ceiling is a `grown` finding (`MACHINERY_NOTES.md:31`).
[MEASURED] The ratchet's only recording verb is whole-run and a per-path RAISE is deliberately missing from the CLI, so the correct move was an out-of-band edit of `scripts/kb_size_baseline.json` naming only the changed entries (`MACHINERY_NOTES.md:31`).
[INFERRED] A ceiling here is a budget with a date on it: the answer to a page that outgrows its frozen byte count is a SPLIT leaving the archived half as a baseline key, and an exemption is a dated IOU rather than a raise (§2.1).
[INFERRED] Three splits behind two PR subjects is what a rule that is actually enforced looks like, and the third page came back a day later.
[PLAN] A page near its ceiling: put new material in a new page or an archive, and add that page's `!` negation line in the same change (4.1).

### 4.4 Tooling limitations that cost real time

[MEASURED] The ledger is `.thoughtmachine/knowledge/project/execution_tooling_limitations.md` (456 lines, 19 numbered items at `2860dad4`), each a measured limitation with a `[PLAN]` remedy where one exists.
[MEASURED] No git in the executor container: `MACHINERY_NOTES.md:13` recorded `/bin/sh: 1: git: not found` in the sandbox, and `:32` that every staleness probe then returns UNKNOWN rather than clean.
[MEASURED] Re-measured while writing this section: `git log` through the code runner returns the same. Git metadata goes through the git tools, never a shell.
[MEASURED] The code runner is not a filesystem: `/tmp` writes and all state die between `DockerCodeRunner` calls (`development_guides.md:550`), which "silently breaks the standard mutate-test-restore workflow".
[MEASURED] `/var/tmp` is not writable inside execution at all (`execution_tooling_limitations.md:18-25`); the remedy is `TMPDIR=/tmp` (`:28`).
[MEASURED] Egress is gated and the repo is blind about CI: `.thoughtmachine/knowledge/project/CI_PROCESS.md:71-84` — branch protection and rulesets are "github.com settings; nothing in `.github/` yields them".
[MEASURED] The KB contradicts itself about those settings, so "the truth is unknown until someone runs the three commands below" (`CI_PROCESS.md:84`).
[MEASURED] Heredocs mangle: `.thoughtmachine/knowledge/project/working_agreements.md:609` counts "five heredoc corruptions in one session, all mine"; `working_agreements.md:611` rules a block on its own, ten lines or fewer, nothing before or after.
[MEASURED] Anything longer is written to disk and passed by path (`working_agreements.md:611`), which is also why `gh pr create` never sits behind a heredoc.
[MEASURED] PR bodies are operator artefacts on an ignored path (`.thoughtmachine/pr/`, `.gitignore:654`): "a commit that silently drops the PR body is behaving correctly" (`lessons_learned_2026-12-08.md:1337`).
[MEASURED] Also on the list: the timeout path dropped its output (item 2, `:33`), `git_read log` with `file_path` and no `commit` returns empty (item 6, `:97`), and under squash merges ancestry is not evidence (item 9, `:156`).
[INFERRED] The cost was turns rather than correctness: each item is cheap to rediscover and expensive in aggregate, which is why the ledger is numbered, dated and cited rather than a paragraph of advice.

### 4.5 Wiring and lifecycle bugs fixed this generation

[MEASURED] Pause and resume stayed Paused in the UI: #764 (`3887ff8c`) "always re-announce execution state", so leaving the pause axis re-announces the run axis (§2.5).
[MEASURED] The wording half is #779 (`544d2860`) "Paused says it is resuming; Idle offers no Resume", so a pending resume no longer offers a second Resume.
[MEASURED] A permission save silently revoked authority: #714 (`98a476bb`) "a permission save no longer silently revokes ci/credential/visual" — the PUT is a full replace, so a missing grain was re-filled from defaults (§2.3).
[MEASURED] A blank script shadowed the command: #737 (`8634637c`), ledger item 15 (`execution_tooling_limitations.md:269`) — a whitespace-only `script` no longer shadows `command`, and neither non-blank is now refused by name.
[MEASURED] The same item refutes "`DockerCodeRunner` ignores `workdir=`": the field is `working_dir`, and `workdir=` is refused outright by `extra="forbid"` (`execution_tooling_limitations.md:285`).
[MEASURED] The code runner answered about the wrong root: #753 wrote ledger item 19 (`:390`) — the `/workspace` mount is the registered root, never the lane worktree.
[MEASURED] #757 (`43cc8024`) then made "every result name the tree and cwd it answered from", after #750 (`ca05f3c5`); the container-side half is still `[PLAN]` (`:437`).
[MEASURED] A test waited on a wall clock instead of a signal: #789 (`3657362d`) "test(flush): wait for the autosave signal instead of a 0.2 s wall clock".
[INFERRED] Each of these was a fix to a surface that reported the wrong thing, which is why a state-surface bug is a testable claim here and not a patch.

### 4.6 Recorded, unfixed gaps

[MEASURED] C75 stays parked: the AST no-tool-wrapping guard lives in a scratch path no collector runs, and its two censuses disagree — "3 of 4 own tests fail" against five tests present (`.thoughtmachine/knowledge/project/HANDOFF.md:62`).
[MEASURED] So "wrapping is guarded" stays unproven (§3.2, §3.4); the band is admitted in the handoff, not in a green test.
[MEASURED] The ceiling-baseline census disagrees with itself as well: two subjects say "58 -> 158 ceilings" and the tree holds 160 keys (§2.1).
[MEASURED] The ORIENTATION dead link was closed by #776 (`e6d76edc`), which in the same commit filed the `worktree_remove` ignored-files gap as `[PLAN]` (`execution_tooling_limitations.md:148`): a worktree holding ignored-but-present files is still removable.
[MEASURED] Still open in the ledger: the `/var/tmp` remedy (`:28`), the dropped timeout output (`:44`), no visual channel for a worker (`:93`), `git_read log` needing `commit` (`:105`).
[MEASURED] And the two that are behaviour, not ergonomics: a pause abandons a host command's wait rather than the command (`:382`), and the container-side tree report (`:437`).
[INFERRED] None is a live hole in the boundary of §3.2; each is a place where the machine cannot yet tell the truth, written down so the next reader need not rediscover it.

## 5. The state machines and the signal bus

### 5.1 What is really a machine, and what is only a string

[MEASURED] `class AgentState` holds five enums — Token, Turn, Execution, Time, Session — defaulting to READY and NEW (`agent/core/state.py:202`, `:210-211`).
[MEASURED] Its setters do more than assign: each returns a `*_state_change` event, so a transition is also something a thread can announce (`agent/core/state.py:523-533`).
[MEASURED] `ExecutionState` is the axis pause lives on: RUNNING, PAUSING, PAUSED, READY, and a `STOPPED` whose value is the string `stopped` (`agent/core/state.py:181-186`).
[MEASURED] Pause sets PAUSING and is "the ONLY owner of those two states"; resume releases PAUSED and PAUSING back to RUNNING and READY (`agent/controller/__init__.py:585`, `:595`, `:641-643`, `:656-660`).
[MEASURED] Asked to resume while already off that axis, it re-announces the state it holds through the same setter (`agent/controller/__init__.py:616`, `:665-680`).
[MEASURED] Two members are declared and never assigned: `ExecutionState.STOPPED` and `SessionState.RESETTING` appear in no other non-test line (`agent/core/state.py:186`, `:199`).
[MEASURED] `SessionState` in lived code is NEW or CONTINUING, CONTINUING set from the agent loop and the controller (`agent/core/agent.py:1379-1383`, `agent/controller/__init__.py:758`).
[MEASURED] The one machine with edges and guards is the worker: IDLE, BUSY, PAUSED, TIMED_OUT, STOPPING, STOPPED, plus a `StateMachineError` (`infra/workspace_lifecycle_manager.py:91-97`, `:100`).
[MEASURED] Validate, then mutate under `self._lock` (`:265-266`); STOPPED only from STOPPING (`:341-352`), resume only from PAUSED (`:354-370`).
[MEASURED] That machine is off by default: `is_wlm_enabled` reads its flag with `.get(..., False)`, and the constructor warns (`infra/workspace_lifecycle_manager.py:185-189`, `:256-260`).
[MEASURED] What ships is string statuses instead: `CANCEL_TERMINAL_STATUSES` is five words, `stopped` deliberately absent, never assigned by `WorkerThread` (`tools/workspace/worker_runtime.py:118-127`).
[MEASURED] A third vocabulary is the job record's `TERMINAL_STATUSES`, six words including both `paused` and `stopped` (`agent/config/defaults.py:117`, `tools/workspace/job_registry.py:33-39`).
[MEASURED] The disagreement is argued in the design: `paused` is terminal in the registry but not in `_JOB_TERMINAL` (`docs/design-machine-state-2026-12-10.md:118`).
[MEASURED] Containers have no state enum: a Docker status string, four lifecycle classes, one funnel recording one `CONTAINER_LIFECYCLE` decision (`infra/container_manager.py:176-179`, `:4041`).
[REFUTED] There is no single `machine_state` to ask, as the design proposed (`docs/design-machine-state-2026-12-10.md:22`): no such symbol or module exists, and two of its six modes had no producer (`:114`, `:117`).

### 5.2 One bus, one lock, one doorbell

[MEASURED] The bus is in-process: one `SignalBus`, one `threading.Condition(threading.Lock())`, one dict of channel to (seq, last payload) (`tools/signal_bus.py:55`, `:60`, `:63`).
[MEASURED] `publish(channel, payload=None)` returns the next sequence number, allocating it and notifying under the same condition, so an advance is never lost (`tools/signal_bus.py:65`, `:68-70`).
[MEASURED] `cursor(channel)` returns 0 for an unknown channel, and must be read before the first read of the source (`tools/signal_bus.py:80`, `:84-85`).
[MEASURED] `wait` takes channels, cursors, an optional timeout and both hooks keyword-only, and returns one five-key result (`tools/signal_bus.py:91`, `:103-106`).
[MEASURED] It wakes on the first channel in caller order that advanced strictly past its own cursor, and a wait never consumes the advance (`tools/signal_bus.py:108-112`).
[INFERRED] So two waiters at one cursor both see the same advance: a cursor is a position, not a copy (`docs/signal-wait-design-2026-12-18.md:150-157`).
[MEASURED] Pause or stop ends the wait with `interrupted`, and stop is checked before pause (`tools/signal_bus.py:114-119`).
[MEASURED] No channels and no timeout is a ValueError, and a bare string is refused where a channel list belongs (`tools/signal_bus.py:121-130`, `:180-197`).
[MEASURED] It blocks in slices on the condition, default 0.1 s, so the hooks are re-read rather than needing a wake (`tools/signal_bus.py:91`, `:150-162`).
[MEASURED] Scope is a separate question: `channel_scope_refusal` returns the refusing layer, not a boolean (`tools/signal_bus.py:250`).
[MEASURED] A session may use its own `session:<sid>:<name>`, but not publish the reserved controller names pause, stop, user (`tools/signal_bus.py:48`, `:304-308`).
[MEASURED] The runtime owns `job:<id>:done` and `worker:<name>:done`, and one record write publishes both (`tools/signal_bus.py:310-352`, `tools/workspace/job_registry.py:575-577`).
[MEASURED] Everything else — a bare name, `timer`, another session's channel — is refused with the layer named (`tools/signal_bus.py:353-357`).
[MEASURED] The two tools are the thin surface: publish and wait, both capped (`tools/signal_tool.py:52`, `:132`, `:232`, `:285`).
[MEASURED] The doorbell is rung inside the record write, and the docstring is explicit that a doorbell must never break a record write (`tools/workspace/job_registry.py:551`, `:554`, `:557-563`).
[MEASURED] `_publish_bus_wake_locked` wraps each channel in its own try/except, so one bad channel cannot stop the other (`tools/workspace/job_registry.py:587-591`).
[MEASURED] The wake is additive to `wait_for_change`, not a replacement: the waiter re-reads the record, and the record is the verdict (`tools/workspace/job_registry.py:551`).
[MEASURED] The solver watcher terminalises the record first — paused, work possibly still running — and publishes only after (`tools/host_solver_tool.py:347-364`, `:367-379`).
[MEASURED] Its waiter takes channel and cursor before the first read, returns at once if already terminal, and contains no `time.sleep` (`tools/host_solver_tool.py:404-405`, `:410-412`, `:395`).
[MEASURED] Worker join and the sleep tool wait on the same bus, join cursors read before the loop, `wait_for_change` kept as fallback (`tools/workspace/worker_thread.py:11567-11576`, `:11734-11746`, `tools/sleep_tool.py:217-220`).
[MEASURED] `wake_channel` is additive: the solver always wakes `job:<id>:done` and adds the declared channel when it differs (`tools/host_solver_tool.py:136`, `:256-266`).

### 5.3 Three receipts, and the one order that decides

[MEASURED] A run has three outcomes with three receipts: completed, paused, stopped (`thoughtmachine/host_port.py:181`, `:188-192`, `:194-199`).
[MEASURED] Pause abandons the wait and does not kill the child: it is still running, `exit_code` is None, and None is not a success (`thoughtmachine/host_port.py:188-192`).
[MEASURED] Stop kills the process group, SIGTERM then SIGKILL after a grace period, and leaves timed_out and paused False (`thoughtmachine/host_port.py:194-199`).
[MEASURED] The order is 1 stop, 2 pause, 3 deadline: "A stop is checked BEFORE a pause, so a stop wins when both are set" (`thoughtmachine/host_port.py:310-324`, `:325`).
[MEASURED] A paused receipt does not drain the pipes, because the child is expected to keep running (`thoughtmachine/host_port.py:317-322`).
[MEASURED] Both doors slice at `PAUSE_SLICE_SECONDS`, and only when a hook is supplied (`thoughtmachine/host_port.py:164-172`).
[MEASURED] `host_run_async` now takes both hooks (`thoughtmachine/host_port.py:1549`, `:1564-1565`), closing the residual its own design recorded (`docs/signal-wait-design-2026-12-18.md:118`).
[MEASURED] The hooks are per-thread bindings: `bind_pause_event`, `active_pause_event`, `bind_stop_event`, `active_stop_event` (`tools/cancellation.py:66`, `:78`, `:100`, `:118`).
[MEASURED] Unbound means uninterruptible, and the two branches must never be reported as each other (`tools/host_bash_tool.py:355-358`, `:365-367`).
[INFERRED] Pause is resumable and stop terminal in both the execution and the worker machine (§5.1); completion is announced, not polled.
[MEASURED] The registry keeps a bounded completion log with a sequence and a dropped count for the five job event types (`tools/workspace/job_registry.py:84-86`, `:46-52`).

### 5.4 What the bus is not, and what a reader must not assume

[REFUTED] The bus is not durable: no files, sockets, acks or mailbox, and the module says so up front (`tools/signal_bus.py:13-32`, `:210-211`).
[REFUTED] There is no ring buffer held for a waiter that has not looked: a channel stores only its last payload and sequence (`tools/signal_bus.py:63`; `docs/signal-wait-design-2026-12-18.md:108`).
[MEASURED] An advance is never lost to a waiter that has not yet looked, but an earlier payload on that channel is overwritten (`tools/signal_bus.py:63`, `:68-70`).
[INFERRED] Not being a queue is a decision (D-b2), so a wake is not a message and a waiter must not consume it (`docs/signal-wait-design-2026-12-18.md:108`).
[INFERRED] The one way to miss an advance is to read the cursor after the source: read it first, as the join path does (`tools/workspace/worker_thread.py:11567-11576`).
[INFERRED] The payload is a doorbell, never the answer (I1): re-read the record and let the record decide (`tools/workspace/worker_thread.py:11560-11565`; `docs/signal-wait-design-2026-12-18.md:150-157`).
[PLAN] Do not assume the bus is the only path: on absence or an exception the join falls back to `wait_for_change` (`tools/workspace/worker_thread.py:11734-11746`).
[INFERRED] Do not read `channel_scope_refusal` as an enforcement point: it is a function a tool calls, not a gate at the bus (§3.2).
[INFERRED] The 2026-12-18 design predates its own code and says no symbol named `signal_bus` exists (`docs/signal-wait-design-2026-12-18.md:37`); the inner-signalling bus is intent, not built (`docs/DESIGN_INNER_SIGNALLING.md:445`, `:737`).
[PLAN] Six test files carry these names by grep only; nothing here claims what they assert (`tests/test_signal_bus.py`, `tests/test_job_registry_wake.py`).

## 6. The knowledge base, the evidence gate and the size ratchet

### 6.1 The shape of the KB

[MEASURED] The workspace KB is `.thoughtmachine/knowledge/`; the global one is `~/.thoughtmachine/global/`, with `system/` and `user/` subdirectories (`tools/knowledge_base.py:437-445`).
[MEASURED] `scope` defaults to `workspace`, and `global` is read-only in practice: its description says writes are refused there (`tools/knowledge_base.py:592-599`).
[MEASURED] The refusal runs after the permission gate and before any disk touch, so a refused global write creates nothing (`tools/knowledge_base.py:695-701`, `:742-753`).
[MEASURED] A domain is any `.md` under the KB root: the six-name registry answers first (`tools/knowledge_base.py:859-865`), then one recursive discover walk resolves everything else, nested pages included (`:867-883`).
[INFERRED] Read the domain list as the tree, not as six legacy names: the registry is shorthand, and everything the discover walk finds is addressable by its path key.
[MEASURED] The split is by owner and reader: `project/` holds status, roadmap, doctrine and audit findings, `personal/` holds lessons, bug logs and session transcripts, plus `archive/` (`docs/KB_POLICY.md:12-13`).
[MEASURED] One class, one home: the content-class table names a home, cadence and owner per class and calls a second site a bug (`.thoughtmachine/knowledge/project/KB_MAP.md:15-16`, `KB_MAP.md:21-51`).
[PLAN] Before writing, find your content's row; if none fits, the content either belongs to an existing home or it is a new class that earns a row first (`.thoughtmachine/knowledge/project/KB_MAP.md:62-65`).

### 6.2 The write gate in practice

[MEASURED] The gate reads the text, not the intent: one line must open with a known class in brackets, then a space or tab, then the claim (`tools/knowledge_base.py:1568-1571`).
[MEASURED] Three writers call it before opening the file: `create_domain` on the description (`tools/knowledge_base.py:1245-1249`), `append` on the entry (`:1684-1686`), `update` on the replacement (`:1935-1939`).
[MEASURED] A refusal is a returned error, not a write: the contract is a byte-identical file and the message says "nothing was written" (`tools/knowledge_base.py:1564-1566`, `:1612-1621`).
[MEASURED] Four refusals, four defects named: a bracket with no claim behind it, a bracket naming an unknown class, a known class inside a sentence or in backticks, and no tag at all (`tools/knowledge_base.py:1595-1621`).
[REFUTED] A tag inside a sentence, a tag in backticks, a lower-case `[measured]` and a tag with nothing after it each classify nothing (`tools/knowledge_base.py:477-480`; the class tuple is §2.1's).
[MEASURED] The escape hatch is an env var, not a config key, and the code says why: `TM_KB_EVIDENCE_OFF=1` or `true` skips the gate, since a minute off and a workspace that never enforces are different decisions (`tools/knowledge_base.py:1573-1582`).
[PLAN] Write the tag and the claim on the same line and let the refusal teach you the shape; do not spend the escape hatch on a note the gate was right to refuse.

### 6.3 The ratchet in practice

[MEASURED] The ceiling is per file, from a tracked JSON map whose `files` entries are byte ceilings; it is version 1, recorded_at 2026-12-16 (`scripts/kb_size_baseline.json:2-4`, `:5-7`).
[MEASURED] Growth past a baselined path's ceiling is `grown`, one of exactly two outcomes that fail `--strict`; a file with no ceiling yet fails `oversized-new` past the admission limit (`tools/kb_size_ratchet.py:9-13`).
[MEASURED] Remedy one is the split, its command built in one place so the audit, the write seam and the refusal record cannot drift: the split tool with `--target-bytes` and `--apply` (`tools/kb_size_ratchet.py:73-75`, `:147-159`).
[MEASURED] Remedy two is archival: it moves only dated `## YYYY-MM-DD` blocks older than `older_than_days` into `_archive/`, leaving structural headings live and skipped (`tools/knowledge_base.py:1785-1793`).
[MEASURED] Remedy three is a dated overage: a declared path may exceed its ceiling up to the size declared, but only until the expiry date; an expired declaration excuses nothing and reports as `overage-expired` and `grown` (`tools/kb_size_ratchet.py:22-27`).
[INFERRED] Re-recording is not a fourth remedy: a routine re-record HOLDS every ceiling, and a raise needs a named path or a force (`tools/kb_size_ratchet.py:32-39`), so a moved baseline is a decision, not a rerun.
[MEASURED] The baseline is tracked, and a guard test demands a committed entry for every scoped tracked KB page: an unlisted page is a hole every clone reads as nothing to guard (`tests/test_kb_baseline_tracked_guard.py:213-218`, `:226-233`).
[MEASURED] Absence is fail-closed: a baselined file the scan cannot see is CARRIED at its ceiling, because in a linked worktree the KB holds only what that worktree created (`tools/kb_size_ratchet.py:15-17`, `:785-793`).
[PLAN] A refusal met in a linked worktree is recorded, not worked around: record the baseline where git is on PATH or move the page under `_archive/`, never `--ratchet-bless` (`tests/test_kb_baseline_tracked_guard.py:204-209`).
[INFERRED] A page at its ceiling cannot lawfully take one more dated note (§4.3), and no append is refused for size because the tool never imports the ratchet (§2.1): the budget binds at the audit.

### 6.4 Addressing and hygiene

[MEASURED] Domains resolve case-insensitively: a second pass retries both shapes ignoring case and returns the REAL on-disk key, and an ambiguous match returns nothing (`tools/knowledge_base.py:867-880`, `:393-429`).
[MEASURED] `append` adds one entry under a `## YYYY-MM-DD — <summary>` heading, or as-is when the entry carries its own `## `; `update` replaces a named section; `create_domain` writes a new page (`tools/knowledge_base.py:1626-1631`, `:456-462`).
[MEASURED] `append_section` inserts under a named `## ` heading rather than at the end, so a journal stays append-only beside structural sections (`tools/knowledge_base.py:1630-1631`, `:577-580`).
[MEASURED] `report_friction` appends one line to the workspace friction ledger and rewrites nothing, exempt from the gate because a friction line is not knowledge (`tools/knowledge_base.py:1746-1751`, `:1578-1579`).
[MEASURED] Field notes are a different ledger: one row per real KB session goes to `.thoughtmachine/knowledge/project/kb_field_evaluation.md`, its own rubric read first, and a limitation that stopped you mid-task is a friction line (`tools/knowledge_base.py:483-486`).
[MEASURED] A new KB page is invisible until its own `.gitignore` negation line lands, so page and negation are one change (`.thoughtmachine/knowledge/project/MACHINERY_NOTES.md:34`, `.thoughtmachine/knowledge/project/KB_MAP.md:18-19`).

### 6.5 What the KB is not

[REFUTED] The KB is not a snapshot: each page's front matter names a `last_verified`, the artefacts it was `verified_against` and an `expires_when` date or `never` (`.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md:1-7`).
[MEASURED] Those keys are what let a page fail loudly: a tier-2 page whose `verified_against` file changed on or after `last_verified` may no longer hold, and a passed `expires_when` is an expired finding (`scripts/kb_audit.py:10-16`).
[INFERRED] When the KB and the living source disagree the source wins and the page is under audit: the freshness check asks git what happened to the artefact, not the page (`scripts/kb_audit.py:10-13`).
[MEASURED] The KB's own badges are the tell: `list` with `tree=true` renders `[tier | staleness | owner]` per file and omits absent segments rather than guessing (`tools/knowledge_base.py:2322-2328`, `:454-455`).
[MEASURED] And the check behind "stale" needs git: without it the section says UNMEASURED and the run exits 2, so a clean-looking KB can be unmeasured rather than fresh (`scripts/kb_audit.py:41-49`).
[MEASURED] The KB has already lost a locked contract silently: `KB_SCHEMA_V2.md` was absent from the tree and the re-recorded baseline no longer named it, noted as "the ratchet protects bytes, not theorems" (`.thoughtmachine/knowledge/project/MACHINERY_NOTES.md:27`).
[INFERRED] Read a `[PLAN]` row as intent rather than as a gate: the schema page said its ten rules were unenforced at its own `last_verified` (`.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md:14`, `:19-21`; §2.1).
[PLAN] Cite the code or the test that proves a claim rather than the KB page that asserts it; a KB cite is a pointer to where the argument lives, never the measurement itself.


## 7. The resource arc: scope, gate, port, audit, job, receipt, residual

### 7.1 The seven stations in one pass

[MEASURED] The arc is named as a shape before it is built: "definition -> gate -> port -> audit -> job -> receipt -> residual, recorded as a KB contract entry" (`docs/engineer-plan-2026-12-18-resource-arc.md:33`).
[MEASURED] The contract entry exists at `.thoughtmachine/knowledge/project/resource_arc_contract.md`: seven stations in call order with Residual "a station of the contract, not a footnote" (`resource_arc_contract.md:31`), and one section per station (`resource_arc_contract.md:35`, `:49`, `:63`, `:79`, `:87`, `:95`, `:109`).
[INFERRED] Each station is one question a resource has to survive: Definition what may be spawned, Gate who may ask, Port whether the ask runs, Audit whether it happened, Job how it is addressed later, Receipt what proves it, Residual what nothing can prove.
[MEASURED] Exactly one resource is built end to end and it is the solver: a frozen `SolverDefinition` (`tools/host_solver_tool.py:107-108`) on the `host-trusted` placement (`:65`) with grain `host_bash` (`:71`) and a 300 s default (`:75`).
[MEASURED] A solver call chooses values, never the program, the door or the authority: executable, placement and grain are fixed at definition time (`tools/host_solver_tool.py:111-113`).
[MEASURED] The PRs that built these slices are §2.6's list; this section spends its bytes on what each station means rather than on who shipped it.
[MEASURED] The design's own order is scope ladder first and the two-axis gate second, because "the gate needs to know what grains/resources exist before it can be two-axis" (`docs/engineer-plan-2026-12-18-resource-arc.md:22`).
[INFERRED] Read the seven stations as a chain of fail-closed refusals, not a pipeline: each station can refuse on its own, and the arc is as honest about the stations that cannot refuse as about the ones that can.

### 7.2 Definition and Gate — what may be spawned, and who may ask

[MEASURED] Definition is a ladder of three labelled layers in one module: `global definition`, `workspace import`, `workspace import revision` (`tools/resource_registry.py:40-42`).
[MEASURED] `resolve_resource` walks it in that order and returns a typed `ResourceRefusal` naming the layer that refused (`tools/resource_registry.py:137`, `:147`, `:160`, `:175-186`).
[MEASURED] An import is a bare reference pinned to a content hash and carries no override (`tools/resource_registry.py:13-14`), held in the workspace config.json key `resources`.
[MEASURED] The pin is a hash over the definition's frozen fields, so any field changing changes the hash and the pinned import stops matching (`tools/resource_registry.py:51`, `:54-58`).
[MEASURED] Both layers are read at the moment of use and never cached (`tools/resource_registry.py:16-20`), and a changed or removed global definition refuses instead of re-resolving (`:22-24`).
[INFERRED] So a workspace's authority over a resource is a PIN, not a copy: there is nothing local to shadow the global definition, and a global revocation reaches every workspace on the next call.
[MEASURED] The ladder has two rungs and no session rung: `resolve_resource` consults the global definition, then the import, then the pinned revision (`tools/resource_registry.py:142`), though W11's ladder is global, workspace, session (`docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md:35`).
[MEASURED] Gate has three audiences with three tables: the nine-key catalog (`security/resource_catalog.py:142-152`), the workspace ceiling's ten-entry name map (`security/security_gate.py:222-233`) applied at `apply_workspace_ceiling` (`:292`), and the port's narrower `AUTHORIZED_VALUES` (`thoughtmachine/host_port.py:109`), which refuses an unlisted grant (`:1115`).
[MEASURED] The catalog has no `resource` key (`security/resource_catalog.py:142-152`), so a resource is gated by borrowed rows — the solver borrows `host_bash` (`tools/host_solver_tool.py:71`) — while the container record's four lifecycle classes do include one named `resource` (`thoughtmachine/container_record/models.py:56-59`), an unknown class failing closed (`thoughtmachine/container_record/lifecycle_policy.py:221`).
[INFERRED] Those are two vocabularies sharing one word: a resource is a lifecycle class on a container record today and not a permission grain, which is why naming one gate for a resource call is a cross-layer claim.
[MEASURED] The workspace ceiling is not the last word: `workspace_allows_host_resources` reads fail-closed and only the JSON boolean `true` enables host resources (`tools/host_resource_policy.py:10-14`, `:61`).
[PLAN] A dedicated `resource` grain is ruling 1's deferred decision, kept out of slice 1 so the grain vocabulary is not widened twice (`docs/engineer-plan-2026-12-18-resource-arc.md:15`); the two-axis gate that would consume it is W11 §4 (`docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md:81`).

### 7.3 Port — the one door a resource is executed through

[MEASURED] The Port is `thoughtmachine/host_port.py`: a normative inventory of seven spawning modules (`:16-22`) whose second row says `SandboxedExecution` "does NOT call host_run()", so the kill switch, cwd containment and audit trail "do not apply on that path" (`:17`).
[MEASURED] One preflight serves both doors: `_preflight` runs checks (1)-(10) "in the fixed order, then the PRE audit row" (`thoughtmachine/host_port.py:996`, `:1013`) and is shared by `host_run` (`:1304`) and `host_run_async` (`:1549`).
[MEASURED] `credential_ref` is declared on the definition and inert there (`tools/host_solver_tool.py:123-126`): the port gates it behind the `credential` grain's `use` level (`thoughtmachine/host_port.py:1188-1201`) and refuses every other value by name.
[MEASURED] The resolution happens inside the preflight, before the PRE row, so a missing vault entry refuses with no allow line standing for a call that never ran (`thoughtmachine/host_port.py:1250-1266`, `_credential_env` `:1258`).
[MEASURED] The PORT is the one place a secret becomes environment: the inherited copy is taken at `:1242`, credential-shaped inherited keys are stripped unless `credential_inject` (`:1244-1247`, sorted `:1248`), and the resolved entry is merged at `:1290-1291`.
[MEASURED] `network_allowlist` is declared and then refused by name in both places (`tools/host_solver_tool.py:606-611`, `thoughtmachine/host_port.py:1222-1232`), a mirror rather than an accident (`tools/host_solver_tool.py:607-609`), and the containerized default stays `network_mode='none'` (`infra/resource_container_manager.py:33-35`).
[MEASURED] Pause and stop are port primitives on both doors: the events on `host_run` (`thoughtmachine/host_port.py:1320-1321`) and keyword-only on `host_run_async` (`:1564-1565`), with STOP beating pause (`tests/test_host_port_stop.py:306`).
[MEASURED] One path skips the audited port entirely: `MCPServerConnect` requires `mcp:connect` (`tools/mcp_server_connect.py:57`) and runs `SandboxedExecution` (`:93`, `:99-102`), the row the inventory marks as outside the kill switch and the audit trail (`thoughtmachine/host_port.py:17`).
[INFERRED] So "the one host door" is a claim about the seven inventory rows only, and an MCP-backed resource inherits that gap.

### 7.4 Audit — the row that proves the call happened

[MEASURED] Audit's rule is stated in the docstring and enforced in code: "no log, no action" — an unresolvable or unwritable audit location refuses the call with `PermissionError` and nothing is executed (`thoughtmachine/host_port.py:65-72`).
[MEASURED] The trail is one JSONL file, host_port_audit.jsonl (`thoughtmachine/host_port.py:153`), named through `$HOST_PORT_AUDIT_DIR` or the vault log root (`:156`) and resolved by `_audit_path` (`:503`).
[MEASURED] A call is two rows: the PRE row through `_write_audit_or_refuse` (`:563`) before the child starts (`:1270-1288`), the POST row through `_write_audit_after_run` (`:571`) after the run (`:1532`).
[MEASURED] The async handle has its own single-writer POST in `_finalise` (`thoughtmachine/host_port.py:408`, `:441`), so the literal `"event": "post"` occurs exactly twice in the module (`:424`, `:1514`).
[MEASURED] The PRE row is a receipt for what the port did to the environment: `credential_inject` (`:1283`), `credential_ref` (`:1284`), `credential_key_names` (`:1285`) and `stripped_env_keys` (`:1286`) — the entry's NAME, never its value.
[MEASURED] Both asymmetries are pinned: a writable audit writes one PRE and one POST (`tests/test_host_port_audit_fail_closed.py:160`), and a POST failure after the command ran says so rather than returning a silent result (`:199`, `thoughtmachine/host_port.py:71-72`).
[INFERRED] A PRE with no POST is therefore a valid state and not a lost row: "the call happened" is provable and "the call finished" is not (`tests/test_host_solver_async_no_pause.py:367`).
[MEASURED] The audit destination is where a resource's history actually lives, which is what lets Job and Receipt claim different things (`thoughtmachine/host_port.py:503`, `tools/workspace/job_registry.py:446-450`).

### 7.5 Job and Receipt — how it is addressed later, and what proves each claim

[MEASURED] A long-lived resource is addressed by an id: the solver returns a `job_id` (`tools/host_solver_tool.py:220`) and keeps unfinished runs in a module-level map, an entry leaving when the watcher sees the wait return or the session release kills it (`:229-232`).
[MEASURED] The registry's waiter is the wake primitive: `wait_for_change(timeout)` (`tools/workspace/job_registry.py:471`) and its docstring's rule that callers "must never `time.sleep`-poll the store again" (`:477`), pinned by `tests/test_job_registry_wake.py:1`.
[MEASURED] The registry states its own limit: the completion log "lives in process memory only", so a sequence gap means a declared eviction or a different process, never a silently lost record (`tools/workspace/job_registry.py:446-450`).
[INFERRED] A job id is a claim about the live process: `host_run_async` returns a `HostRunHandle`, not an id (`thoughtmachine/host_port.py:1567`), and only the on-disk container record outlives a restart (`thoughtmachine/container_record/models.py:56-65`).
[MEASURED] Receipt is its own station because a claim without a test that can fail is not a claim; the door inventory is itself such a test (`tests/test_host_execution_door_inventory.py:1`).
[MEASURED] The gate's receipts: an unknown grain and an unlisted grant refused before any spawn (`tests/test_host_port_async.py:214`, `:223`), and the two-axis value pinned at every session gate (`tests/test_two_axis_policy_deny_wire.py:1`, `tests/test_permission_axis.py:1`).
[MEASURED] The port's receipts: the PRE row written before the child starts and a refusal when no audit destination resolves (`tests/test_host_port_async.py:331`, `:349`); pause abandoning the wait without killing (`tests/test_host_port_pause_signal.py:202`) and stop beating pause (`tests/test_host_port_stop.py:306`).
[MEASURED] No test was run for this section: the receipt here is the test file and the assertion read at this commit, never a green run, and a receipt that was not executed is weaker than one that was.
[PLAN] A unified resource receipt — one record an operator reads per resource call — is not built: what exists is a PRE/POST pair in host_port_audit.jsonl plus the tests that pin the pair (`thoughtmachine/host_port.py:153`, `:1270-1288`).

### 7.6 Residual — what the arc does not do, and says so

[MEASURED] Residual is a station of the contract, not a footnote (`.thoughtmachine/knowledge/project/resource_arc_contract.md:31`), and the contract closes by calling the arc "documented end to end but built only for Definition, Port and Audit" (`resource_arc_contract.md:121`).
[MEASURED] No `resource` grain exists (`security/resource_catalog.py:142-152`), so no `resource:<level>` value can be written and the gate runs on borrowed rows (`tools/host_solver_tool.py:71`).
[MEASURED] The scope ladder has no session rung (`tools/resource_registry.py:137-146` walks global, import and revision only), so the third rung of W11's ladder is unbuilt (`docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md:35`).
[MEASURED] No per-destination network allowlist is honoured: the containerized default is `network_mode='none'` (`infra/resource_container_manager.py:33-35`), the vocabulary is the four `network` levels (`security/resource_catalog.py:146`), and the host-trusted layers refuse a non-empty list by name (`thoughtmachine/host_port.py:1222-1232`).
[MEASURED] MCP connects bypass the audited port (`tools/mcp_server_connect.py:99-102`; the row is named at `thoughtmachine/host_port.py:17`): an MCP-backed resource has no kill switch or audit trail on that path.
[MEASURED] "The call happened" is provable, "the call finished" is not: the registry is memory-only (`tools/workspace/job_registry.py:446-450`) and an abandoned async run writes no POST row (`tests/test_host_solver_async_no_pause.py:367`).
[MEASURED] The per-job wait is still global, not keyed: `wait_for_change` takes one timeout and no job id (`tools/workspace/job_registry.py:471`), which the plan lists as remaining work (`docs/engineer-plan-2026-12-18-resource-arc.md:44`).
[MEASURED] One residual has closed since the plan named it: pause/stop on `host_run_async` was "the named residual" (`docs/engineer-plan-2026-12-18-resource-arc.md:31`), and the async door now carries both events (`thoughtmachine/host_port.py:1564-1565`).
[REFUTED] The KB contract's own anchors have drifted: it cites `class SolverDefinition` at `tools/host_solver_tool.py:103` (now `:107-108`), the grant refusals at `tests/test_host_port_async.py:212`/`:221` (now `:214`/`:223`), and calls the async door event-less (`.thoughtmachine/knowledge/project/resource_arc_contract.md:75`) when `thoughtmachine/host_port.py:1564-1565` carries both events and `tests/test_host_solver_async_no_pause.py:283` — the file name included — now asserts they are there.
[INFERRED] Read the arc as three built stations and two open joints: Definition, Port and Audit stand on their tests, while Gate (no grain, no session rung) and Job (no durable id) are where the design's open questions still bite (`docs/w11-resource-scope-and-two-axis-plan-2026-12-18.md:179`).
[PLAN] The next honest step is the one the plan orders first, the scope ladder's session rung (`docs/engineer-plan-2026-12-18-resource-arc.md:22`), not an eighth station.

## 8. Roadmap, residuals and known holes

### 8.1 The roadmap and the queue as the KB states them

[MEASURED] The V3 roadmap is owned by the main engineer, is active and supersedes project/battle_plan.md (`v3_roadmap.md:12`), and is "source of truth for: branch sequence, ownership, phase gates" (`:15`), updated at phase boundaries only and not per merge (`:14`).

[MEASURED] Its frame is three pillars, Provable, Comprehensible and Ownable (`v3_roadmap.md:27-29`), carried on two parallel tracks, a horizontal Foundation that makes the machine provable and a vertical Product that makes it useful (`:33-34`), with Foundation gating Product at checkpoints rather than as a blocker (`:36`).

[MEASURED] The work §7 describes is Phase C, "Resource foundation" (`v3_roadmap.md:110`), whose two ordered rows are workspace base-image setup and "Resource catalog: define / import / gate" (`:117-118`); Phase D, "Resource surface", is the welcome session and the Resource Factory (`:131`).

[MEASURED] What the roadmap orders next is design passes and not builds: W4 Auth Boundary, "design pass first; no code until the decision is recorded" (`v3_roadmap.md:254`), then a Worker Lifecycle Design Pass (`:271`) and a Resource Composition Design Pass (`:280`).

[MEASURED] The active queue is a different file holding a different concept: `PRIORITIES.md` says in terms that it is not `vision_ledger.md`'s five standing commitments, that the two are different files with different names, and that neither may be renamed into the other (`PRIORITIES.md:12-15`).

[MEASURED] The roadmap's operator priority list is gone: the `V3 ORDER` section was uncommitted at restore time and "is not recoverable from git/workspace", the 1-14 status list survives only in personal/task_tracker.md, and the file asks for the section to be re-supplied from the host side (`roadmap.md:12`).

[MEASURED] The section carrying "Next, in order" is itself gitignored, so it is "not visible in any branch and will not appear in a PR"; the branch-visible vehicle for that pointer is named as project/operator-dashboard.md (`v3_roadmap.md:287-289`).

[MEASURED] The live status banner still advertises "**Next:** Phase 10 (EM-Solver / Resources)" (`status.md:20`) while the queue records that no Phase 10 section exists and that the prior handoff "hallucinated" it (`PRIORITIES.md:184`).

[MEASURED] The queue also records that this correction block contradicts the file, because an active C25 entry does sit in the Active list, and that "one of the two must go. Not edited here - a ruling decides that" (`PRIORITIES.md:448-451`), so the KB's own statement of what comes next is not yet adjudicated.

### 8.2 Known holes, each with its ledger

[MEASURED] `execution_tooling_limitations.md` is the standing defect ledger: nineteen limits, each one line of what was measured and one of the fix, with expiry keyed to the fix rather than to a date (`execution_tooling_limitations.md:10-16`).

[MEASURED] `/var/tmp` is not writable inside code execution: only `/tmp` and `/home/agent` are tmpfs, no repository code sets `TMPDIR`, and a `mkdir` under `/var/tmp` fails `EROFS` and surfaces as a vitest `ENOENT` (`execution_tooling_limitations.md:20-26`).

[PLAN] The recorded fix for that is one line in the shipped default Dockerfile, `TMPDIR=/tmp` in `resources/default_dockerfile.txt`, so the workaround does not depend on every caller remembering it (`execution_tooling_limitations.md:28-31`).

[PLAN] `git_write worktree_remove` must refuse a worktree that holds ignored-but-present files unless `force` names them, and return the ignored inventory: measured on `.worktrees/a1-kb-baseline-fold`, a git-clean tree whose 328 gitignored files under `.thoughtmachine/` a removal would have deleted with no git-level check reporting them (`execution_tooling_limitations.md:148-151`).

[MEASURED] The code-runner timeout path kills and drops the container before its output is drained, so a timed-out run comes back as `exit_code=-2`, `timed_out=True` and an empty `stdout`, where the interrupt path already drains partial output (`execution_tooling_limitations.md:35-42`).

[MEASURED] The ~280s per-call ceiling blamed for those lost runs is not in this repository at all: no occurrence of 280, and `DockerCodeRunner.timeout` defaults to 30 (`execution_tooling_limitations.md:40-42`).

[MEASURED] Pausing a `host_bash` call returns `outcome: "paused"`, `exit_code: null` and empty streams while the command keeps running on the host; the audit line records only that the wait was abandoned, never the eventual exit status (`execution_tooling_limitations.md:368-375`).

[PLAN] The options recorded for that pause hole are options only, no code: record the abandoned run and, where the port can still reach it, its exit status; refuse a pause for side-effecting commands; or accept it as residual (`execution_tooling_limitations.md:382`).

[MEASURED] `docs/` is a catch-all ignore: every design deliverable needs its own `!docs/<file>` negation, and a doc written without one is never staged, dies on the next clone and is destroyed first by `git clean -xdf` (`PRIORITIES.md:220`).

[MEASURED] `git_read` selectors are silently ignored - `log`, `rev_parse` and `show_file` ignore `commit`/`ref` and return HEAD - so an agent can report SHAs that never contained the work (`PRIORITIES.md:165`).

[MEASURED] The pre-commit hook gates ~630 of ~6482 tests, so roughly 90% of the suite is not gated at commit (`PRIORITIES.md:163`).

[MEASURED] The host-port kill switch scans `tools/**` only: `tests/test_host_port_kill_switch.py:53` still reads `SCAN_ROOTS = ("tools",)`, so a module under `thoughtmachine/` can reach the host process surface without the AST guard ever considering it (`PRIORITIES.md:309-310`).

[MEASURED] An interrupted render still reports itself as a crash: `visual_tool.py` drops the `reason` and returns "visual: the renderer exited with code None." to the model, which reads as a renderer failure rather than an operator cancel (`PRIORITIES.md:496`).

### 8.3 Parked, planned and unowned

[MEASURED] C75 is the parked guard: the ruling keeps the AST no-tool-wrapping invariant as wanted and bands the guarantee aspirational, but the guard sits in a scratch path that nothing collects, so "wrapping is guarded" stays unproven until the guard is moved to a test path and lands green (`PRIORITIES.md:527`, `HANDOFF.md:62`).

[MEASURED] The auth boundary is an unfilled decision rather than a queued build: of 85 HTTP routes, 82 have no caller gate (`v3_roadmap.md:255`), and the design ticket holds two ruled candidates with "status *open - placeholder" (`:266`).

[MEASURED] The worker lifecycle hole is one design question behind two tickets: `tools/workspace/worker_timeout.py` "has zero callers", and `_action_spawn` records no parent, so stop cannot cascade and a spawned worker outlives its parent only by luck (`v3_roadmap.md:274`, `:276-278`).

[PLAN] Two residuals of the solver slice are recorded as plans and not code: a solver can outlive its session if the kill cannot finish inside its grace window (`resource_model_design_2026-12-17.md:68`), and `host_run_async` never drains the child's stdout/stderr pipes, so a chatty solver can block once the pipe buffer fills (`:70`).

[INFERRED] Read the queue accordingly: unproven on tool wrapping, unfilled on the auth boundary, planned on every ledger entry above, and unowned on the teardown-timeout survivor.

[INFERRED] Read §7.6 for the resource-arc residuals - the missing grain, the missing session rung, the unhonoured network allowlist, the MCP bypass and the memory-only registry - rather than looking for them again here.

## 9. User context: what the operator has told us

### 9.1 The model the operator thinks in

[MEASURED] The office model is recorded as a confirmed preference: workspace/office, session/employee, worker/intern, persistent container/machine, resource/gated room (`.thoughtmachine/knowledge/_archive/project/operator_observations_2026-12-17.md:364`).
[MEASURED] The same block fixes the three-layer structure his view is built on - Layer 1 Global, Layer 2 Workspace page, Layer 3 Session view (three panels) (`operator_observations_2026-12-17.md:372`) - and that the workspace is its own page, not a panel in a session (`:373`).
[MEASURED] Import is the join the model is made of: global is a catalog, workspace is the imported set, session or worker is what "this employee/intern can use, bound by permissions + ceiling" (`operator_observations_2026-12-17.md:346`), and only workspace-imported items appear in a worker's picker (`:347`).
[MEASURED] Session construction is recorded as one equation: mode (sysprompt + tools) + defaults (core params + provider) + user-set permissions + workspace-imported resources/workers, bound by the workspace ceiling (`operator_observations_2026-12-17.md:355`).
[MEASURED] A persistent container is a machine and the cap is set by that reading: persistent is "office machines," not scratch, capped 2-6 per workspace to "avoid UI overwhelm AND discourage lazy container creation" (`operator_observations_2026-12-17.md:86-89`), so "6 containers in my workspace" means six office machines, not six counting the git room and dead scratch (`:93-94`).
[INFERRED] Treat that vocabulary as the name for the objects, not decoration: the entry is headed "operator + Main" (`operator_observations_2026-12-17.md:361`) and records the model as confirmed (`:364`).

### 9.2 Where the operator has said no

[MEASURED] The permission matrix is refused in his words: "Do NOT build a full session×container permission matrix. Common case is matching grants; matrix serves a rare case and costs real complexity." (`operator_observations_2026-12-17.md:332`).
[MEASURED] Session-to-session guarding is refused the same way: "No session-to-session guarding. Everyone in a workspace is friends. Sticky notes on containers are the social mechanism." (`operator_observations_2026-12-17.md:337`).

[MEASURED] Per-session container tracking is refused with its reason: the cross-session state machine "is explicitly rejected as a nightmare. Simpler is correct." (`operator_observations_2026-12-17.md:442`).
[MEASURED] Locking tools to a mode is recorded as his own earlier idea withdrawn: "Tools cannot currently be changed by user. Was called 'a stupid idea' in retrospect." (`operator_observations_2026-12-17.md:386`).
[MEASURED] Polling is refused: the operator ruling of 2026-10-05 is that the orchestrator has no sleep tool, so polling "is a busy loop that burns context without bound and cannot be stopped once started," and the rule is blocking worker calls only (`.thoughtmachine/knowledge/project/working_agreements.md:345`).

[INFERRED] The five refusals lean the same way - the simple mechanism over the general one - and three say so in recorded operator words, not by inference (`operator_observations_2026-12-17.md:332`, `:337`, `:442`).

### 9.3 What the operator has asked the machine to do

[MEASURED] The critical-token-warning request of 2026-10-17, relayed through Main Gen 38: the warning must "appear with each attempt to call a tool when in critical token state. Otherwise the agent tends to forget how he can get out of the tool restrictions (that is: by summarizing). The message should turn up every time, not just once." (`operator_observations_2026-12-17.md:4-7`).
[MEASURED] Plan adherence, recorded verbatim: "Lets stick with the plan, but not forget about stuff." (`operator_observations_2026-12-17.md:143`), with nothing above it ultra urgent - the queue order stands and the note is recorded "so it is covered soon, not jumped" (`:144-145`).
[MEASURED] The lifecycle compass of 2026-10-21: "the 'who takes care of the lifecyle' lens we now look at the machine" - three questions asked of every artifact, who writes it, who owns it, who deletes it, and any answer of "nobody" is the defect (`.thoughtmachine/knowledge/project/operator_observations.md:901-913`).

[MEASURED] Ownership of the editors is stated once and plainly: "Operator preference: users can edit; this is their machine." (`operator_observations_2026-12-17.md:390`).
[MEASURED] The red-team phase before V3 is required "from the operator's V3 dispatch," and the operator schedules it (`operator_observations.md:1081`, `:1083`); the same entry records that "the operator has ruled that workers inherit the Session Grant and that footprints must be deleted" (`:1085`).
[MEASURED] A state claim is not taken on report: he said "CI green", the seat relayed it and the PR merged on `UNSTABLE`; every "CI green" from any source is now verified with `gh pr checks <N> --required` before it is relayed or used as a gate (`working_agreements.md:649-653`).

### 9.4 What the operator doubts, and what he has left open

[MEASURED] The Engineer-mode coupling is doubted by the operator: the pairing of one tool preset with one prompt is "what is being questioned, not the mode's existence" (`.thoughtmachine/knowledge/project/product_decisions.md:37-40`), and the UI badge he reports is his description, not a measured artefact (`product_decisions.md:30-35`).
[MEASURED] The direction he is considering is ONE general system-prompt family, Engineer mode differing by RANGE rather than by TOOLS - "longer-range work, the operator not doing the legwork" - with tool choice belonging to the user (`product_decisions.md:42-49`).

[MEASURED] None of it is built: no code, no ticket, and whether the badge and the tool lock go together is undecided (`product_decisions.md:51-55`).
[MEASURED] Three rulings are open - idle-stop ack honesty, the CI advisory-vs-blocking flip, and keep-or-revert plain-text-while-streaming - and the publication-tier contradiction "needs an operator ruling" (`status.md:235`, `:237`).

### 9.5 Agent vocabulary that is not an operator quote

[MEASURED] "panel of things" appears in an agent's plan document as a UI strand heading and a next-sprint item (`docs/engineer-plan-2026-12-18-resource-arc.md:56-57`, `:72`); the plan is an agent document recording the engineer's message (`:3-4`), with the operator's word on it as "I think his plan is good" (`:6`).
[MEASURED] "sleep = join with user/signal" appears in the same plan three times (`:31`, `:41`, `:69`), and the phrase "I tell the agent a thousand times" appears there as the engineer's stated target for the brief slice (`:51`).

[INFERRED] No operator-attributed record of either phrase was located in the KB, so read all three as agent wording: the operator named the plan, not its phrases (`:6`).
[MEASURED] The living source this section's router row names, `.thoughtmachine/knowledge/project/HANDOFF.md`, states how to treat him rather than what he prefers: the Operator "is a relay, not a bash environment" (`HANDOFF.md:95`), heredocs are banned because they mangle his terminal (`:96`), and onboarding reading is one to three 100-150 kB chunks (`:98`).

[INFERRED] Read the first three subsections as the operator's own record and this one as its warning label: his preferences live in `operator_observations.md` and its archived half, and the quotable phrases elsewhere are the engineers' own.

## 10. Corrections appendix

[MEASURED] First job: re-check every `[REFUTED]` line GEN70 carried against the freeze tree.
[MEASURED] Second job: record what GEN71 itself got wrong, or found broken, in the sources it relied on.
[MEASURED] A refutation is re-verified, never inherited: a claim refuted because the code said one thing stops being refuted when the code says another.

### 10.1 GEN70 refutations that still hold at the freeze

[MEASURED] `[OPERATOR-RULED]` is not an evidence class, still: the closed set is the five-token tuple, and the same tuple builds the opening-tag regex (`tools/kb_schema.py:80-86`, `:92-95`).
[MEASURED] GEN70 carried that claim three times (`docs/onboarding/GEN70_MASTER_ONBOARDING.md:30`, `:57`, `:394`) and all three still read true.
[MEASURED] "Pause does not arrive at all" is still false: the Spine states its own refutation (`docs/ARCHITECTURE_SPINE.md:67`) and names the restriction rule that narrows the tool surface so the turn must conclude (`:59-68`).
[MEASURED] The token thresholds are still not in `agent/core/token_counter.py`: 161 lines, `IMAGE_TOKEN_ESTIMATE = 1024` at `:18`, `TokenCounter` at `:82`, no limit or compaction constant in the file.
[MEASURED] The Spine still keeps that refutation beside the constants it cites (`docs/ARCHITECTURE_SPINE.md:85-87`), so the wrong file cannot be taken without the correction.
[MEASURED] There is still no inbox: `mailbox|inbox|pending_report|unread_report|message_stack` has zero Python hits (`docs/DESIGN_STATE_MACHINE.md:227-228`).
[MEASURED] The prompt agrees and says so plainly: "there is no inbox" (`docs/DESIGN_SYSTEM_PROMPT.md:76-77`).
[MEASURED] `thoughtmachine/host_port.py` still carries eight `INVENTORY` rows (`:16-22`), so the "three doors" docstring reading is still the wrong one.
[MEASURED] The KB still quotes a state the code has left behind: "the ONLY module ... permitted to import `subprocess`" survives at `.thoughtmachine/knowledge/personal/bugs_and_fixes.md:341` while the file now reads "one of several modules that do" (`thoughtmachine/host_port.py:49-50`).
[MEASURED] `tools/workspace/worker_runtime.py` still has no tool loop: its 2,174 lines are runtime handles, liveness and age helpers (`:156`, `:362`, `:626`), so an interrupt belongs at the caller, not inside it.
[MEASURED] `CDD` is still not "concept-driven development": a case-insensitive grep for `concept-driven` over this tree returns one file, and it is GEN70's own refutation line.
[MEASURED] The W12 collision still holds: `docs/DESIGN_WORKERS.md:123` heads its W12 "Kill requires an owner and a name", which is not the roadmap's Worker Instances wave.
[MEASURED] Tally: GEN70 opens 15 lines with `[REFUTED]`, `:28` being the tag legend; folding the legend and one repeat leaves 13 distinct claims, 12 of which were re-read here.
[MEASURED] All 12 still stand, none needed weakening, and only the baseline count in 10.2 needed a new number.
[UNVERIFIED] The thirteenth, that the audit ranks nothing and has no severity scale (`docs/onboarding/GEN70_MASTER_ONBOARDING.md:521`), was not re-checked here and is left as GEN70 wrote it.

### 10.2 GEN70 refutations that have since gone stale

[MEASURED] The baseline fold moved under GEN70's feet: `scripts/kb_size_baseline.json` is now 7,747 B and its `files` key holds 160 entries, not the 158 that refutation recorded.
[MEASURED] That is a re-freeze, not a schema change: `version` is still 1 and `recorded_at` is `2026-12-16T15:49:30+00:00`.
[MEASURED] Its shape did not move either: still five top-level keys, still no duplicate key at any level, still no `96` in it, so the refuted claim stays refuted and only the count needs correcting.
[MEASURED] Two cites drifted inside refutations that are still true: `.thoughtmachine/knowledge/personal/bugs_and_fixes.md:591` is now `bugs_and_fixes.md:341`, and `thoughtmachine/host_port.py:45-46` is now `:47-50`.
[MEASURED] A third drifted the same way: `agent/core/tool_executor.py:413-418` now lands on `add_tool_result`, while the cooperative-cancellation comment on interrupting a tool call sits at `:419-420`.
[INFERRED] Nothing in GEN70's `[REFUTED]` set has flipped from false back to true; what changed is the drift, which is the ordinary cost of a refutation that quotes a line number instead of a symbol.

### 10.3 What this generation got wrong, and what it found broken

[MEASURED] GEN71's own briefs named docs/architecture_invariants.md and docs/security_architecture.md as design documents.
[MEASURED] Both are KB pages under `.thoughtmachine/knowledge/project/`, and no file of either name exists in `docs/`.
[MEASURED] Both invariants there are marked `Contract: GAP` (`architecture_invariants.md:45`, `:108`), each naming the tests that pin it and the contract gate that does not run them, so the gap is disclosed rather than hidden.
[MEASURED] `docs/CONTRACTS.md` numbers its contracts 1, 2, 3, 5, 6, 7, 8 (`:29`, `:69`, `:161`, `:226`, `:283`, `:311`, `:347`); there is no Contract 4.
[MEASURED] Nothing in the file explains the missing number.
[MEASURED] The hole sits inside a document that otherwise audits itself: `docs/CONTRACTS.md:394` is a "Known gaps" section and `:446` is "How this document stays honest".
[MEASURED] The security page's ladder-and-count finding belongs to `§3.4` and is not restated here: it predates the per-grain catalog (`security/resource_catalog.py:142-152`) and that section already refuted it.
[MEASURED] The stale sentence has a second copy: `resources/global_kb/security_architecture.md:101` repeats the same "184 automated tests" line, so correcting the KB page alone leaves the claim standing in the tree.
[MEASURED] `KB_SCHEMA_V2.md:78` states the ceilings come from `scripts/kb_size_baseline.json` as "(139 entries, `free_bytes: 16384`)" — the entry count is 160, and only `free_bytes` still matches.
[MEASURED] The same page's B1 cites `L1520-1535` as "the existing single seam" and `L1559` as the write it precedes (`:80`).
[MEASURED] In `tools/knowledge_base.py` those lines are now the read path's summary badge and the evidence-gate section banner.
[MEASURED] The `resource_arc_contract.md` drift — a moved `class SolverDefinition`, moved test lines, an async door that does take events — is `§7.6`'s finding and is pointed at, not re-refuted.
[INFERRED] One failure mode runs through all of these: a page states a count or a line number derived from a tree it was never re-measured against, so every number in this appendix is dated, including the ones just written.

END OF FROZEN SNAPSHOT — GOAL 71 — frozen at dev commit 2860dad4 — this document is not maintained; when it and a living source disagree, the living source wins.
