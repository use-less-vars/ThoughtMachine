/**
 * WorkerInstanceConfigModal — the per-worker-INSTANCE cogwheel.
 *
 * The backend keeps three things apart and this modal must never blend them:
 *
 *   live        -- the AgentConfig the running agent holds right now;
 *   template    -- the `workers.json` entry a respawn would read;
 *   definition  -- the copy the live thread was BUILT from (in memory).
 *
 * `GET /api/workspace/{ws}/workers/{name}/config/effective` is the single
 * source of truth for that split (web_ui/backend/workspace_routes.py:2100).
 * Its response shape, verified in source, is:
 *
 *   { workspace_id, name, instance_id, session_id,
 *     live | null, live_available, live_error,
 *     persisted (a normalised WorkerDefinition dump), persisted_source
 *       ('workers.json' | 'template' | 'absent'),
 *     definition: { in_memory, in_memory_agrees, stale_fields },
 *     fields: { <AgentConfig field>: { definition_field, live, persisted,
 *                                      agrees, tier [, applicability] } },
 *     diverged_fields, matching_fields, undeclared_fields,
 *     secret_fields: { api_key: { key_set, key_hint } } }
 *
 * `fields` is keyed by the LIVE AgentConfig field name and is built only from
 * `DEFINITION_CONFIG_FIELD_MAP` (agent/core/agent.py:192), so every entry in it
 * is a field the worker definition can actually carry — those, and only those,
 * get an editable input. Anything outside that map (notably `api_key`, which is
 * `exclude=True` on AgentConfig) is rendered read-only and can never reach the
 * request body: the patch is built exclusively from `fields` entries.
 *
 * Two different writes must stay visibly different:
 *   POST .../config?persist=false  -> this instance only, until it respawns;
 *   POST .../config?persist=true   -> rewrites the template in workers.json.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react'

const BG_PRIMARY = '#1e1e2e'
const SURFACE = '#181825'
const BORDER = '#45475a'
const TEXT_PRIMARY = '#cdd6f4'
const TEXT_SECONDARY = '#a6adc8'
const AMBER = '#f9e2af'
const GREEN = '#a6e3a1'
const LINK = '#89b4fa'

/** Fields whose value is a number in AgentConfig (so the payload must not
 *  carry the input's string form). Everything else is a string. */
const NUMERIC_FIELDS = new Set([
  'temperature',
  'max_turns',
  'timeout_seconds',
  'token_limit',
  'tool_output_token_limit',
  'token_monitor_warning_threshold',
  'token_monitor_critical_threshold',
])

const TEXTAREA_FIELDS = new Set(['system_prompt'])

const overlayStyle = {
  position: 'fixed',
  inset: 0,
  background: 'rgba(0,0,0,0.6)',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  zIndex: 1200,
  padding: '1rem',
}

const boxStyle = {
  background: BG_PRIMARY,
  border: `1px solid ${BORDER}`,
  borderRadius: '6px',
  width: 'min(760px, 92vw)',
  maxHeight: '86vh',
  display: 'flex',
  flexDirection: 'column',
  color: TEXT_PRIMARY,
  fontSize: '0.8rem',
  boxShadow: '0 10px 30px rgba(0,0,0,0.5)',
}

const headerStyle = {
  display: 'flex',
  alignItems: 'flex-start',
  justifyContent: 'space-between',
  gap: '0.5rem',
  padding: '0.75rem 0.9rem',
  borderBottom: `1px solid ${BORDER}`,
  background: SURFACE,
  borderRadius: '6px 6px 0 0',
}

const bodyStyle = {
  padding: '0.75rem 0.9rem',
  overflowY: 'auto',
  display: 'flex',
  flexDirection: 'column',
  gap: '0.75rem',
}

const footerStyle = {
  padding: '0.75rem 0.9rem',
  borderTop: `1px solid ${BORDER}`,
  background: SURFACE,
  display: 'flex',
  flexDirection: 'column',
  gap: '0.5rem',
}

const sectionStyle = {
  border: `1px solid ${BORDER}`,
  borderRadius: '4px',
  background: SURFACE,
  padding: '0.5rem 0.6rem',
}

const cellLabelStyle = {
  color: TEXT_SECONDARY,
  fontSize: '0.65rem',
  textTransform: 'uppercase',
  letterSpacing: '0.04em',
  marginBottom: '0.15rem',
}

const inputStyle = {
  width: '100%',
  boxSizing: 'border-box',
  background: BG_PRIMARY,
  color: TEXT_PRIMARY,
  border: `1px solid ${BORDER}`,
  borderRadius: '3px',
  padding: '0.2rem 0.35rem',
  fontSize: '0.75rem',
  fontFamily: 'inherit',
}

const primaryButtonStyle = {
  background: LINK,
  color: BG_PRIMARY,
  border: 'none',
  borderRadius: '3px',
  padding: '0.35rem 0.7rem',
  fontWeight: 600,
  fontSize: '0.75rem',
  cursor: 'pointer',
}

const secondaryButtonStyle = {
  background: 'transparent',
  color: AMBER,
  border: `1px solid ${AMBER}`,
  borderRadius: '3px',
  padding: '0.35rem 0.7rem',
  fontWeight: 600,
  fontSize: '0.75rem',
  cursor: 'pointer',
}

const disabledButtonStyle = {
  opacity: 0.5,
  cursor: 'default',
}

const ghostButtonStyle = {
  background: 'transparent',
  color: TEXT_SECONDARY,
  border: `1px solid ${BORDER}`,
  borderRadius: '3px',
  padding: '0.35rem 0.7rem',
  fontSize: '0.75rem',
  cursor: 'pointer',
}

/** Render a response value: absent is an em dash, never blank or 'undefined'. */
function renderValue(value) {
  if (value === undefined || value === null || value === '') {
    return <span style={{ color: TEXT_SECONDARY }}>—</span>
  }
  let text
  if (typeof value === 'object') {
    try {
      text = JSON.stringify(value)
    } catch (err) {
      text = String(value)
    }
  } else {
    text = String(value)
  }
  const shown = text.length > 90 ? `${text.slice(0, 90)}…` : text
  return (
    <code title={text} style={{ fontSize: '0.72rem', wordBreak: 'break-word' }}>
      {shown}
    </code>
  )
}

function stringifySeed(value) {
  if (value === undefined || value === null) return ''
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch (err) {
      return String(value)
    }
  }
  return String(value)
}

/** Seed the editor from what the instance is running, falling back to the
 *  template value when nothing is live (so an empty patch means "unedited"). */
function initialDraft(payload) {
  const fields = payload && payload.fields && typeof payload.fields === 'object' ? payload.fields : {}
  const draft = {}
  for (const [field, entry] of Object.entries(fields)) {
    const seed =
      entry && entry.live !== undefined && entry.live !== null ? entry.live : entry && entry.persisted
    draft[field] = stringifySeed(seed)
  }
  return draft
}

function coerceValue(field, raw) {
  const text = raw === undefined || raw === null ? '' : String(raw)
  if (NUMERIC_FIELDS.has(field)) {
    const trimmed = text.trim()
    if (trimmed === '') return null
    const parsed = Number(trimmed)
    return Number.isNaN(parsed) ? null : parsed
  }
  return text
}

function tierBadge(tier) {
  if (tier === 'hot_swap') return { label: 'applies next turn', color: GREEN }
  if (tier === 'requires_respawn') return { label: 'needs respawn', color: AMBER }
  return { label: 'tier unknown', color: TEXT_SECONDARY }
}

function definitionSummary(definition) {
  if (!definition || typeof definition !== 'object') return 'not reported'
  const agrees = definition.in_memory_agrees
  if (agrees === true) return 'in sync'
  if (agrees === false) {
    const stale = Array.isArray(definition.stale_fields) ? definition.stale_fields : []
    return `stale: ${stale.length ? stale.join(', ') : 'unknown fields'}`
  }
  return 'not comparable'
}

export function WorkerInstanceConfigModal({
  workspaceId,
  workerName,
  instanceId,
  instanceLabel,
  sessionId,
  configTiers = {},
  onClose,
  onApplied,
}) {
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(null)
  const [effective, setEffective] = useState(null)
  const [fetchedTiers, setFetchedTiers] = useState(null)
  const [draft, setDraft] = useState({})
  const [posting, setPosting] = useState(false)
  const [postResult, setPostResult] = useState(null)
  const [postError, setPostError] = useState(null)
  const [templateConfirm, setTemplateConfirm] = useState(false)
  const [reloadToken, setReloadToken] = useState(0)

  const tiersEmpty = !configTiers || Object.keys(configTiers).length === 0

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setLoadError(null)

    const query = new URLSearchParams()
    if (instanceId !== undefined && instanceId !== null) query.set('instance_id', String(instanceId))
    if (sessionId) query.set('session_id', sessionId)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const effectiveUrl =
      `/api/workspace/${encodeURIComponent(workspaceId)}/workers/` +
      `${encodeURIComponent(workerName)}/config/effective${suffix}`

    ;(async () => {
      try {
        const effectiveRes = await fetch(effectiveUrl)
        if (!effectiveRes.ok) {
          // The backend's not-found carries the truth (what was looked for and
          // where); show that instead of a bare status code.  A body without a
          // detail message still falls back to the HTTP status.
          let detailMessage = null
          try {
            const errBody = await effectiveRes.json()
            detailMessage =
              (errBody && errBody.detail && errBody.detail.message) || null
          } catch (jsonErr) {
            detailMessage = null
          }
          throw new Error(detailMessage || `HTTP ${effectiveRes.status}`)
        }
        const payload = await effectiveRes.json()
        if (cancelled) return
        setEffective(payload)
        setDraft(initialDraft(payload))
        if (tiersEmpty) {
          // The panel did not hand us the authority map: ask for it ourselves
          // rather than inventing a badge.
          try {
            const tiersRes = await fetch(
              `/api/workspace/${encodeURIComponent(workspaceId)}/config_tiers`
            )
            if (tiersRes && tiersRes.ok) {
              const tiersPayload = await tiersRes.json()
              if (!cancelled && tiersPayload && typeof tiersPayload.tiers === 'object') {
                setFetchedTiers(tiersPayload.tiers)
              }
            }
          } catch (tiersErr) {
            if (!cancelled) setFetchedTiers(null)
          }
        }
        if (!cancelled) setLoading(false)
      } catch (err) {
        if (cancelled) return
        setLoadError((err && err.message) || String(err))
        setLoading(false)
      }
    })()

    return () => {
      cancelled = true
    }
  }, [workspaceId, workerName, instanceId, sessionId, tiersEmpty, reloadToken])

  useEffect(() => {
    const onKeyDown = (event) => {
      if (event.key === 'Escape' && onClose) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  const tiers = tiersEmpty ? fetchedTiers || {} : configTiers

  const fields = useMemo(() => {
    if (!effective || !effective.fields || typeof effective.fields !== 'object') return {}
    return effective.fields
  }, [effective])

  // The patch is built ONLY from `fields` entries (i.e. from
  // DEFINITION_CONFIG_FIELD_MAP), and only from values the user changed.
  const patch = useMemo(() => {
    const changed = {}
    for (const [field, entry] of Object.entries(fields)) {
      if (!entry || !entry.definition_field) continue
      const seed = entry.live !== undefined && entry.live !== null ? entry.live : entry.persisted
      const before = stringifySeed(seed)
      const after = draft[field]
      if (after === undefined) continue
      if (String(after) === before) continue
      changed[field] = coerceValue(field, after)
    }
    return changed
  }, [fields, draft])

  const patchSize = Object.keys(patch).length
  const canPost = !posting && !loading && patchSize > 0

  const postConfig = useCallback(
    async (persist) => {
      setPosting(true)
      setPostResult(null)
      setPostError(null)
      const query = new URLSearchParams()
      if (instanceId !== undefined && instanceId !== null) query.set('instance_id', String(instanceId))
      if (sessionId) query.set('session_id', sessionId)
      query.set('persist', persist ? 'true' : 'false')
      const url =
        `/api/workspace/${encodeURIComponent(workspaceId)}/workers/` +
        `${encodeURIComponent(workerName)}/config?${query.toString()}`
      try {
        const res = await fetch(url, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ config: patch, persist }),
        })
        let body = null
        try {
          body = await res.json()
        } catch (jsonErr) {
          body = null
        }
        const ok = res.ok && !(body && body.ok === false)
        const result = { ...(body || {}), ok, httpStatus: res.status }
        setPostResult(result)
        if (ok && onApplied) onApplied(result)
      } catch (err) {
        setPostError((err && err.message) || String(err))
      } finally {
        setPosting(false)
      }
    },
    [patch, workspaceId, workerName, instanceId, sessionId, onApplied]
  )

  const diverged = Array.isArray(effective && effective.diverged_fields) ? effective.diverged_fields : []
  const persistedSource = (effective && effective.persisted_source) || 'unknown'
  const liveAvailable = Boolean(effective && effective.live_available)
  const liveError = effective && effective.live_error

  const verdict = (() => {
    if (!postResult) return null
    if (postResult.ok && postResult.applied_live) {
      return { color: GREEN, headline: 'Applied to the running worker' }
    }
    if (!postResult.ok) {
      return { color: AMBER, headline: 'Not applied — needs a respawn' }
    }
    return { color: AMBER, headline: 'Not applied live — needs a respawn' }
  })()

  const durabilityWarning =
    postResult && postResult.durability && postResult.durability !== 'persisted'
      ? postResult.durability
      : null

  return (
    <div
      data-testid="wcm-overlay"
      style={overlayStyle}
      onClick={(event) => {
        if (event.target === event.currentTarget && onClose) onClose()
      }}
      role="presentation"
    >
      <div
        data-testid="wcm-modal"
        role="dialog"
        aria-modal="true"
        aria-label={`Configure instance ${instanceLabel || workerName}`}
        style={boxStyle}
      >
        <div style={headerStyle}>
          <div>
            <div style={{ fontWeight: 600, fontSize: '0.9rem' }}>{instanceLabel || workerName}</div>
            <div style={{ color: TEXT_SECONDARY, fontSize: '0.72rem' }}>
              instance of template {workerName}
            </div>
          </div>
          <button type="button" aria-label="Close" onClick={onClose} style={ghostButtonStyle}>
            ×
          </button>
        </div>

        <div style={bodyStyle}>
          {loading && <div data-testid="wcm-loading">Loading instance configuration…</div>}

          {!loading && loadError && (
            <div data-testid="wcm-load-error" style={{ ...sectionStyle, borderColor: AMBER }}>
              <div style={{ color: AMBER }}>
                Could not read this instance&apos;s configuration: {loadError}
              </div>
              <button
                type="button"
                data-testid="wcm-retry"
                style={{ ...ghostButtonStyle, marginTop: '0.4rem' }}
                onClick={() => setReloadToken((n) => n + 1)}
              >
                Retry
              </button>
            </div>
          )}

          {!loading && !loadError && effective && (
            <>
              {/* Divergence banner: the reason this modal exists. */}
              <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                <div style={{ ...sectionStyle, flex: '1 1 0', minWidth: 0 }}>
                  <div style={cellLabelStyle}>Live</div>
                  <div data-testid="wcm-state-live">{liveAvailable ? 'running' : 'no live agent'}</div>
                  {!liveAvailable && liveError && (
                    <div
                      data-testid="wcm-live-error"
                      style={{ color: TEXT_SECONDARY, fontSize: '0.68rem' }}
                    >
                      {liveError}
                    </div>
                  )}
                </div>
                <div style={{ ...sectionStyle, flex: '1 1 0', minWidth: 0 }}>
                  <div style={cellLabelStyle}>Template</div>
                  <div data-testid="wcm-state-template">{persistedSource}</div>
                </div>
                <div style={{ ...sectionStyle, flex: '1 1 0', minWidth: 0 }}>
                  <div style={cellLabelStyle}>Definition</div>
                  <div data-testid="wcm-state-definition">{definitionSummary(effective.definition)}</div>
                </div>
              </div>

              {diverged.length > 0 && (
                <div
                  data-testid="wcm-diverged-chips"
                  style={{
                    display: 'flex',
                    gap: '0.3rem',
                    flexWrap: 'wrap',
                    alignItems: 'center',
                    color: AMBER,
                    fontSize: '0.72rem',
                  }}
                >
                  <span>differs from template:</span>
                  {diverged.map((field) => (
                    <span
                      key={`diverged-${field}`}
                      style={{
                        border: `1px solid ${AMBER}`,
                        color: AMBER,
                        borderRadius: '3px',
                        padding: '0.05rem 0.3rem',
                        fontSize: '0.68rem',
                      }}
                    >
                      {field}
                    </span>
                  ))}
                </div>
              )}

              {/* Field editor */}
              <div
                data-testid="wcm-fields"
                style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}
              >
                {Object.entries(fields).map(([field, entry]) => {
                  const badge = tierBadge((tiers || {})[field])
                  const editable = Boolean(entry && entry.definition_field)
                  const edited = Object.prototype.hasOwnProperty.call(patch, field)
                  return (
                    <div
                      key={field}
                      data-testid={`wcm-field-${field}`}
                      style={{
                        display: 'flex',
                        alignItems: 'flex-start',
                        gap: '0.5rem',
                        padding: '0.3rem 0.4rem',
                        border: `1px solid ${edited ? AMBER : BORDER}`,
                        borderRadius: '3px',
                        background: BG_PRIMARY,
                      }}
                    >
                      <div style={{ flex: '0 0 150px', minWidth: 0 }}>
                        <div style={{ fontWeight: 600, fontSize: '0.75rem' }}>{field}</div>
                        <div style={{ color: TEXT_SECONDARY, fontSize: '0.65rem' }}>
                          {entry.definition_field || 'not carried by the definition'}
                        </div>
                      </div>
                      <div style={{ flex: '1 1 0', minWidth: 0 }}>
                        <div style={cellLabelStyle}>live</div>
                        <div data-testid={`wcm-live-${field}`}>{renderValue(entry.live)}</div>
                      </div>
                      <div style={{ flex: '1 1 0', minWidth: 0 }}>
                        <div style={cellLabelStyle}>template</div>
                        <div data-testid={`wcm-persisted-${field}`}>{renderValue(entry.persisted)}</div>
                      </div>
                      <div style={{ flex: '0 0 108px', textAlign: 'right' }}>
                        <span
                          data-testid={`wcm-tier-${field}`}
                          style={{ color: badge.color, fontSize: '0.66rem' }}
                        >
                          {badge.label}
                        </span>
                        {entry.agrees === false && (
                          <div
                            data-testid={`wcm-differs-${field}`}
                            style={{ color: AMBER, fontSize: '0.64rem' }}
                          >
                            differs
                          </div>
                        )}
                        {entry.agrees === null && (
                          <div style={{ color: TEXT_SECONDARY, fontSize: '0.64rem' }}>undeclared</div>
                        )}
                      </div>
                      <div style={{ flex: '0 0 170px', minWidth: 0 }}>
                        {editable ? (
                          TEXTAREA_FIELDS.has(field) ? (
                            <textarea
                              aria-label={`${field} value`}
                              rows={2}
                              value={draft[field] === undefined ? '' : draft[field]}
                              onChange={(event) =>
                                setDraft((prev) => ({ ...prev, [field]: event.target.value }))
                              }
                              style={inputStyle}
                            />
                          ) : (
                            <input
                              aria-label={`${field} value`}
                              value={draft[field] === undefined ? '' : draft[field]}
                              onChange={(event) =>
                                setDraft((prev) => ({ ...prev, [field]: event.target.value }))
                              }
                              style={inputStyle}
                            />
                          )
                        ) : (
                          <span style={{ color: TEXT_SECONDARY, fontSize: '0.66rem' }}>
                            read-only — not carried by the worker definition
                          </span>
                        )}
                        {field === 'reasoning_effort' && entry.applicability && (
                          <div
                            style={{ color: TEXT_SECONDARY, fontSize: '0.62rem', marginTop: '0.15rem' }}
                          >
                            effort applies: {JSON.stringify(entry.applicability)}
                          </div>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>

              {/* Secrets: shown as a masked hint only, never round-tripped. */}
              {effective.secret_fields && typeof effective.secret_fields === 'object' && (
                <div data-testid="wcm-secrets" style={sectionStyle}>
                  {Object.entries(effective.secret_fields).map(([secretName, info]) => (
                    <div key={`secret-${secretName}`} style={{ display: 'flex', gap: '0.5rem' }}>
                      <span style={{ flex: '0 0 150px', fontWeight: 600, fontSize: '0.75rem' }}>
                        {secretName}
                      </span>
                      <span data-testid={`wcm-secret-${secretName}`} style={{ color: TEXT_SECONDARY }}>
                        {info && info.key_set ? 'set' : 'not set'}
                        {info && info.key_hint ? ` (${info.key_hint})` : ''}
                      </span>
                      <span style={{ color: TEXT_SECONDARY, fontSize: '0.66rem' }}>
                        session-owned — never edited here
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {postResult && verdict && (
                <div data-testid="wcm-verdict" style={{ ...sectionStyle, borderColor: verdict.color }}>
                  <div style={{ color: verdict.color, fontWeight: 600 }}>{verdict.headline}</div>
                  <div style={{ color: TEXT_SECONDARY, fontSize: '0.7rem', marginTop: '0.15rem' }}>
                    tier: {postResult.tier === undefined || postResult.tier === null ? '—' : postResult.tier}
                    {' · '}applied_live: {String(postResult.applied_live === true)}
                    {' · '}durability: {postResult.durability || '—'}
                    {' · '}HTTP {postResult.httpStatus}
                  </div>
                  {Array.isArray(postResult.unpersisted_fields) &&
                    postResult.unpersisted_fields.length > 0 && (
                      <div
                        data-testid="wcm-unpersisted"
                        style={{ color: AMBER, fontSize: '0.7rem', marginTop: '0.15rem' }}
                      >
                        not written: {postResult.unpersisted_fields.join(', ')}
                      </div>
                    )}
                  {postResult.persist_error && (
                    <div
                      data-testid="wcm-persist-error"
                      style={{ color: AMBER, fontSize: '0.7rem', marginTop: '0.15rem' }}
                    >
                      {postResult.persist_error}
                    </div>
                  )}
                  {durabilityWarning && (
                    <div
                      data-testid="wcm-durability-warning"
                      style={{ color: AMBER, fontSize: '0.7rem', marginTop: '0.15rem' }}
                    >
                      {durabilityWarning === 'live_only'
                        ? 'Nothing was written to workers.json — this change is live only and reverts on the next respawn.'
                        : 'Only part of this change was written to workers.json.'}
                    </div>
                  )}
                </div>
              )}

              {postError && (
                <div data-testid="wcm-post-error" style={{ ...sectionStyle, borderColor: AMBER }}>
                  <span style={{ color: AMBER }}>Request failed: {postError}</span>
                </div>
              )}
            </>
          )}
        </div>

        {!loading && !loadError && effective && (
          <div style={footerStyle}>
            {templateConfirm ? (
              <div data-testid="wcm-template-confirm" style={{ ...sectionStyle, borderColor: AMBER }}>
                <div style={{ color: AMBER, fontWeight: 600 }}>
                  This rewrites the saved definition in workers.json.
                </div>
                <div style={{ color: TEXT_SECONDARY, marginTop: '0.2rem' }}>
                  It applies to ALL instances spawned from template {workerName} from now on. Running
                  instances (including this one) are unaffected until they respawn.
                </div>
                <div style={{ display: 'flex', gap: '0.4rem', marginTop: '0.45rem' }}>
                  <button
                    type="button"
                    data-testid="wcm-template-confirm-yes"
                    disabled={!canPost}
                    style={{ ...secondaryButtonStyle, ...(canPost ? {} : disabledButtonStyle) }}
                    onClick={() => {
                      setTemplateConfirm(false)
                      postConfig(true)
                    }}
                  >
                    Confirm — save to template
                  </button>
                  <button
                    type="button"
                    data-testid="wcm-template-confirm-cancel"
                    style={ghostButtonStyle}
                    onClick={() => setTemplateConfirm(false)}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <div
                style={{ display: 'flex', gap: '0.5rem', alignItems: 'flex-start', flexWrap: 'wrap' }}
              >
                <div>
                  <button
                    type="button"
                    data-testid="wcm-apply"
                    disabled={!canPost}
                    style={{ ...primaryButtonStyle, ...(canPost ? {} : disabledButtonStyle) }}
                    onClick={() => postConfig(false)}
                  >
                    Apply to this instance now
                  </button>
                  <div style={{ color: TEXT_SECONDARY, fontSize: '0.66rem', marginTop: '0.2rem' }}>
                    Ephemeral — reverts the next time this worker respawns.
                  </div>
                </div>
                <div>
                  <button
                    type="button"
                    data-testid="wcm-save-template"
                    disabled={!canPost}
                    style={{ ...secondaryButtonStyle, ...(canPost ? {} : disabledButtonStyle) }}
                    onClick={() => setTemplateConfirm(true)}
                  >
                    Save to template
                  </button>
                  <div style={{ color: TEXT_SECONDARY, fontSize: '0.66rem', marginTop: '0.2rem' }}>
                    Changes the saved definition for every instance of this template.
                  </div>
                </div>
                <div
                  style={{
                    flex: '1 1 auto',
                    textAlign: 'right',
                    color: TEXT_SECONDARY,
                    fontSize: '0.68rem',
                  }}
                >
                  {patchSize === 0
                    ? 'no changes yet'
                    : `${patchSize} field${patchSize === 1 ? '' : 's'} edited`}
                  {posting ? ' · sending…' : ''}
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

export default WorkerInstanceConfigModal
