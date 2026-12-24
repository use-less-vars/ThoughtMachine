---
tier: 0
title: LOG - append-only
owner: housekeeping
created: 2026-12-03
last_verified: 2026-12-03
verified_against: []
expires_when: never
---

# LOG - append-only

Tier 0. Never edit a past line. Never delete a line. Newest at the bottom.

One line per event, in this format:

```
- YYYY-MM-DD - dispatch/generation - what changed - why
```

The `why` is not optional. A log of `what` without `why` is a changelog, and a
changelog cannot tell you whether the change still applies. A correction to an
earlier line is a **new line** that says what was corrected and against what it
was measured.

- A dispatch that changed what we believe is an event even if it changed no
  code.
- Entries are terse on purpose: the linked file carries the detail, this log
  carries the date and the reason.

## 2026-12

- 2026-12-02 - infra 68 - engineer's grand-unifying map accepted into PRIORITIES.md C133-C140 and v3_roadmap.md - direction was previously spread over three files
- 2026-12-03 - housekeeping 037 - four-tier KB paradigm specified in docs/DESIGN_KNOWLEDGE_BASE.md - the KB had ~100k tokens of append-only logs and nothing said which file was current truth
- 2026-12-03 - housekeeping 037 - skeleton created (ORIENTATION, RULES, LORE, LOG, CONTRACTS, DISPATCH/, TRASH/, PRIVATE/) and scripts/kb_audit.py added - nothing expired or checked for orphans before this
- 2026-12-14 - Gen 71/72 handoff - [ARCHITECTURE_HANDOFF_GEN71.md](ARCHITECTURE_HANDOFF_GEN71.md) added: measured claims only, §0 corrects the Gen 70 draft's four failed claims and §3 is the interrupt bug - supersedes the draft, read it before trusting the machine model
- 2026-12-24 - housekeeping - 20 tracked orphan docs linked from ORIENTATION section 4 for reachability; project/ideas_and_brainstorming.md retired (deleted) - the section index listed only what it already linked, so 20 tracked docs had no inbound link
