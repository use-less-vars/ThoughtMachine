// --- SetupDoctorPanel.jsx ---
// Landing-page "Setup doctor" panel: a READ-ONLY install-health report that
// consumes GET /api/setup/status ({ ok, checks: [{ id, status, detail, advisory }] }).
// It is mounted on the selector view because the endpoint is INSTALL-scoped: it
// describes this machine's install, not a workspace and not a session.
//
// Two load-bearing rules:
//   * collapsed by default and it NEVER fetches until the user expands it — the
//     first expand fetches, the result is then cached (sibling tests render the
//     selector view with per-URL fetch stubs, so a fetch on mount would break them);
//   * a row is ADVISORY only when `check.advisory === true`. A missing/undefined
//     flag is REQUIRED (fail-safe: an unknown row is never silently downgraded to
//     advisory), and an advisory row is NEVER red — an unexpected 'fail' on an
//     advisory row is clamped to amber.
//
// Rows render REQUIRED first, then ADVISORY, preserving the server order inside
// each group. No check id is hard-coded anywhere in this file.
//
// Styling is inline (Catppuccin Mocha, the VaultHealthPanel palette); the
// `setup-doctor-*` class names are the selection hooks. The panel is read-only:
// it offers no repair action and no new endpoint.
//
// It also states the API's AUTH POSTURE from GET /api/auth/session, whose whole
// documented payload is `{authenticated: true, credential: 'cookie'|'bearer'}`
// (200) or `{authenticated: false}` (401). Only those two fields are read, so
// no part of the token can reach the DOM. The server has no auth-off mode
// (AuthBoundaryMiddleware is installed unconditionally), so `authenticated:
// false` is worded as an absent credential on THIS request, never as "open".
// The auth request is separate from the install-status request: it can fail
// without costing the report its rows.

import React, { useCallback, useEffect, useState } from 'react'
import { apiUrl } from '../apiBase'

// Overall verdict — exact strings, keyed off the payload's `ok` flag.
const VERDICT_USABLE = 'Install usable'
const VERDICT_UNUSABLE = 'Install is not usable'

// Copy carried by every advisory row.
const ADVISORY_NOTE = 'does not block install'

// Auth-posture row copy. Every string is derived from the two documented
// fields of GET /api/auth/session; there is no state the payload cannot show.
const AUTH_ROW_ID = 'auth'
const AUTH_GATED_COOKIE = 'Auth: token-gated (cookie session)'
const AUTH_GATED_BEARER = 'Auth: token-gated (bearer token)'
const AUTH_GATED = 'Auth: token-gated'
const AUTH_NO_CREDENTIAL = 'Auth: no valid credential on this request'
const AUTH_UNKNOWN = 'Auth: unknown'

// Row tone -> inline tone style. Red is reachable for a REQUIRED row only.
const TONE_STYLE = {
  ok: { borderLeft: '3px solid #a6e3a1' },
  warn: { borderLeft: '3px solid #f9e2af' },
  fail: { borderLeft: '3px solid #f38ba8' },
}

const styles = {
  panel: {
    background: '#181825',
    border: '1px solid #313244',
    borderRadius: '10px',
    color: '#cdd6f4',
    padding: '0.75rem 1rem',
    margin: '0 0 0.75rem',
    flex: 'none',
  },
  header: { display: 'flex', alignItems: 'center', gap: '0.75rem' },
  title: { margin: 0, fontSize: '0.95rem', fontWeight: 600 },
  toggle: {
    background: 'transparent',
    border: 'none',
    color: '#89b4fa',
    cursor: 'pointer',
    display: 'inline-flex',
    alignItems: 'center',
    gap: '0.3rem',
    fontSize: '0.8rem',
    padding: 0,
  },
  body: { marginTop: '0.6rem' },
  loading: { margin: 0, fontSize: '0.85rem', color: '#6c7086' },
  error: { margin: 0, fontSize: '0.85rem', color: '#f38ba8' },
  verdict: { margin: '0 0 0.5rem', fontSize: '0.9rem', fontWeight: 600 },
  rows: {
    listStyle: 'none',
    margin: 0,
    padding: 0,
    display: 'flex',
    flexDirection: 'column',
    gap: '0.3rem',
  },
  row: {
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'baseline',
    gap: '0.5rem',
    padding: '0.25rem 0.5rem',
    background: '#1e1e2e',
    borderRadius: '4px',
    fontSize: '0.8rem',
  },
  rowId: { fontWeight: 600, color: '#cdd6f4' },
  rowDetail: { color: '#a6adc8' },
  advisoryNote: { color: '#f9e2af', fontSize: '0.75rem', marginLeft: 'auto' },
}

// A row is advisory ONLY on an explicit `advisory === true`; anything else
// (false, missing, undefined, null) is REQUIRED.
function isAdvisory(check) {
  return check != null && check.advisory === true
}

// Tone for a row. Advisory rows are clamped to ok|warn — never fail (red).
function rowTone(check) {
  const status = check ? check.status : undefined
  if (isAdvisory(check)) return status === 'ok' ? 'ok' : 'warn'
  if (status === 'ok') return 'ok'
  if (status === 'fail') return 'fail'
  return 'warn'
}

function rowKey(check, index, group) {
  const id = check && check.id != null ? String(check.id) : ''
  return `${group}-${id || 'row'}-${index}`
}

// The auth-posture row, built from the `authenticated` + `credential` fields
// ONLY — no other key of the body is read, so no secret can be echoed.
// A 401 {authenticated:false} is an ANSWER ("this request carried no usable
// credential"), not a failure — and it is NOT evidence of an un-gated
// instance: the server has no auth-off mode to report.
function authPostureRow(payload) {
  const authenticated = payload && typeof payload === 'object' ? payload.authenticated : undefined
  if (authenticated === true) {
    const kind = typeof payload.credential === 'string' ? payload.credential : ''
    if (kind === 'cookie') return { id: AUTH_ROW_ID, status: 'ok', detail: AUTH_GATED_COOKIE }
    if (kind === 'bearer') return { id: AUTH_ROW_ID, status: 'ok', detail: AUTH_GATED_BEARER }
    return { id: AUTH_ROW_ID, status: 'ok', detail: AUTH_GATED }
  }
  if (authenticated === false) {
    return { id: AUTH_ROW_ID, status: 'warn', detail: AUTH_NO_CREDENTIAL }
  }
  return { id: AUTH_ROW_ID, status: 'warn', detail: AUTH_UNKNOWN }
}

function renderRow(check, index, group) {
  const advisory = isAdvisory(check)
  const tone = rowTone(check)
  const groupClass =
    group === AUTH_ROW_ID
      ? 'setup-doctor-row-auth'
      : advisory
        ? 'setup-doctor-row-advisory'
        : 'setup-doctor-row-required'
  return (
    <li
      key={rowKey(check, index, group)}
      className={`setup-doctor-row ${groupClass} setup-doctor-row-${tone}`}
      data-status={check && check.status != null ? String(check.status) : ''}
      style={{ ...styles.row, ...TONE_STYLE[tone] }}
    >
      <span className="setup-doctor-row-id" style={styles.rowId}>
        {check && check.id != null ? String(check.id) : ''}
      </span>
      <span className="setup-doctor-row-detail" style={styles.rowDetail}>
        {check && check.detail != null ? String(check.detail) : ''}
      </span>
      {advisory ? (
        <span className="setup-doctor-row-advisory-note" style={styles.advisoryNote}>
          {ADVISORY_NOTE}
        </span>
      ) : null}
    </li>
  )
}

// GET /api/auth/session payload, or null when it cannot be read (transport
// error, non-JSON body). Both documented answers — 200 authenticated:true and
// 401 authenticated:false — are ANSWERS: the JSON body is returned as-is and a
// non-2xx status is not treated as a failure. Never throws.
async function readAuthPayload() {
  try {
    const res = await fetch(apiUrl('/api/auth/session'))
    const body = await res.json()
    return body && typeof body === 'object' ? body : null
  } catch {
    return null
  }
}

export default function SetupDoctorPanel({ defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen)
  const [data, setData] = useState(null)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState(null)
  const [authPayload, setAuthPayload] = useState(null)

  const load = useCallback(async () => {
    setError(null)
    try {
      const res = await fetch(apiUrl('/api/setup/status'))
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const body = await res.json()
      setData(body && typeof body === 'object' ? body : null)
    } catch (err) {
      setData(null)
      setError(err && err.message ? err.message : String(err))
    } finally {
      setLoaded(true)
    }
    // Separate request, separate state: a failed auth read leaves every row
    // above exactly as it was (it can only cost the panel its auth row).
    setAuthPayload(await readAuthPayload())
  }, [])

  // First expand only: `loaded` is the cache gate. A collapsed panel never fetches.
  useEffect(() => {
    if (open && !loaded) load()
  }, [open, loaded, load])

  const checks = data && Array.isArray(data.checks) ? data.checks : []
  const authCheck = authPostureRow(authPayload)
  const requiredChecks = checks.filter((check) => !isAdvisory(check))
  const advisoryChecks = checks.filter((check) => isAdvisory(check))
  const usable = data ? data.ok === true : false

  return (
    <section className="setup-doctor-panel" aria-label="Setup doctor" style={styles.panel}>
      <div className="setup-doctor-panel-header" style={styles.header}>
        <h3 className="setup-doctor-panel-title" style={styles.title}>
          Setup doctor
        </h3>
        <button
          type="button"
          className="setup-doctor-panel-toggle"
          aria-expanded={open}
          aria-controls="setup-doctor-panel-body"
          onClick={() => setOpen((prev) => !prev)}
          style={styles.toggle}
        >
          <span className="setup-doctor-panel-toggle-label">
            {open ? 'Collapse details' : 'Expand details'}
          </span>
          <span className="setup-doctor-panel-chevron" aria-hidden="true">
            {open ? '\u25be' : '\u25b8'}
          </span>
        </button>
      </div>

      {open ? (
        <div id="setup-doctor-panel-body" className="setup-doctor-panel-body" style={styles.body}>
          {error ? (
            <p className="setup-doctor-panel-error" role="alert" style={styles.error}>
              Install status unavailable — {error}
            </p>
          ) : !loaded ? (
            <p className="setup-doctor-panel-loading" role="status" style={styles.loading}>
              Checking install…
            </p>
          ) : (
            <React.Fragment>
              <p
                className={
                  'setup-doctor-verdict ' +
                  (usable ? 'setup-doctor-verdict-ok' : 'setup-doctor-verdict-fail')
                }
                style={{ ...styles.verdict, color: usable ? '#a6e3a1' : '#f38ba8' }}
              >
                {usable ? VERDICT_USABLE : VERDICT_UNUSABLE}
              </p>
              <ul className="setup-doctor-rows" style={styles.rows}>
                {requiredChecks.map((check, index) => renderRow(check, index, 'required'))}
                {advisoryChecks.map((check, index) => renderRow(check, index, 'advisory'))}
              </ul>
              {/* Own list: the install rows' required/advisory split is
                  server-driven, and the auth posture is not an install check. */}
              <ul className="setup-doctor-auth-rows" style={styles.rows}>
                {renderRow(authCheck, 0, AUTH_ROW_ID)}
              </ul>
            </React.Fragment>
          )}
        </div>
      ) : null}
    </section>
  )
}
