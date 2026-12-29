---
tier: 2
title: Operator dashboard - ticket counts
owner: housekeeping
last_verified: 2026-12-29
verified_against:
  - ".gitignore"
  - ".thoughtmachine/working_docs/ticket-chore-ticket-front-matter-backfill.md"
verified_blobs: [.gitignore=db71b996136018685157b663316e08de9b08f80e]
expires_when: 2027-03-31
---

# Operator dashboard — ticket counts

This page is the **method**, not the counts. The KB stores the query, not the answer: a stored
projection is a second source of truth and goes stale the moment the next ticket is filed, so the
frozen numbers that used to stand here were **deliberately removed** on 2026-12-18 — the snapshot
had already drifted from the population it described. Produce the numbers with the command below
and quote the command beside them.

## Where the population lives

`.thoughtmachine/working_docs/ticket-*.md` — the ticket files. This glob **names** the population;
its current size is the `total` the command below prints, and no population count is frozen on this
page. The directory is gitignored wholesale (`!.thoughtmachine/working_docs/` then
`.thoughtmachine/working_docs/*`, `.gitignore:137-138`) and re-included per file; the rule that
tracks the ticket population is `.gitignore:142` — `!.thoughtmachine/working_docs/ticket-*.md`
[MEASURED]. Non-ticket pages (protocols, reports, reproducers) live in the same directory and are
**outside** this count.

## The bucketing rule — an explicit partition

Every file is counted **exactly once**, and the four buckets sum to the total. The classifier reads
the **first** `Status:`-ish line of a file and takes its first status word, case-insensitively.
Tickets write the **bold** form `**Status:**`, so anchor the match on `^\*\*Status:\*\*`:

| bucket | rule |
|---|---|
| closed | status word is CLOSED / SHIPPED / FIXED / RESOLVED / DONE |
| superseded | status word is SUPERSEDED / RETIRED |
| open | every other status word (diagnosed or not) |
| no-status | the file has **no** `**Status:**` line at all — the disposition cannot be scraped, so it is counted here rather than guessed at |

Two traps the anchor exists to close: an **unanchored** match buckets `filed, not fixed` as closed;
and a value may be a bolded phrase (`**CLOSED 2026-10-29** …`, `**RESOLVED by read at 9d5ed869** …`)
— those still classify by their first word. Only an **absent** line is `no-status`.

## Completeness precondition — still open

Status is free **prose**, so every count is a manual pass and the numbers drift between passes. The
parsed-field backfill that ends this is queued and **open**:
`.thoughtmachine/working_docs/ticket-chore-ticket-front-matter-backfill.md`, `**Status:** open`
[MEASURED]. Until `chore/ticket-front-matter-backfill` closes, any count is accurate to the scrape
only — re-derive it, do not quote it.

## The command

[NOT RUN THIS ROUND — the workspace container limit is 6/6, so this pipeline is unexecuted here.
Run it at the commit you intend to quote.]

```sh
git ls-files '.thoughtmachine/working_docs/ticket-*.md' | python3 -c '
import sys, re
b = {"closed": 0, "superseded": 0, "open": 0, "no-status": 0}
for p in (l.strip() for l in sys.stdin if l.strip()):
    m = re.search(r"^\*\*Status:\*\*\s*(\S+)", open(p, encoding="utf-8", errors="ignore").read(), re.M)
    if not m:
        b["no-status"] += 1
        continue
    w = m.group(1).upper().strip("*:.,")
    b["closed" if w in {"CLOSED","SHIPPED","FIXED","RESOLVED","DONE"} else
      "superseded" if w in {"SUPERSEDED","RETIRED"} else "open"] += 1
print(b, "total", sum(b.values()))
'
```

`git ls-files` fixes the population as the **tracked** one, so the count reproduces from a clean
checkout and never depends on uncommitted files. The script reads the whole path list from stdin
and counts in one process, so no batching can split it; it prints all four buckets plus `total`.

## Related

- `project/core.md` — the Core wish list (C1–C9 + §0.1): one of the two other inputs the old
  dashboard drew on, alongside the newest section of `project/status.md`.
- `ticket-hygiene-load-bearing-working-docs-not-in-reinclude.md` — the re-include list this page's
  own `.gitignore` dependency belongs to.
