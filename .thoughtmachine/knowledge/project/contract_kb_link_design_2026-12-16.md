---
tier: 2
title: Contract ledger to artefact edges (staleness for contract claims)
owner: infra
last_verified: 2026-12-16
verified_against: [.thoughtmachine/knowledge/project/CONTRACTS.md, docs/CONTRACTS.md, scripts/kb_audit.py, tools/kb_schema.py, .thoughtmachine/knowledge/project/KB_SCHEMA_V2.md]
expires_when: never
---

# Contract ledger to artefact edges

## 1. The ledger today carries claims and no edges

[MEASURED] .thoughtmachine/knowledge/project/CONTRACTS.md is 44 lines, 1667
bytes: tier 1 (:2), owner housekeeping (:3), last_verified 2026-12-03 (:5),
`verified_against: []` (:6), expires_when never (:7); its register is a table
headed `| Claim | Body | Status |` (:25) holding only the empty seed row.

[MEASURED] Its rules at :31-43: a claim enters as a one-line pointer, never the
body (:31-34); status is OPEN | GAP | PINNED (:36-39); a falsified claim becomes
GAP, not deleted (:41); on disagreement docs/CONTRACTS.md wins (:43). None of
that is about artefact identity, so no row names the file it is about.

[MEASURED] The bodies live in docs/CONTRACTS.md - 565 lines, 43108 bytes - as
seven sections: "## Contract 1" (:29), 2 (:69), 3 (:161), 5 (:226), 6 (:283), 7
(:311), 8 (:347) - the numbering skips Contract 4 - then "## Known gaps" (:394),
"## How this document stays honest" (:446), "## What CI actually runs ..."
(:455).

[MEASURED] Field labels at line starts: **Invariant:** x7, **Enforcement site:**
x3 plus **Enforcement sites:** x4, **Mutation-proof test:** x6 plus
**Mutation-proof tests:** x1, **Verdict:** x7, **Mutation gate:** x1. The
vocabulary is at :23 (ENFORCED, PARTIAL, GAP) and all seven **Verdict:** lines
(63, 154, 215, 256, 307, 340, 386) open with ENFORCED, so the tally is 7
ENFORCED / 0 PARTIAL / 0 GAP, while word counts are ENFORCED 11, PARTIAL 1, GAP
5 because Known gaps tags items 2, 3 and 7 GAP, items 1, 4 and 6 CLOSED, item 5
untagged. Two are narrower than the tally: Contract 5 (:307) is ENFORCED BY
MANUAL MUTATION - NOT BY A GATE, and Contract 2 (:154) is scoped to
get_effective_permissions and check_required_categories, its other two deciders
being Known gap 2.

## 2. What the audit already measures

[MEASURED] Staleness is per document, not per claim: scripts/kb_audit.py
report_stale (:434) takes candidates = documents with tier "2" and non-empty
verified_against (:443), and per watched path _one_path_verdict (:265) clones
doc.meta, swaps verified_against=[rel] and calls
kb_schema.staleness(probe, repo, runner=_git_runner) (:270).

[MEASURED] That verdict comes from tools/kb_schema.py staleness (:668):
expires_when wins if set; else last_verified and verified_against are required,
or ("unknown", "no last_verified/verified_against") (:690-693); else it runs
`git log --since=<date> --name-only --pretty=format:` (:707-713); OSError or a
non-zero rc gives ("unknown", "git unavailable") (:716-721); the changed set is
intersected with the watched list (:724-727), yielding ("stale", "N tracked
file(s) changed since <date>: ...") (:728-734) or ("fresh", "") (:735).

[MEASURED] Two granularity facts follow: the watched set is matched against
whole changed-path lines, so a `path::Symbol` spelling never matches (:724-727);
and --since takes a date, not a timestamp (:707-713). The KB ledger is excluded
twice over - tier 1 (:2), empty verified_against (:6) - which is why a contract
claim cannot go STALE today: the machinery exists and nothing is wired to it.

[MEASURED] Links are checked for reachability only: report_orphans (:490) builds
kb_schema.link_graph(kb, roots=DEFAULT_ROOTS) (:501) with DEFAULT_ROOTS =
("project/ORIENTATION", "project/LOG") (:422) and reports graph["unreachable"]
(:503). scripts/kb_audit.py never calls kb_schema.classify_dangling (:574) -
zero occurrences - so there is no dangling-link section; classify_dangling runs
only from tools/knowledge_base.py:2222 (and tests/test_kb_schema.py:400,429),
where class "external" - a real file outside the KB root - is not a defect.

[MEASURED] Front-matter validation is shape-only: kb_schema.validate (:253,
cited as L231-282 by KB_SCHEMA_V2.md:16) checks tier 0-3, a date last_verified,
a list verified_against and an expires_when of date-or-never; `{}` validates, so
a path in verified_against is never required to exist at load time.

[MEASURED] The answer to a git-less host is the model to copy: git_usable (:206)
returns (False, "git not found on PATH") when shutil.which("git") is None
(:208-209), and report_stale then returns "unknown" with the candidates as
unverified (:450-457). In this worktree it prints "count: NOT EVALUATED - git
not found on PATH; staleness is UNMEASURED (8 candidate(s) below were not
checked)".

## 3. Design: give each claim an artefact edge

[PLAN] Add a fourth column `Artefacts` to the existing register row
(CONTRACTS.md:25) holding repo-relative paths only - `scripts/kb_audit.py`,
`tools/kb_schema.py`: no symbols, no anchors, no globs, because the matcher
compares whole changed-path lines (kb_schema.py:724-727). It carries paths, not
the invariant body, so the file stays the one-line-pointer ledger (:31) and the
prose body stays in docs/CONTRACTS.md (:43). The paths belong in the ledger, not
in that file's front matter: docs/ is outside the KB root, discover (:355) works
inside the root, and report_stale sees only discovered documents.

[PLAN] Then set the ledger's verified_against (:6) to exactly the union of those
paths. That one edit gives the ledger an edge with no new code: tier 2 plus a
non-empty verified_against makes it a report_stale candidate (kb_audit.py:443),
and a commit touching a claimed artefact flips it to "stale" naming the file
(kb_schema.py:728-734).

[PLAN] The finest resolution available is the whole ledger, not one row:
verified_against is a flat list on a document (validate, :253), so the schema
cannot say "claim 3 watches these two files". The stale message names the
changed artefact (:728-734), enough to find the rows listing it, but that
mapping is manual; per-claim staleness would need a per-claim document or a new
structured field, neither proposed here.

## 4. What STALE can honestly mean without git

[MEASURED] This page was written on a host with no git binary, so
kb_schema.staleness can only reach ("unknown", "git unavailable") (:716-721) and
report_stale lists the candidates as unverified (:450-457): stale and fresh are
both unmeasurable here. An mtime fallback is unavailable too - in a fresh
worktree the mtimes are the checkout second (docs/CONTRACTS.md 1797436236,
tools/base.py 1797436237) - so an mtime comparison would call every linked
artefact changed and every claim stale.

[PLAN] A non-git host must either say UNMEASURED, as the audit does today, or
compare a digest recorded beside the edge against the bytes on disk. The digest
route needs a new field and a writer, so it is a separate change and does not
belong in the Artefacts column.

[PLAN] No fallback may turn "unknown" into "fresh": KB_SCHEMA_V2.md:53 fixes the
rule that a class moves up only by adding an artefact, never by editing the tag,
and an unmeasured claim reported fresh is that error in another costume.

## 5. Enforcement status, and what this page does not claim

[MEASURED] By KB_SCHEMA_V2.md:130 the tag [MEASURED] means a code path refuses
or reports the thing today and [PLAN] means nothing stops it; every proposal
above is [PLAN] and the [MEASURED] lines describe what exists now.

[PLAN] First enforceable step: a test that each path in the Artefacts column
resolves to a real file and appears in the ledger's verified_against - a
link-class check of the kind classify_dangling (:574) already computes and the
audit does not yet call. A second step would add a claim-level section to
scripts/kb_audit.py grouping report_stale's per-path verdicts under the rows
listing them; until then the ledger is honest but unread, and the reader maps
"N tracked file(s) changed since <date>" to a row by hand.

[PLAN] Not claimed here: that any contract is stale or fresh today (unmeasured,
no git); that the Artefacts column exists (it does not); that docs/CONTRACTS.md
carries machine-readable artefact paths (it names code sites in prose only); or
that KB_SCHEMA_V2's evidence classes bind docs/CONTRACTS.md, outside the KB
root.

[MEASURED] Line numbers above were read on branch docs/contract-kb-link-design
at dev 6ca10860; they are branch-local, not an interface. This page carries no
contract id: once CONTRACTS.md:25 gains its Artefacts column, one row can point
here.
