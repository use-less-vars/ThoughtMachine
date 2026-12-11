# ticket: `ui/onboarding-hostresources-inert`

**Filed:** 2026-12-11 (host-warning / host-git residual arc)
**Status:** filed, not started
**Severity:** medium — the user is asked to consent to host access at creation time, the
answer is discarded, and the recap screen then reports the discarded answer back as a
configured value.

## Symptom

The onboarding wizard's workspace step renders a host-resources checkbox. Ticking it does not
affect the created workspace: the value never leaves component state, so a workspace created
after ticking "Allow agents to access host resources" has host access **off**.

## Evidence — the checkbox

`web_ui/frontend/src/components/OnboardingWizard.jsx`:

- state declared at `:160` — `const [hostResources, setHostResources] = useState(false)`
- rendered at `:484-492`, `aria-label="Allow host resource access"` (`:489`), label text
  `Allow agents to access host resources` (`:491`), `onChange` sets state at `:488`
- an inline disclaimer sits directly beneath it, `:493-495`:
  `Description and host-resource access are frontend-only for now — they are not persisted yet.`
- the value is re-displayed on the step-4 recap, `:522`:
  `<SummaryRow label="Host resources" value={hostResources ? 'On' : 'Off'} />`

A grep for `hostResources` across the file returns only `:160`, `:487-489`, `:491` and `:522` —
declaration, binding, and two display sites. There is no reference in any request body.

## Evidence — the requests (verified by reading every `fetch` in the file)

`grep -n "fetch(" OnboardingWizard.jsx` returns six call sites: `:197` (test-connection),
`:261`, `:272`, `:283`, `:302`, `:327`. The workspace-creating path is `createWorkspace`
(`:247`) and sends exactly three requests:

| line | endpoint | body |
|------|----------|------|
| `:261-265` | `POST /api/browse/create` | `{ parent_path: '~', name: 'workspaces' }` |
| `:272-276` | `POST /api/browse/create` | `{ parent_path: '~/workspaces', name: slug }` |
| `:283-287` | `POST /api/workspace/resolve` | `{ path: workspacePath }` |

`:302` and `:327` are `POST /api/onboarding/complete`, body-less.

**Finding: the checkbox is INERT — it is never sent, and it is not sent under any other name
either.** The workspace is registered by path alone (`:286`), and no request in the wizard
carries a host-access field. (`workspaceDescription`, `:159`, is inert for the same reason,
which is why the `:494` disclaimer names both.) The only code path in the frontend that writes
`allow_host_resources` at all is the detail page's permission PUT —
`web_ui/frontend/src/components/workspace/WorkspaceDetailPage.jsx:625-628`.

## Impact — stated precisely

The disclaimer at `:494` *does* tell the truth, in 0.7rem grey (`#6c7086`), immediately below the
control. So this is not an undisclosed lie. The problem is what happens next: the step-4 recap at
`:522` renders `Host resources: On` as a **configured value** in a summary block headed
"here's what was configured" (`:517`). A user who ticked the box reads a recap that confirms the
grant, and the machine will later refuse the very action they believe they authorised. Consent
was collected and then contradicted — worse than never asking, because it manufactures a belief
the system does not honour.

This is the same failure mode the host-execution warning addresses from the other side: the
warning was softened into reassurance, and this checkbox collects consent that is thrown away.
Both leave the user misinformed about host access at the exact moment it matters.

## Proposed fix options (do not implement yet)

- **(a) Wire it up** — include host access in the creation path if the backend can accept it.
  Today it cannot: registration is `POST /api/workspace/resolve` with `{ path }` only, and the
  permission surface is written afterwards via `PUT /api/workspace/{id}/permissions`. This
  option requires a backend field, so it is not a frontend-only change.
- **(b) Remove the checkbox** and point the user at Workspace Config → host execution after
  creation, where a real, persisted toggle (with a confirmation gate) already exists. If the
  recap keeps a `Host resources` row it must show the *actual* persisted state, or be dropped.

Both options must agree with the two-axis permission schema work (D3), which redefines where the
host axis is stored — option (a) would otherwise pin the creation payload to a shape that is
about to change. Filed rather than fixed.
