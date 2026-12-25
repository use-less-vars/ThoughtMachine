---
tier: 2
title: Contract ledger to artefact edges (staleness for contract claims)
owner: infra
last_verified: 2026-12-25
verified_against: [.thoughtmachine/knowledge/project/CONTRACTS.md, docs/CONTRACTS.md, scripts/kb_audit.py, tools/kb_schema.py, .thoughtmachine/knowledge/project/KB_SCHEMA_V2.md]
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
doc.meta, swaps verified_against=[rel] and calls
kb_schema.staleness(probe, repo, runner=_git_runner).

[MEASURED] That verdict comes from tools/kb_schema.py::staleness:
expires_when wins if set; else last_verified and verified_against are required,
or ("unknown", "no last_verified/verified_against"); else it runs
`git log --since=<date> --name-only --pretty=format:` (run from staleness); OSError or a
non-zero rc gives ("unknown", "git unavailable") (staleness's git-unavailable branch); the changed set is
intersected with the watched list, yielding ("stale", "N tracked
file(s) changed since <date>: ...") or ("fresh", "").

[MEASURED] Two granularity facts follow: the watched set is matched against
whole changed-path lines, so a `path::Symbol` spelling never matches (staleness);
and --since takes a date, not a timestamp (staleness). The KB ledger is excluded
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
a list verified_against and an expires_when of date-or-never; `{}` validates, so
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
"N tracked file(s) changed since <date>" to a row by hand.

[PLAN] Not claimed here: that any contract is stale or fresh today (unmeasured,
no git); that the Artefacts column exists (it does not); that docs/CONTRACTS.md
carries machine-readable artefact paths (it names code sites in prose only); or
that KB_SCHEMA_V2's evidence classes bind docs/CONTRACTS.md, outside the KB
root.

[MEASURED] Citations on this page name a symbol (module.py::symbol) or a
section title, never a line number (convention 2026-12-25). They are
branch-local, not an interface. This page carries no contract id: once the
CONTRACTS.md Register gains its Artefacts column, one row can point here.
