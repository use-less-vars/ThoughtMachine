# ticket: ui/workspace-detail-no-scroll

**Filed:** 2026-12-11 (operator screenshot, live build)
**Status:** FIXED — CSS-only, branch `fix/workspace-panel-scroll`
**Severity:** High — content is unreachable, not merely ugly.

## Symptom

Workspaces → *Workspace* → **Permissions & Resources** tab: the Domain
Allowlist card and the top Resource-permission cards (Git, Filesystem,
Container, Network) render, then the page stops mid-card. No scrollbar appears
anywhere — not on the page, not on the panel — so every lower card (MCP,
Host bash, TTY, JTAG) and the *Apply Permissions* row cannot be reached at all.
Same shape on the other long tabs (Containers, Records, Workers, Tools).

Same class of defect as the earlier `ui/landing-card-overflow` ticket, on the
Layer-2 workspace route instead of the selector.

## Root cause

The shell is correct end to end — `styles.css` gives
`#root{height:100%}` → `.app-container{display:flex;flex-direction:column;height:100%}`
→ `.app-main{display:flex;flex:1;overflow:hidden}` →
`.app-center{flex:1;display:flex;flex-direction:column;overflow:hidden}`.

The break is one level lower. `WorkspaceDetailPage.jsx` renders `.wdp-panel` as
a flex item of that `overflow: hidden` column, but `WorkspaceDetailPage.css`
declared only `overflow: hidden` on it — no `flex`, no `min-height`. So:

- `.wdp-panel` kept `flex: 0 1 auto`, and a column flex item's automatic
  minimum size is its **content** height, so it never shrank;
- its own `overflow: hidden` then clipped the cards past the viewport;
- `.wdp-body` declared `padding` and nothing else, so it was not a scroller.

Net: no element between `#root` and the leaf was a scroll container. Nothing
overflowed — the content was *clipped*, which is why no scrollbar appeared
anywhere and why the failure is silent.

## Fix (CSS only, one file)

`web_ui/frontend/src/components/workspace/WorkspaceDetailPage.css`:

- `.wdp-panel` → `display:flex; flex-direction:column; flex:1; min-height:0`
  (page root that may shrink inside `.app-center`).
- `.wdp-body` → `flex:1; min-height:0; overflow-y:auto; overscroll-behavior:contain`
  (the one scroller; header + tab strip stay visible while the body scrolls).
- `.wdp-header`, `.wdp-tabs` → `flex-shrink:0`. With `.wdp-body` at
  `flex-basis:0` the chrome auto bases are the only shrinkable ones, so a short
  viewport would otherwise compress the header/tab strip instead of scrolling.
  `.wdp-tabs` keeps `flex-wrap:wrap`: the strip may grow, never shrink.
- No `height:100%` anywhere: `.wdp-panel` shares the column with `LayerNav` and
  the session tab strip, so a percentage height would overshoot by the chrome
  height and push the bottom back past the clipped ancestor.

No JSX touched; the session route renders its own `.app-main`/`.app-center`
pair and none of these selectors are reachable from it.

## Why there is no test

Vitest here runs with `css: false` and jsdom does no layout, so a test could only
assert that a class/attribute exists — it would pass today and keep passing if
`overflow-y` were deleted, which is worse than no test. Verification is
browser-only:

1. Workspace route → Permissions & Resources → scroll to the bottom; the MCP /
   Host bash / TTY / JTAG cards and *Apply Permissions* must be reachable.
2. The header and tab strip stay put while the body scrolls.
3. Shrink the window to ~500px tall: the tabs must not squash.
4. Selector route (`#/workspaces`) and the session route are unchanged.

## Provenance — this bug was filed as a phantom, and was not

`.thoughtmachine/working_docs/ticket-ui-workspace-panel-no-scrollbar.md`
(2026-11-01) records the id as **SUPERSEDED — phantom ticket**, reasoning that
*"the id exists only in prose"* and that the only scroller in the panel subtree
was `ConfigPanel`'s inline `overflowY:'auto'`. That reasoning was sound for the
component it examined — the retired `WorkspacePanel` — but the claim was then
retargeted to `WorkspaceDetailPage`, which does NOT have a scroller, and where
the exact `min-height:0`/`overflow:hidden` clipping this ticket describes is
present. The disposition closed the id, not the defect.

An identical fix already exists, unmerged, on the stale branch
`w2/ui-workspace-panel-no-scrollbar` (commit `69c60aa8`, 2026-10-31, "fix(ui):
give the workspace detail page a scroll container") together with its own ticket
`ticket-ui-workspace-detail-no-scroll.md` — which is absent from `dev`. That
branch is ~5 weeks behind and touches 900+ paths, so it was never mergeable;
this ticket re-lands the CSS hunk alone on a fresh branch off `dev`.

## Residual (NOT fixed here)

The scrollbar is 6px wide over a transparent track with a `--border`-coloured
thumb (`styles.css` `::-webkit-scrollbar*`), i.e. subtle at rest on the dark
theme. Cosmetic, and it is the affordance the operator had to look for to even
report this. Worth a separate look at a slightly wider/brighter thumb, but it is
not part of this defect: at 6px it is still visible where it now exists.
