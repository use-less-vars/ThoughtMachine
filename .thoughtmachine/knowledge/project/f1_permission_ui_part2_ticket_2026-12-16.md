---
tier: 2
title: F1 permission UI part 2 - ci/credential/visual controls in ConfigPanel
owner: infra
last_verified: 2026-12-16
verified_against: [web_ui/frontend/src/components/ConfigPanel.jsx, web_ui/frontend/src/data/permissionVocab.js, web_ui/frontend/src/components/SessionWorkspaceTab.jsx, web_ui/frontend/src/components/__tests__/permissionVocab.test.jsx, thoughtmachine/security/resource_catalog.py]
expires_when: never
---

[MEASURED] Scope: the ConfigPanel Permissions tab renders per-grain controls for only 5 of the 9 session grains (git, filesystem, container, network, mcp, host_bash - container as a boolean toggle, the other five as selects). ci, credential and visual have NO control, so they can be set today only by API or config, never from the UI.

## Part 1 (merged) - the security half is already closed

[MEASURED] Part 1 is merged as commit 549a08fd (PR #714): `CANONICAL_SESSION_PERMISSION_KEYS` (ConfigPanel.jsx:27) now lists all nine grains, `canonicalPermKeySubset` (ConfigPanel.jsx:30-35) forwards `raw[k]` for every listed key, and the PUT body is built from it (ConfigPanel.jsx:~581). A ConfigPanel save therefore no longer resets stored ci/credential/visual grants to banned. Line numbers cited here are the post-part-1 file; on the pre-part-1 base (6ca10860) the same statements sit 5 lines earlier - CANONICAL_SESSION_PERMISSION_KEYS at ConfigPanel.jsx:22 and the five option lookups at :1651, :1667, :1703, :1719, :1735 (both offsets verified in their worktree).

[MEASURED] Why it is safe to defer: part 1 already closed the silent-revocation defect, so the three grains round-trip untouched through a save today; what is missing is only the ability to EDIT them from the UI.

## Why part 2 is not a data-only change

[MEASURED] `SESSION_PERMISSION_OPTION_ORDER` (ConfigPanel.jsx:13-19) is a per-grain lookup array, not a render loop. ConfigPanel renders five hand-written blocks, each in its own div with its own `<label>` and a hand-written `<small>` description: `.git` at :1656, `.filesystem` at :1672, `.network` at :1708, `.mcp` at :1724, `.host_bash` at :1740. Adding ci/credential/visual to the option-order object renders NOTHING today.

[MEASURED] The product copy does not exist: no sentence describing what `credential: use` grants, what `visual: view` grants or what `ci: read` allows exists anywhere in web_ui/frontend (grepped for "value injection", "screenshot", "CI run", "access level", "allow the agent" - only ConfigPanel's six existing grain sentences hit). Writing them is a product/operator semantics decision, not a refactor.

## What already exists and needs no new text

[MEASURED] `src/data/permissionVocab.js` `SESSION_RESOURCE_VOCAB` (:22-31) already lists all three at the correct backend values - ci: banned|read, credential: banned|read|use, visual: banned|ask|view - matching thoughtmachine/security/resource_catalog.py:149-151.

[MEASURED] Value display words are generic, so no per-grain value map is needed: `permissionOptionLabel` (ConfigPanel.jsx:36-39) yields Banned/Read/Use/View/Ask, and `PILL_COLORS` (permissionVocab.js) already carries use:'Use' and view:'View'.

[MEASURED] Grain display names exist but only file-private: `SessionWorkspaceTab.jsx` (:47-53) maps ci:'CI', credential:'Credential', visual:'Visual'; ConfigPanel does not import that map (each block hard-codes its own label text).

## Three drift-guard tests that change by design

[MEASURED] `web_ui/frontend/src/components/__tests__/permissionVocab.test.jsx` pins the current shape: `TAB_RESOURCE_ORDER` at :85 (`['git','filesystem','network','mcp','host_bash']`), "renders exactly 5 permission selects" at :217, the canonical-vocab coverage check at :224-239 and the per-index option-order expectations at :241-251. They are index-pinned, so any three new selects break all three and must be updated deliberately as part of the work.

## Owning files

[PLAN] `web_ui/frontend/src/components/ConfigPanel.jsx` owns the three new labelled select blocks, their operator-approved copy, and the three `SESSION_PERMISSION_OPTION_ORDER` entries (permissive-first, matching the backend value order).

[PLAN] `web_ui/frontend/src/data/permissionVocab.js` owns the vocabulary; the follow-up must decide whether the grain display labels move there out of their file-private home in SessionWorkspaceTab.jsx.

[PLAN] `web_ui/frontend/src/components/__tests__/permissionVocab.test.jsx` owns the pinned expectations: extend `TAB_RESOURCE_ORDER` and add the per-index assertions for the three new selects.

## Work to do

[PLAN] Add the ci, credential and visual selects with operator-approved description copy, wired through the existing `handlePermissionChange` / `putSessionPermissions` path (the keys already round-trip, so no payload change is needed).

[PLAN] Update the three pinned tests in permissionVocab.test.jsx and add a ConfigPanel test that editing one of the three grains PUTs the new value while the other two stay at their stored values.

[PLAN] Done when a ci/credential/visual grant can be edited and saved from the Permissions tab, the drift guard pins nine grains, and the grain labels have one home.
