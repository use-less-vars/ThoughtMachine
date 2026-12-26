// --- GlobalResources.jsx ---
// Renders the shared resource catalog as cards. Editing is not implemented
// yet, so the Edit button is disabled.

import React, { useEffect, useState } from 'react'
import { fetchCredentialNames, fetchResourceCatalog } from '../globalApi'

// The credential NAMES a served catalog row declares.  GET /api/resource-catalog
// serves `needs` as {credentials: [names]} on a real row and as null on a
// display-only row (web_ui/backend/server.py:5086-5093); a row the backend did
// not decorate carries no `needs` key at all.  Anything else renders nothing.
function declaredCredentials(r) {
  const needs = r && r.needs
  const list = needs && Array.isArray(needs.credentials) ? needs.credentials : []
  return list.filter((n) => typeof n === 'string' && n.trim() !== '')
}

// `vaultNames` is null when the vault list could not be read: then NO name is
// marked missing, because a failed read is not evidence of an absent secret.
function needsLabel(names, vaultNames) {
  const shown = names.map((n) =>
    vaultNames && !vaultNames.includes(n) ? `${n} (not in vault)` : n
  )
  return `needs credentials: ${shown.join(', ')}`
}

export default function GlobalResources() {
  const [resources, setResources] = useState([])
  const [vaultNames, setVaultNames] = useState(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    const load = async () => {
      const [data, names] = await Promise.all([fetchResourceCatalog(), fetchCredentialNames()])
      if (cancelled) return
      setResources(data)
      setVaultNames(Array.isArray(names) ? names : null)
      setLoading(false)
    }
    load()
    return () => {
      cancelled = true
    }
  }, [])

  if (loading) return <p className="gms-empty">Loading resources…</p>
  if (resources.length === 0) return <p className="gms-empty">No resources available.</p>

  return (
    <div className="gms-resource-grid">
      {resources.map((r) => (
        <article className="gms-resource-card" key={r.id || r.name}>
          <div className="gms-resource-head">
            <h4 className="gms-resource-name">{r.display_name || r.name}</h4>
            {r.dockerfile_reference ? (
              <span className="gms-badge gms-badge-container">Containerized</span>
            ) : null}
          </div>
          <p className="gms-resource-desc">{r.description}</p>
          {Array.isArray(r.permission_grain_set) && r.permission_grain_set.length > 0 ? (
            <div className="gms-grain-row">
              {r.permission_grain_set.map((g) => (
                <span className="gms-badge gms-grain" key={g}>
                  {g}
                </span>
              ))}
            </div>
          ) : null}
          {r.execution_mode ? (
            <div className="gms-resource-line">Context: {r.execution_mode}</div>
          ) : null}
          {Array.isArray(r.tools) && r.tools.length > 0 ? (
            <div className="gms-resource-line">Tools: {r.tools.join(', ')}</div>
          ) : null}
          {declaredCredentials(r).length > 0 ? (
            <div className="gms-resource-line">
              {needsLabel(declaredCredentials(r), vaultNames)}
            </div>
          ) : null}
          <button type="button" className="gms-btn-disabled" disabled title="Coming soon">
            Edit
          </button>
        </article>
      ))}
    </div>
  )
}
