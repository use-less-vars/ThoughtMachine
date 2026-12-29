---
tier: 2
title: Contract ledger to artefact edges (staleness for contract claims)
owner: infra
last_verified: 2026-12-29
last_verified_at: 2026-12-29T00:00:00Z
verified_against: [.thoughtmachine/knowledge/project/CONTRACTS.md, docs/CONTRACTS.md, scripts/kb_audit.py, tools/kb_schema.py, .thoughtmachine/knowledge/project/KB_SCHEMA_V2.md]
verified_blobs: [.thoughtmachine/knowledge/project/CONTRACTS.md=834f22d6e8453d63da75e6c0dace1b473773d3db, docs/CONTRACTS.md=ee67dba9f44dff9f0e84819f6ade4b71c3ca188a, scripts/kb_audit.py=2b7e935a231c525aff03bc06dbdb3be6770e25ef, tools/kb_schema.py=f284be22593dea08236f0f7c2532e6e140792e73, .thoughtmachine/knowledge/project/KB_SCHEMA_V2.md=ecbb7dc380d28ee105c800eb0ebc896b4049829c]
expires_when: never
---

# Contract ledger to artefact edges

## 1. The ledger today carries claims and no edges

[MEASURED] .thoughtmachine/knowledge/project/CONTRACTS.md is 45 lines, 1707
bytes: tier 1 (:2), owner housekeeping (:3), last_verified 2026-12-03 (:5),
`verified_against: []` (:6), expires_when never (:7); its register is a table
headed `| Claim | Body | Status |` (the Register table) holding only the empty seed row.

[MEASURED] Its "Rules for this file" section: a claim enters as a one-line pointer, never the
body; status is OPEN | GAP | PINNED; a falsified claim becomes
GAP, not deleted; on disagreement docs/CONTRACTS.md wins. None of
that is about artefact identity, so no row names the file it is about.

[MEASURED] The bodies live in docs/CONTRACTS.md - 565 lines, 43327 bytes - as
seven sections: "## Contract 1", 2, 3, 5, 6, 7
and 8 - the numbering skips Contract 4 - then "## Known gaps",
"## How this document stays honest" and "## What CI actually runs ..."
(the heading outline of docs/CONTRACTS.md).

[MEASURED] Field labels at line starts: **Invariant:** x7, **Enforcement site:**
x3 plus **Enforcement sites:** x4, **Mutation-proof test:** x6 plus
**Mutation-proof tests:** x1, **Verdict:** x7, **Mutation gate:** x1. The
vocabulary is under docs/CONTRACTS.md's "Verdict vocabulary" heading (ENFORCED, PARTIAL, GAP) and all seven **Verdict:** lines
(63, 154, 215, 256, 307, 340, 386) open with ENFORCED, so the tally is 7
ENFORCED / 0 PARTIAL / 0 GAP, while word counts are ENFORCED 11, PARTIAL 1, GAP
5 because Known gaps tags items 2, 3 and 7 GAP, items 1, 4 and 6 CLOSED, item 5
untagged. Two are narrower than the tally: Contract 5's **Verdict:** line is ENFORCED BY
MANUAL MUTATION - NOT BY A GATE, and Contract 2's is scoped to
get_effective_permissions and check_required_categories, its other two deciders
being Known gap 2.

## 2. What the audit already measures

[MEASURED] Staleness is per document, not per claim: scripts/kb_audit.py
report_stale takes candidates = documents with tier "2" and a non-empty
verified_against, and per watched path _one_path_verdict clones
doc.meta, swaps verified_against=[rel] - the clone keeps the document's optional
last_verified_at, so the instant reaches every per-path probe - and calls
kb_schema.staleness(probe, repo, runner=_git_runner).

[MEASURED] That verdict comes from tools/kb_schema.py::staleness:
expires_when wins if set; else last_verified and verified_against are required,
or ("unknown", "no last_verified/verified_against"); else the git bound is
last_verified's date, or the optional last_verified_at instant when that key is
present, and an instant that is present and unparseable returns ("unknown",
"unparseable last_verified_at: <value>") with no git call made; else it runs
`git log --since=<bound> --name-only --pretty=format:` (run from staleness); OSError or a
non-zero rc gives ("unknown", "git unavailable") (staleness's git-unavailable branch); the changed set is
intersected with the watched list, yielding ("stale", "N tracked
file(s) changed since <bound>: ...") or ("fresh", "").

[MEASURED] Two granularity facts follow: the watched set is matched against
whole changed-path lines, so a `path::Symbol` spelling never matches (staleness);
and --since takes a date, or the optional last_verified_at instant when that key
is present, never a per-file commit time (staleness). The KB ledger is excluded
twice over - tier 1 (:2), empty verified_against (:6) - which is why a contract
claim cannot go STALE today: the machinery exists and nothing is wired to it.

[MEASURED] Links are checked for reachability only: report_orphans builds
kb_schema.link_graph(kb, roots=DEFAULT_ROOTS) with kb_schema.DEFAULT_ROOTS =
("project/ORIENTATION", "project/LOG") and reports graph["unreachable"]
(report_orphans). scripts/kb_audit.py never calls kb_schema.classify_dangling -
zero occurrences - so there is no dangling-link section; classify_dangling runs
only from tools/knowledge_base.py::_mode_update (and two tests in tests/test_kb_schema.py: test_classify_dangling_splits_external_excluded_and_broken, test_classify_dangling_of_an_empty_graph),
where class "external" - a real file outside the KB root - is not a defect.

[MEASURED] Front-matter validation is shape-only: kb_schema.validate
(named by KB_SCHEMA_V2.md, section "Status: what the code obeys today") checks tier 0-3, a date last_verified,
a list verified_against and an expires_when of date-or-never; the optional
last_verified_at is not checked there at all - validate has no key whitelist, so
the key passes whether or not it parses, and kb_schema.staleness is what reads
it; `{}` validates, so
a path in verified_against is never required to exist at load time.

[MEASURED] The answer to a git-less host is the model to copy: git_usable
returns (False, "git not found on PATH") when shutil.which("git") is None
(its binary probe), and report_stale then returns "unknown" with the candidates as
unverified (report_stale). In this worktree it prints "count: NOT EVALUATED - git
not found on PATH; staleness is UNMEASURED (8 candidate(s) below were not
checked)".

## 3. Design: give each claim an artefact edge

[PLAN] Add a fourth column `Artefacts` to the existing register row
(the CONTRACTS.md Register table) holding repo-relative paths only - `scripts/kb_audit.py`,
`tools/kb_schema.py`: no symbols, no anchors, no globs, because the matcher
compares whole changed-path lines (kb_schema.staleness). It carries paths, not
the invariant body, so the file stays the one-line-pointer ledger (its rule 1) and the
prose body stays in docs/CONTRACTS.md (its "Rules for this file"). The paths belong in the ledger, not
in that file's front matter: docs/ is outside the KB root, kb_schema.discover works
inside the root, and report_stale sees only discovered documents.

[PLAN] Then set the ledger's verified_against (:6) to exactly the union of those
paths. That one edit gives the ledger an edge with no new code: tier 2 plus a
non-empty verified_against makes it a report_stale candidate,
and a commit touching a claimed artefact flips it to "stale" naming the file
(kb_schema.staleness).

[PLAN] The finest resolution available is the whole ledger, not one row:
verified_against is a flat list on a document (kb_schema.validate), so the schema
cannot say "claim 3 watches these two files". The stale message names the
changed artefact (kb_schema.staleness), enough to find the rows listing it, but that
mapping is manual; per-claim staleness would need a per-claim document or a new
structured field, neither proposed here.

## 4. What STALE can honestly mean without git

[MEASURED] This page was written on a host with no git binary, so
kb_schema.staleness can only reach ("unknown", "git unavailable") and
report_stale lists the candidates as unverified: stale and fresh are
both unmeasurable here. An mtime fallback is unavailable too - in a fresh
worktree the mtimes are the checkout second (docs/CONTRACTS.md 1797436236,
tools/base.py 1797436237) - so an mtime comparison would call every linked
artefact changed and every claim stale.

[PLAN] A non-git host must either say UNMEASURED, as the audit does today, or
compare a digest recorded beside the edge against the bytes on disk. The digest
route needs a new field and a writer, so it is a separate change and does not
belong in the Artefacts column.

[PLAN] No fallback may turn "unknown" into "fresh": KB_SCHEMA_V2.md's PLAN entry fixes the
rule that a class moves up only by adding an artefact, never by editing the tag,
and an unmeasured claim reported fresh is that error in another costume.

## 5. Enforcement status, and what this page does not claim

[MEASURED] By KB_SCHEMA_V2.md's section F legend the tag [MEASURED] means a code path refuses
or reports the thing today and [PLAN] means nothing stops it; every proposal
above is [PLAN] and the [MEASURED] lines describe what exists now.

[PLAN] First enforceable step: a test that each path in the Artefacts column
resolves to a real file and appears in the ledger's verified_against - a
link-class check of the kind classify_dangling already computes and the
audit does not yet call. A second step would add a claim-level section to
scripts/kb_audit.py grouping report_stale's per-path verdicts under the rows
listing them; until then the ledger is honest but unread, and the reader maps
"N tracked file(s) changed since <bound>" to a row by hand.

[PLAN] Not claimed here: that any contract is stale or fresh today (unmeasured,
no git); that the Artefacts column exists (it does not); that docs/CONTRACTS.md
carries machine-readable artefact paths (it names code sites in prose only); or
that KB_SCHEMA_V2's evidence classes bind docs/CONTRACTS.md, outside the KB
root.

[MEASURED] Citations on this page name a symbol (module.py::symbol) or a
section title, never a line number (convention 2026-12-25). They are
branch-local, not an interface. This page carries no contract id: once the
CONTRACTS.md Register gains its Artefacts column, one row can point here.

## Re-measurement 2026-12-26 — the ledger gained Contract 9 and Contract 10

[MEASURED] The sentences in section 1 that carry numbers are the 2026-12-16
measurement of docs/CONTRACTS.md and are superseded by the numbers in this
section; section 1 is left as written, not rewritten and not deleted.

[MEASURED] docs/CONTRACTS.md is now 764 lines, 59534 bytes (section 1 measured
565 lines, 43327 bytes). Its heading outline is nine "## Contract N" sections,
in this order: "## Contract 1", "## Contract 2", "## Contract 3",
"## Contract 5", "## Contract 6", "## Contract 7", "## Contract 8",
"## Contract 9: A credential value reaches a child process only through a
grant-checked, name-audited resolution", "## Contract 10: A user-declared
resource can only name authority the vocabulary already has". Contract 4 is
still skipped; Contracts 9 and 10 are the two sections the 2026-12-16 outline
did not hold. After them come "## Known gaps", "## How this document stays
honest" and "## What CI actually runs — and what this document does not claim".

[MEASURED] docs/CONTRACTS.md carries nine **Verdict:** lines today, so the
tally is 8 ENFORCED / 0 PARTIAL / 1 GAP against section 1's 7 ENFORCED /
0 PARTIAL / 0 GAP. The seven sections Contract 1, 2, 3, 5, 6, 7 and 8 keep the
verdict tag they carried on 2026-12-16 — all ENFORCED, with the narrow scopes
section 1 records for Contract 5 and Contract 2. Contract 9's **Verdict:**
opens with `**ENFORCED**` in bold, "for the narrowed claim"; Contract 10's
**Verdict:** opens with GAP ("nothing in the tree can make a definition outside
the shipped set into ..."), and it is the whole of the change in the tally.
Whole-word counts over the file are ENFORCED 10, PARTIAL 1, GAP 6 (section 1
recorded 11, 1 and 5). The verdict vocabulary is introduced by the prose
lead-in "Verdict vocabulary:" rather than by a heading, and still lists
ENFORCED, PARTIAL and GAP.

[MEASURED] The per-contract verdict tags that differ from the 2026-12-16
picture in section 1 are exactly two, and both are on sections that did not
exist then: Contract 9 ENFORCED, Contract 10 GAP. No verdict tag on Contract 1,
2, 3, 5, 6, 7 or 8 moved.

[MEASURED] The other section-start field labels moved with the two new
sections: **Invariant:** x9 (section 1 measured x7), **Enforcement site:** x5
plus **Enforcement sites:** x4 (x3 plus x4), **Mutation-proof test:** x8 plus
**Mutation-proof tests:** x1 (x6 plus x1), **Verdict:** x9 (x7).
**Mutation gate:** is still x1.

[MEASURED] "## Known gaps" still holds seven items and their tags are unchanged
from section 1: items 2, 3 and 7 GAP, items 1, 4 and 6 CLOSED, item 5 untagged.
Contracts 9 and 10 added no known-gap item; Contract 10's GAP is stated on its
own **Verdict:** line, not in that list.

[MEASURED] The first entry of this page's verified_against,
.thoughtmachine/knowledge/project/CONTRACTS.md, exists on disk and is unchanged:
45 lines, 1707 bytes, tier 1, owner housekeeping, last_verified 2026-12-03,
`verified_against: []`, expires_when never; its Register table is still headed
`| Claim | Body | Status |` and still holds one data row, the empty seed row
`| - | - | - |`. It still carries no Artefacts column and no artefact edge, so
section 3 above stays a proposal.

## **Re-measurement** 2026-12-29 - a Contract 10 code-site citation moved

[MEASURED] docs/CONTRACTS.md changed at this head by exactly one line, inside
Contract 10: the line span in its code-site citation for
`web_ui/backend/server.py::_solver_declared_credentials` was shifted down to
track the current file. Nothing else in that file moved, so every number the
2026-12-26 re-measurement recorded still holds at this head: 764 lines, 59534
bytes, the same nine "## Contract N" headings in the same order with Contract 4
absent, **Verdict:** x9 tallying 8 ENFORCED, 0 PARTIAL and 1 GAP (Contract 10),
**Invariant:** x9, **Enforcement site:** x5 plus **Enforcement sites:** x4,
**Mutation-proof test:** x8 plus **Mutation-proof tests:** x1, **Mutation gate:**
x1, and the seven Known gaps items with their tags unchanged (2, 3 and 7 GAP,
1, 4 and 6 CLOSED, 5 untagged). Citations on this page name a symbol, never a
line number, so that renumbering does not reach any claim made here. The
2026-12-26 section is left as written, not rewritten and not deleted.

[MEASURED] The other four paths this page's verified_blobs pin are unchanged at
this head, so their digests are carried over unaltered:
.thoughtmachine/knowledge/project/CONTRACTS.md (still 45 lines, 1707 bytes, tier
1, owner housekeeping, last_verified 2026-12-03, `verified_against: []`,
expires_when never, Register table still headed `| Claim | Body | Status |`
with its one empty seed row), scripts/kb_audit.py, tools/kb_schema.py and
.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md. Only the docs/CONTRACTS.md
digest moved.

[MEASURED] Section 2 quotes a 2026-12-16 audit run reporting "8 candidate(s)
below were not checked". That string is an observation of the tree on that date
and is left as written; the candidate count is a property of the tree and not
of the code, so it has grown since: the tier-2 documents carrying a non-empty
verified_against now number 17 (report_stale's candidate rule itself is
unchanged). The claim that sentence carries - a git-less host cannot measure
staleness and says so - is unaffected.
