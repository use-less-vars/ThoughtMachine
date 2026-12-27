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
| Untiered legacy documents | [KB_LEGACY_INDEX.md](KB_LEGACY_INDEX.md) |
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
- [brief_design_2026-12-17.md](brief_design_2026-12-17.md) - Brief design (the context a spawned worker is handed)
- [bugs_and_fixes.md](../personal/bugs_and_fixes.md) - Bugs and fixes log (append-only ledger)
- [bugs_and_fixes_archive_2026-12-13.md](../personal/bugs_and_fixes_archive_2026-12-13.md) - Bugs and Fixes (archive, 2026-12-13)
- [CI_PROCESS.md](CI_PROCESS.md) - What CI actually runs
- [contract_kb_link_design_2026-12-16.md](contract_kb_link_design_2026-12-16.md) - Contract ledger to artefact edges (staleness for contract claims)
- [design_container_lifecycle_and_reclamation.md](design_container_lifecycle_and_reclamation.md) - Container lifecycle and reclamation
- [design_permission_bins_shape.md](design_permission_bins_shape.md) - Design Pass 2b - Permission Bins (vocabulary x bin): shape
- [design_permission_facts_ownership.md](design_permission_facts_ownership.md) - design/permission-facts-ownership - Decision Document (Pass 2c)
- [design_permission_model_intent_vs_domain.md](design_permission_model_intent_vs_domain.md) - design/permission-model: intent vs domain
- [development_guides.md](development_guides.md) - Development guides
- [envelope_truth_tickets_2026-12-16.md](envelope_truth_tickets_2026-12-16.md) - Envelope-truth tickets - worker status, claims and waits
- [execution_tooling_limitations.md](execution_tooling_limitations.md) - Execution tooling limitations ledger
- [f1_permission_ui_part2_ticket_2026-12-16.md](f1_permission_ui_part2_ticket_2026-12-16.md) - F1 permission UI part 2 - ci/credential/visual controls in ConfigPanel
- [hall_of_fame.md](hall_of_fame.md) - The Hall of Fame
- [handoffs.md](../personal/handoffs.md) - Handoffs - dated operator handoff snapshots, newest last
- [kb_field_evaluation.md](kb_field_evaluation.md) - Field evaluation ledger - KB v0.1
- [lessons_learned.md](../personal/lessons_learned.md) - What cost us time
- [long_running_tool_signals_design_2026-12-16.md](long_running_tool_signals_design_2026-12-16.md) - Long-running tool signals - pause, stop and completion notification
- [mac_hardening_campaign.md](mac_hardening_campaign.md) - Mac hardening campaign
- [machine_history_and_vision.md](machine_history_and_vision.md) - How the boundary was found
- [MACHINERY_NOTES.md](MACHINERY_NOTES.md) - Measured faults in the substrate
- [o3_mcp_chokepoint_design_2026-12-16.md](o3_mcp_chokepoint_design_2026-12-16.md) - O3 - MCP tool-call-time spawn, and the host_run_async spec
- [operator-dashboard.md](operator-dashboard.md) - Operator dashboard
- [operator_observations.md](operator_observations.md) - Operator observations
- [ORCHESTRATOR_GUIDE.md](ORCHESTRATOR_GUIDE.md) - Run workers, distrust briefs
- [product_decisions.md](product_decisions.md) - Product decisions (running list)
- [ratchet_hardening_plan_2026-12-15.md](ratchet_hardening_plan_2026-12-15.md) - Ratchet hardening - journal class exemption and baseline duplicate keys
- [resource_arc_contract.md](resource_arc_contract.md) - The Resource arc - definition, gate, port, audit, job, receipt, residual
- [resource_model_design_2026-12-17.md](resource_model_design_2026-12-17.md) - Design pass - the Resource model (add a resource to the machine safely and gated)
- [roadmap.md](roadmap.md) - Roadmap
- [scope_and_import_model.md](scope_and_import_model.md) - The scope and import model - referenced vs copied, presets, and the list-only slice
- [security_architecture.md](security_architecture.md) - Security architecture, lay of the land
- [self_description_reconciliation.md](../_archive/project/self_description_reconciliation.md) - Self-description reconciliation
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
