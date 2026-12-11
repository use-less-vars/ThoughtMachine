# ticket: `ui/two-apply-split`

**Filed:** 2026-12-11 (host-warning / host-git residual arc)
**Status:** filed, not started
**Severity:** medium — a dead commit button at the moment of a security-sensitive change, and a split any future acknowledgement gate has to take a side on.

## Symptom

The workspace page has **two** Apply buttons, and their `disabled` predicates are computed
from different values. A host-only change (flip the host-execution switch, touch no resource
permission) enables the header Apply while leaving the Permissions tab's own
**Apply Permissions** button disabled.

## Evidence

Header Apply — `web_ui/frontend/src/components/workspace/WorkspaceDetailPage.jsx:716-723`,
predicate at `:719`:

```jsx
disabled={!pendingChanges || saving}
```

Permissions-tab Apply Permissions — same file, `:305`:

```jsx
<button type="button" className="wdp-apply" disabled={!dirty || saving} onClick={onApply}>
```

The two predicates resolve to different values because their inputs differ:

- `pendingChanges = hostChanged || permissionsDirty` — `:569`, with `hostChanged` at `:564`
  and `permissionsDirty` at `:565-568`.
- `dirty` is the tab's prop (`:151`), passed at `:816` as `dirty={permissionsDirty}` — the
  permission half only.

Both buttons call the same `handleApply`, whose guard is the wider predicate
(`:619-620`, `if (!summary || !pendingChanges || saving) return`). So the split is **purely in
the disabled predicate**; the handler is already correct.

The existing suite shows the two paths are exercised separately and never reconciled:

- `web_ui/frontend/src/components/__tests__/WorkspaceDetailPagePermissions.test.jsx:264-274`
  asserts both buttons move together — but only after a *permission* changes.
- `.../WorkspaceDetailPagePermissions.test.jsx:292-302` is the host-only flow: toggle →
  confirm → `fireEvent.click(screen.getByRole('button', { name: 'Apply' }))` at `:297`. It
  clicks the **header** button and never touches `Apply Permissions`. That is the split,
  visible in the tests: the host-only path has no live button inside the Permissions tab.

## Impact

- A user working in the Permissions tab who flips the host switch sees *Unsaved changes*
  appear (`:715`) and a dead **Apply Permissions** button in the panel they are looking at.
  The only live affordance is the header button, outside that panel. Nothing is broken
  mechanically — the change is committable — but the nearest button to the user refuses.
- This is a UI lie in the moment of a security-sensitive action: the one thing the user is
  trying to commit is the one thing the local button will not do.
- More importantly for the next pass: any acknowledgement gate ("I understand this enables
  host git") attached to "Apply" must pick a side of this split. If it guards the header
  button only, the tab button is a bypass; if it guards the tab button only, the header is.
  The split has to be collapsed *before* a gate is hung on it, not after.

## Proposed fix

Either is acceptable; pick one and delete the other:

1. **Single predicate** — pass `pendingChanges` (not `permissionsDirty`) to the tab and use
   `disabled={!pendingChanges || saving}` on both buttons. One state, two mirrors of it.
2. **One affordance** — remove the tab-level Apply Permissions button entirely so the page has
   exactly one commit point. Fewer places for a gate to leak.

## Why not now

Deferred deliberately: the correct shape depends on the two-axis permission schema work (D3),
where the permissions payload itself changes (host axis split from resource-ceiling axis). Fixing
the predicate now would have to be redone when `dirty` is redefined against the new payload, and
it would tangle an unrelated concern into the warning-text change. Filed rather than fixed.
