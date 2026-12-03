---
tier: 1
owner: housekeeping
created: 2026-12-03
last_verified: 2026-12-03
verified_against: []
expires_when: never
---

# TRASH/

This directory is **empty on purpose**. It is where retired docs go so that
inbound links do not 404. Nothing in here is current truth, and nothing here is
cited as if it were: the move happened because the document stopped being right.

- Nothing is ever moved here without **rewriting the inbound link first**. The
  link and the move land in the same change, and the link says it is retired.

The migration of the legacy logs into this directory was **deliberately not
executed**. Section 9 of
[docs/DESIGN_KNOWLEDGE_BASE.md](../../../../docs/DESIGN_KNOWLEDGE_BASE.md) records
the three measured reasons: those files are gitignored, so moving them would
move the only copy; `_archive/` already exists and would become a second
archive; and the operator was away.
