---
tier: 1
title: DISPATCH/
owner: housekeeping
created: 2026-12-03
last_verified: 2026-12-03
verified_against: []
expires_when: never
---

# DISPATCH/

One folder per dispatch, named `NNN-short-slug/` (e.g. `037-kb-paradigm/`). A
folder holds that dispatch's own material: the task spec it was given, its
findings, and its result.

- Dispatch material is **tier 2** by default, with `verified_against` filled in:
  a dispatch doc that claims something about the code says what it was checked
  against, and when.
- A dispatch folder that is closed and no longer useful moves to
  [TRASH/](../TRASH/).
- The KB root is **not** the place for a dispatch's scratch work. A file that
  exists only because one dispatch was thinking out loud belongs in that
  dispatch's folder, not beside [RULES.md](../RULES.md).
- A finding that outlives its dispatch is promoted to the tier-1 file that owns
  that subject; the folder keeps only the pointer.
