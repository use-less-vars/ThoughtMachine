---
tier: 0
title: Agent lane notes - measured findings that did not fit in lessons_learned.md
owner: housekeeping
last_verified: 2026-12-17
verified_against: []
expires_when: never
---

# Agent lane notes

Measured findings from the agent lanes that could not go into
personal/lessons_learned.md: that file sits at its frozen byte ceiling
(88167 B, tests/test_kb_size_ratchet.py), so new notes belong in a new,
unbaselined file. Keep this file small and additive.

## Worker sub-agent budget

[MEASURED] A worker turn is bounded by TWO independent limits: a wall-clock cut
(~120-150 s) and a per-turn token budget (envelope telemetry
restriction_reason='token' observed at 36k, 61k and 87k context tokens). A worker
that greps broadly can exhaust the token budget before it reaches its test run.
[INFERRED] Cheapest reliable delegation: hand the worker an exact line-level brief
(before/after code plus the exact test command) and forbid exploration; when the
file is large, split edit and verification into two spawns, because a fresh spawn
resets the context.

## UI surface map (measured)

[MEASURED] ContainerListPanel (web_ui/frontend/src/components/workspace/ContainerListPanel.jsx)
has no danger button variant - every action carries the single class
container-action, so Remove renders identically to Start - no table header row, and
an inlined confirm dialog (container-confirm-overlay / container-confirm-dialog /
container-confirm-message / container-confirm-actions with btn btn-cancel and btn
btn-run) rather than a shared component.
[MEASURED] The container list is mounted on TWO layers - session
(web_ui/frontend/src/components/SessionWorkspaceTab.jsx:122-123) and workspace
(web_ui/frontend/src/components/workspace/WorkspaceDetailPage.jsx:355-356) - and a
third bespoke container list lives in SessionSidebar.jsx:355. Containers are
workspace-scoped server-side and outlive sessions.
[MEASURED] The two vault numbers shown side by side (WorkspaceSelector.jsx:230-231)
are two different populations, not a mismatch: /api/vault/status ->
VaultDriftChecker.check -> issues; /api/vault/repair/status ->
thoughtmachine.vault_repair.run_inspection -> findings.
[MEASURED] Invented-session-name rule: a session with no user-given name is named by
its real id - first 8 characters, full id in the title attribute - never by
'Untitled', 'Untitled Session' or 'Session'. The single helper is
web_ui/frontend/src/sessionLabel.js shortSessionId(id); applied in TabBar,
SessionTab, App.layerNavSessionLabel, GlobalSessions,
workspace/modals/NewSessionModal (list row and delete prompt) and LayerNav.
[MEASURED] Session-to-workspace resolution is evidence-only: a session's owning
workspace is the tab-strip bucket that actually holds a tab for it, tie-broken by
the server-learned session->workspace mapping (App.jsx resolveSessionOwnerWs). The
'current workspace' and 'last-known workspace' refs are NOT owner evidence - they
name the workspace the UI happens to be looking at.
[MEASURED] KB writes land in the KB root that follows the process cwd
(tools/knowledge_base.py:294-315 _kb_workspace_kb_root), which is why an append from
a lane session lands in the primary checkout.
