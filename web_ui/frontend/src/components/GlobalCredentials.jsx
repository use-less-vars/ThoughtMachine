// --- GlobalCredentials.jsx ---
// Lists vault credentials (names only, never secrets), supports delete with an
// inline two-step confirm and adding a new credential via a modal form.  The
// SAME modal is reused to ROTATE an existing credential's stored value (the
// name is locked there, and the current value is never shown or required).
// Each row also carries the "used by" join: the declared definitions (the
// solver definitions' `needs.credentials`) that name this credential.

import React, { useCallback, useEffect, useState } from 'react'
import {
  deleteCredential,
  fetchCredentialUsedBy,
  fetchCredentials,
  upsertCredentialDetailed,
} from '../globalApi'

// The outcome token upsertCredential() resolves to -> the note shown once the
// modal closes.  'saved' is the 2xx-with-an-unrecognised-body fallback, so a
// write that DID happen is never reported as a failure.
const NOTE_BY_OUTCOME = {
  created: 'Credential created.',
  rotated: 'Credential rotated.',
  saved: 'Credential saved.',
}

// The credential-name shape is the BACKEND's (thoughtmachine/validation.py
// CREDENTIAL_NAME_RE -- the name becomes the child env key verbatim), so the
// modal states the same rule.  It is GUIDANCE, not a gate: submit() never
// blocks on it, because lower-case names already live in the vault and the
// backend remains the authority on what it accepts.
const NAME_PATTERN = /^[A-Z][A-Z0-9_]*$/
const NAME_HINT = 'UPPER_SNAKE_CASE, e.g. OPENAI_API_KEY'
const NAME_HINT_INVALID =
  'Name must be UPPER_SNAKE_CASE (letters, digits, underscores; start with a letter).'

export default function GlobalCredentials() {
  const [credentials, setCredentials] = useState([])
  const [references, setReferences] = useState(null)
  const [loading, setLoading] = useState(true)
  const [showAdd, setShowAdd] = useState(false)
  const [rotateTarget, setRotateTarget] = useState(null)
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [name, setName] = useState('')
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')

  const rotating = rotateTarget !== null
  const modalOpen = showAdd || rotating

  // The name the ADD modal would post, complained about inline when it does not
  // match the backend's shape.  Advisory ONLY: submit() still sends it.
  const typedName = rotating ? '' : name.trim()
  const nameHint = typedName && !NAME_PATTERN.test(typedName) ? NAME_HINT_INVALID : NAME_HINT

  const load = useCallback(async () => {
    const d = await fetchCredentials()
    if (Array.isArray(d)) setCredentials(d)
    // null = the catalog could not be read, so every row stays silent instead
    // of claiming the credential is declared nowhere.
    setReferences(await fetchCredentialUsedBy())
    setLoading(false)
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const closeModal = () => {
    if (busy) return
    setShowAdd(false)
    setRotateTarget(null)
    setName('')
    setSecret('')
    setError('')
  }

  const openAdd = () => {
    setError('')
    setNote('')
    setRotateTarget(null)
    setName('')
    setSecret('')
    setShowAdd(true)
  }

  const openRotate = (target) => {
    setError('')
    setNote('')
    setDeleteTarget(null)
    setShowAdd(false)
    setRotateTarget(target)
    setName(target)
    setSecret('')
  }

  const submit = async (e) => {
    e.preventDefault()
    setError('')
    const target = rotating ? rotateTarget : name.trim()
    if (!target || !secret) {
      setError('Name and secret are required.')
      return
    }
    setBusy(true)
    const outcome = await upsertCredentialDetailed({ name: target, secret })
    setBusy(false)
    if (!outcome) {
      setError('Failed to save credential.')
      return
    }
    if (outcome.error) {
      // The backend's own detail (a 400 on the credential name) beats a flat
      // message; with no detail supplied, the exact fallback survives.
      setError(outcome.detail || 'Failed to save credential.')
      return
    }
    setNote(NOTE_BY_OUTCOME[outcome] || NOTE_BY_OUTCOME.saved)
    setShowAdd(false)
    setRotateTarget(null)
    setName('')
    setSecret('')
    load()
  }

  const confirmDelete = async () => {
    const target = deleteTarget
    if (!target) return
    setError('')
    setNote('')
    setBusy(true)
    const ok = await deleteCredential(target)
    setBusy(false)
    setDeleteTarget(null)
    if (!ok) {
      setError(`Failed to delete credential '${target}'.`)
    }
    load()
  }

  // The per-row join line.  NO line at all while the catalog is unreadable
  // (references === null): "unknown" is never rendered as "declared nowhere".
  const usedByLine = (credentialName) => {
    if (!references) return null
    const declared = Array.isArray(references[credentialName]) ? references[credentialName] : []
    const text = declared.length
      ? `used by (declared in definitions): ${declared.join(', ')}`
      : 'not declared in any definition'
    return <span className="gms-cred-usedby">{text}</span>
  }

  return (
    <div>
      {!modalOpen && error && <p className="gms-error">{error}</p>}
      {!modalOpen && note && (
        <p className="gms-note" role="status">
          {note}
        </p>
      )}
      {loading ? (
        <p className="gms-empty">Loading credentials…</p>
      ) : credentials.length === 0 ? (
        <p className="gms-empty">No credentials stored in the vault.</p>
      ) : (
        <div>
          {credentials.map((c) => (
            <div className="gms-cred-row" key={c.name}>
              <span className="gms-cred-name">{c.name}</span>
              <span className="gms-cred-mask">••••••••</span>
              {usedByLine(c.name)}
              {deleteTarget === c.name ? (
                <>
                  <button type="button" className="gms-cred-confirm" onClick={confirmDelete}>
                    Confirm
                  </button>
                  <button type="button" className="gms-cred-cancel" onClick={() => setDeleteTarget(null)}>
                    Cancel
                  </button>
                </>
              ) : (
                <>
                  <button type="button" className="gms-cred-rotate" onClick={() => openRotate(c.name)}>
                    Rotate
                  </button>
                  <button type="button" className="gms-cred-delete" onClick={() => setDeleteTarget(c.name)}>
                    Delete
                  </button>
                </>
              )}
            </div>
          ))}
        </div>
      )}

      <div style={{ marginTop: '0.6rem' }}>
        <button type="button" className="ws-modal-btn" onClick={openAdd}>
          + Add Credential
        </button>
      </div>

      {modalOpen && (
        <div className="gms-modal-overlay" onClick={closeModal}>
          <div
            className="gms-modal-dialog"
            role="dialog"
            aria-label={rotating ? 'Rotate credential' : 'Add credential'}
            onClick={(e) => e.stopPropagation()}
          >
            <h4 className="ws-modal-title">{rotating ? 'Rotate credential' : 'Add Credential'}</h4>
            {rotating && (
              <p className="gms-form-hint">
                Replaces the stored value. The current value is never shown and is not required.
              </p>
            )}
            <form onSubmit={submit} style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
              <label className="gms-form-field">
                Name
                <input
                  className="gms-form-input"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  readOnly={rotating}
                  autoFocus={!rotating}
                  data-testid="credential-name-input"
                />
              </label>
              {!rotating && (
                <p className="gms-form-hint" data-testid="credential-name-hint">
                  {nameHint}
                </p>
              )}
              <label className="gms-form-field">
                Secret
                <input
                  className="gms-form-input"
                  type="password"
                  value={secret}
                  onChange={(e) => setSecret(e.target.value)}
                  autoFocus={rotating}
                />
              </label>
              {error && (
                <p className="gms-modal-error" data-testid="credential-modal-error">
                  {error}
                </p>
              )}
              <div className="ws-modal-actions">
                <button type="button" className="ws-modal-btn" onClick={closeModal} disabled={busy}>
                  Cancel
                </button>
                <button type="submit" className="ws-modal-btn" disabled={busy}>
                  Save
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  )
}
