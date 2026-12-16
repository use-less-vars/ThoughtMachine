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

## Proposed copy (draft, awaiting operator ruling)

[MEASURED] All three grains ARE consulted by security_gate.check_required_categories (security/security_gate.py:1730) — the same mechanism the five working grains use (git:write, network:outbound, host_bash:allow, container:true, filesystem:write).

[MEASURED] ci is fully enforced: tools/ci_read_tool.py:176-183 declares get_required_categories -> ["ci:read"]; its docstring states a session grant of `ci: read` allows the call and the default `ci: banned` denies it. Only two legal values exist (resource_catalog.py:149-151), so both are meaningful.

[MEASURED] visual is fully enforced: tools/visual_tool.py:298-302 declares required_categories = ["visual:view", "container:true", "filesystem:write"]. `view` is the required level; `ask` is handled by the generic ask path (security/gate_helpers.py:30,85 _ASK_SILENT_MAX_RANK) and `view` (rank 2.5) sits above `ask` (2.0) so `ask` is not silently satisfied. A render also needs filesystem write and container access, so "view" alone grants nothing.

[MEASURED] credential is only PARTIALLY enforced: only `credential:use` is consulted, and only for {{credential:<name>}} placeholder resolution (agent/core/tool_executor.py:1024 check_required_categories(['credential:use'], ...), fail-closed when the gate is unavailable at :1038-1045). `credential:read` is consulted NOWHERE — no tool declares a credential category and there is no read-level credential surface, so banned-vs-read is a distinction nothing checks today.

[MEASURED] All three also ride the plumbing only: security_gate.py:229-231 (workspace-ceiling map) and :835-837 (effective snapshot); catalog values at security/resource_catalog.py:149-151.

[MEASURED] House tone, quoted from ConfigPanel.jsx: Git (.git block, :1655) "Access level for Git operations. "Ask" prompts for approval on each write operation (commit, push, pull, etc.); "Write on feature branches" restricts writes to feature branches." Network (:1707) "Allow the agent to make network requests."

[PLAN] Proposed CI control — label `CI`; options `read`, `banned`; description: Allow the agent to read CI run results. "Read" permits listing workflow runs; "Banned" refuses every CI lookup. Gloss: read = read-only CI run lookup via CiReadTool (enforced, ci:read); banned = every CI call denied (the default).

[PLAN] Proposed Credential control — label `Credential`; options `use`, `banned`; description: Allow the agent to use vault credentials. "Use" permits resolving {{credential:...}} placeholders in tool arguments; "Banned" refuses credential injection. Gloss: use = placeholder resolution gated by credential:use; banned = injection denied. `read` is deliberately WITHHELD from the UI: it has no consumer, so banned-vs-read is a distinction nothing checks — offering the control would promise a grant that does not exist. If it is ever exposed, it must carry an explicit "(not yet enforced)" hedge.

[PLAN] Proposed Visual control — label `Visual`; options `view`, `ask`, `banned`; description: Allow the agent to render an image of a workspace file. "View" permits the render (it also needs filesystem write and container access); "Ask" prompts before each render. Gloss: view = render allowed (enforced, visual:view + container + filesystem write); ask = prompt per render; banned = render refused.

[PLAN] Recommendation: expose CI and Visual as controls today — both are genuinely gated. Ship Credential restricted to banned|use until something consults credential:read.

[PLAN] The control labels already exist, file-private, in SessionWorkspaceTab.jsx:48-50 (CI / Credential / Visual) and should move to one shared home (src/data/permissionVocab.js) when the controls land.

