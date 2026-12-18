---
tier: 1
title: ORIENTATION - the map
owner: housekeeping
created: 2026-12-03
last_verified: 2026-12-03
verified_against: []
expires_when: never
---

# ORIENTATION - the map

This is the single entry point to the knowledge base. If a file is not reachable
from here it is invisible: a document nobody can find is the same as a document
that does not exist, and nothing below is guaranteed to be discovered by a fresh
agent by any other route. The five canonical files are this one, RULES, LORE,
LOG and CONTRACTS, all in this directory.

## 1. Read in this order

1. **ORIENTATION.md** - this file, so you know what else is here.
2. **RULES.md** - read-on-entry rules and the pointer to the stop conditions.
3. **LORE.md** - why the machinery is weird, before you call something a bug.
4. **LOG.md**, newest entries only - a six-line summary is enough to know what
   changed recently and which dispatch last touched the area you are in.
5. **CONTRACTS.md** before touching anything that looks like an invariant - it
   tells you where the real claim bodies and evidence bands live.
6. **Then** the specific task file, not before. Reading the whole pile first is
   how a 100k-token context gets spent on files that do not matter today.

If you only have budget for one file, read RULES.md. If something looks wrong
and you are about to call it a bug, read LORE.md first.

## 2. The five canonical files

| File | Tier | What it is for |
| --- | --- | --- |
| [RULES.md](RULES.md) | 1 | Read-on-entry rules and stop conditions |
| [LORE.md](LORE.md) | 1 | Why the machinery is weird - read before calling something a bug |
| [LOG.md](LOG.md) | 0 | Append-only T0 log, newest at the bottom, never edited |
| [CONTRACTS.md](CONTRACTS.md) | 1 | Thin ledger of invariants; the body is docs/CONTRACTS.md |
| ORIENTATION.md | 1 | This file - the map |

Tier 0 is history: append, never edit. Tier 1 is current truth, edited in place.
Tier 2 is task-scoped (a dispatch) and carries its own `verified_against`.

## 3. Where a given kind of knowledge lives

| Content class | Home |
| --- | --- |
| Entry point | [ORIENTATION.md](ORIENTATION.md) |
| Read-on-entry rules and stop conditions | [RULES.md](RULES.md) and [MANDATORY_STOP.md](MANDATORY_STOP.md) |
| Surprises / deliberate weirdness | [LORE.md](LORE.md) |
| Dated history | [LOG.md](LOG.md) |
| Invariant -> code site -> test | [docs/CONTRACTS.md](../../../docs/CONTRACTS.md) |
| Guarantees and evidence bands | [docs/GUARANTEES.md](../../../docs/GUARANTEES.md) |
| Current priorities and tickets | [PRIORITIES.md](PRIORITIES.md) |
| Generation handoff and file manifest | [HANDOFF.md](HANDOFF.md) |
| Per-generation ops status | [status.md](status.md) |
| Onboarding reading list - general | [MAIN_ONBOARDING.md](MAIN_ONBOARDING.md) |
| Onboarding reading list - infra | [INFRA_ONBOARDING.md](INFRA_ONBOARDING.md) |
| Content-class routing table | [KB_MAP.md](KB_MAP.md) |
| Tool categories and the permission system | [tool_categories.md](../tool_categories.md) |
| Dispatch folders | [DISPATCH/](DISPATCH/README.md) |
| Retired docs | [TRASH/](TRASH/) |
| Never committed | [PRIVATE/](PRIVATE/README.md) |

## 4. The inherited pile

Everything below predates the tiers. It is T2-ish in practice, it was **not**
migrated (see section 9 of
[docs/DESIGN_KNOWLEDGE_BASE.md](../../../docs/DESIGN_KNOWLEDGE_BASE.md)), and it
is linked here only so that it stays reachable from the one entry point. These
links are deliberately bare: presence, not endorsement.

The live KB directory carries many more inherited `.md` files than a fresh
worktree does, since only tracked files are checked out. Only the files present
in this worktree are linked here, so that every link above resolves.

- [architecture_audit_2026-09.md](architecture_audit_2026-09.md) - Architecture audit, September 2026
- [architecture_invariants.md](architecture_invariants.md) - Rules that must not be re-derived
- [archive/status-archive-gen48-55.md](archive/status-archive-gen48-55.md) - Status archive, generations 48-55
- [archive_arch_a.md](archive_arch_a.md) - Architecture logs A, pre-July 2026
- [archive_arch_b.md](archive_arch_b.md) - Architecture and guides B, July 2026
- [CI_PROCESS.md](CI_PROCESS.md) - What CI actually runs
- [design_container_lifecycle_and_reclamation.md](design_container_lifecycle_and_reclamation.md) - Container lifecycle and reclamation
- [development_guides.md](development_guides.md) - Development guides
- [hall_of_fame.md](hall_of_fame.md) - The Hall of Fame
- [ideas_and_brainstorming.md](ideas_and_brainstorming.md) - Ideas and brainstorming
- [lessons_learned.md](../personal/lessons_learned.md) - What cost us time
- [machine_history_and_vision.md](machine_history_and_vision.md) - How the boundary was found
- [MACHINERY_NOTES.md](MACHINERY_NOTES.md) - Measured faults in the substrate
- [operator-dashboard.md](operator-dashboard.md) - Operator dashboard
- [operator_observations.md](operator_observations.md) - Operator observations
- [ORCHESTRATOR_GUIDE.md](ORCHESTRATOR_GUIDE.md) - Run workers, distrust briefs
- [roadmap.md](roadmap.md) - Roadmap
- [security_architecture.md](security_architecture.md) - Security architecture, lay of the land
- [self_description_reconciliation.md](self_description_reconciliation.md) - Self-description reconciliation
- [v3_roadmap.md](v3_roadmap.md) - V3 roadmap
- [vision_ledger.md](vision_ledger.md) - The Vision Ledger, V1-V5
- [working_agreements.md](working_agreements.md) - How the project is run now

## 5. Outside the knowledge base

These are repository docs, not KB files. From this directory the worktree root
is **three** levels up (`.thoughtmachine/knowledge/project/` is three
directories deep), so every link below uses `../../../`.

- [docs/CONTRACTS.md](../../../docs/CONTRACTS.md) - the body of every invariant
- [docs/GUARANTEES.md](../../../docs/GUARANTEES.md) - evidence bands
- [docs/ONBOARDING.md](../../../docs/ONBOARDING.md) - repo onboarding
- [docs/DESIGN_KNOWLEDGE_BASE.md](../../../docs/DESIGN_KNOWLEDGE_BASE.md) - this paradigm, and what was not executed

## 6. Adding knowledge

- Edit the tier-1 file in place. Do not append a second paragraph that
  contradicts the first; the reader cannot tell which one won.
- Append one line to [LOG.md](LOG.md) when you edit a tier-1 file. No line, no
  edit - the log is how a later reader dates the change.
- A task-scoped doc gets **tier 2** and lists what it was checked against in
  `verified_against`. Anything else is a tier-1 claim wearing a disguise.
- Anything past its `expires_when` is re-verified or deleted. There is no third
  option and no "leave it, someone may need it".
- A retired doc moves to [TRASH/](TRASH/), and the inbound link is
  rewritten to say so before the move lands - never after.
- Nothing secret goes anywhere except [PRIVATE/](PRIVATE/README.md).
